"""首发、换入、同宠返场共用入场事实。查询不产生状态或触发记录。"""

import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.battle_engine.schema import EntryContext
from app.core.enums import BattleEventType
from app.models.battle import BattleElfState
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition
from app.utils.json import loads_json


def precedes(row: BattleEvent, turn: int, order: int | None, created: datetime | None) -> bool:
    """同回合双方都有明确序号时按序号，否则只接受行动前已记录的事件。"""
    if row.turn_number != turn:
        return row.turn_number < turn
    if order is not None and row.action_order is not None and row.action_order != order:
        return row.action_order < order
    return created is None or row.created_at.replace(tzinfo=None) < created.replace(tzinfo=None)


def valid_return_sources(db: Session, row: BattleEvent) -> bool:
    """历史返场随来源事件失效。普通切换与旧库手动返场不需要来源。"""
    if row.event_type != BattleEventType.SWITCH_ELF:
        return True
    data = loads_json(row.payload_json, {})
    if not isinstance(data, dict) or not data.get("turn_end_event_id"):
        return True
    sources = data.get("return_sources")
    if not isinstance(sources, list) or not sources:
        return False
    for key in [data["turn_end_event_id"], *sources]:
        event = db.get(BattleEvent, key) if isinstance(key, str) else None
        if not event or event.battle_id != row.battle_id or event.is_voided or event.deleted_at:
            return False
    return True


def resolve_entry(
    db: Session,
    state: BattleElfState,
    turn: int,
    *,
    order: int | None = None,
    created: datetime | None = None,
    live: bool = True,
) -> EntryContext | None:
    """按整侧最后一次有效换入判断，避免已换下的精灵沿用自己的上一次登场。"""
    if live and (not state.is_active_elf or state.is_defeated):
        return None
    events = db.scalars(
        select(BattleEvent)
        .where(
            BattleEvent.battle_id == state.battle_id,
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
            or_(
                (BattleEvent.event_type == BattleEventType.SWITCH_ELF.value)
                & (BattleEvent.target_side == state.side),
                (BattleEvent.event_type == BattleEventType.TURN_START.value)
                & (BattleEvent.turn_number <= 1),
            ),
        )
        .order_by(BattleEvent.turn_number.desc(), BattleEvent.created_at.desc())
    )
    has_switch = False
    latest = None
    initial = None
    for row in events:
        if row.event_type == BattleEventType.TURN_START.value:
            initial = row
            continue
        has_switch = True
        if not precedes(row, turn, order, created) or not valid_return_sources(db, row):
            continue
        if latest is None or precedes(latest, row.turn_number, row.action_order, row.created_at):
            latest = row
    if latest:
        if latest.target_elf_id != state.elf_id:
            return None
        data = loads_json(latest.payload_json, {})
        returned = latest.actor_elf_id == state.elf_id or (
            isinstance(data, dict) and data.get("switch_mode") == "return_to_field"
        )
        return EntryContext(
            entry_turn=latest.turn_number,
            entry_event_id=latest.event_id,
            entry_reason="return" if returned else "switch",
            elapsed_turns=turn - latest.turn_number,
        )
    if initial and initial.snapshot_id:
        snap = db.get(BattleEffectSnapshot, initial.snapshot_id)
        if snap and snap.battle_id == state.battle_id:
            starter = snap.self_active_elf_id if state.side == "self" else snap.enemy_active_elf_id
            if starter != state.elf_id or initial.turn_number > turn:
                return None
            return EntryContext(
                entry_turn=initial.turn_number,
                entry_event_id=initial.event_id,
                entry_reason="initial",
                elapsed_turns=turn - initial.turn_number,
            )
    # 旧库的 0 是首发标记。没有上场事实时不能用当前精灵倒推历史。
    if not live or has_switch or state.last_switch_turn is None:
        return None
    start = state.last_switch_turn or 1
    if start > turn:
        return None
    return EntryContext(
        entry_turn=start,
        entry_reason="initial" if state.last_switch_turn == 0 else "state_fallback",
        elapsed_turns=turn - start,
    )


def current_ability(db: Session, state: BattleElfState) -> dict:
    elf = db.get(ElfDefinition, state.leader_form_id or state.runtime_form_elf_id or state.elf_id)
    forms = loads_json(elf.forms_json, {}) if elf else {}
    ability = forms.get("ability") if isinstance(forms, dict) else None
    return ability if isinstance(ability, dict) else {}


def _burst_extensions(db: Session, state: BattleElfState, ability: dict) -> list[str]:
    """只认可明确的延长来源。状态备注或其他技能槽中的说明不能赋予特性。"""
    sources = []
    if ability.get("name") == "连续负荷" or re.fullmatch(
        r"自己技能的迸发效果延长1回合。?", str(ability.get("description") or "")
    ):
        sources.append("ability")
    effects = db.scalars(
        select(EffectDefinition.effect_id)
        .join(BattleEffectInstance, BattleEffectInstance.effect_id == EffectDefinition.effect_id)
        .where(
            BattleEffectInstance.battle_id == state.battle_id,
            BattleEffectInstance.owner_side == state.side,
            BattleEffectInstance.is_active.is_(True),
            BattleEffectInstance.deleted_at.is_(None),
            EffectDefinition.deleted_at.is_(None),
            EffectDefinition.effect_name == "连续负荷",
            or_(
                BattleEffectInstance.owner_scope == "side",
                (BattleEffectInstance.owner_scope == "elf")
                & (BattleEffectInstance.owner_elf_id == state.elf_id),
            ),
        )
    )
    return sources + [f"effect:{key}" for key in sorted(set(effects))]


@dataclass(frozen=True)
class EntryTiming:
    """入场事实由各机制共享。连续负荷只改变迸发的判定期限。"""

    entry: EntryContext
    ability: dict
    extensions: tuple[str, ...]

    @property
    def burst_turns(self) -> int:
        return 2 if self.extensions else 1

    @property
    def burst_active(self) -> bool:
        return self.entry.within(self.burst_turns)


def entry_timing(
    db: Session,
    state: BattleElfState,
    turn: int,
    *,
    order: int | None = None,
    created: datetime | None = None,
) -> EntryTiming | None:
    entry = resolve_entry(db, state, turn, order=order, created=created)
    if not entry:
        return None
    ability = current_ability(db, state)
    return EntryTiming(entry, ability, tuple(_burst_extensions(db, state, ability)))
