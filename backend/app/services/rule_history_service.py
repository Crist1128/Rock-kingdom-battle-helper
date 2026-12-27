"""从原有状态事件提取有效增量。仅用于当前行动前采集，重演使用冻结的结果。"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.schema import Fact, History, Use
from app.core.enums import Side
from app.models.battle import BattleElfState
from app.models.event import BattleEvent, EffectChangeEvent
from app.utils.json import loads_json


def _confirmed_deltas(
    actor: BattleElfState,
    rows: Iterable[tuple[BattleEvent, EffectChangeEvent]],
) -> tuple[tuple[Fact, ...], tuple[str, ...]]:
    """技能和人工施加使用实际增加量。天气、清除、无变化和已作废记录不参与。"""
    facts = []
    missing: set[str] = set()
    for event, detail in rows:
        if event.is_voided or detail.change_type not in {"apply", "stack"}:
            continue
        payload = loads_json(event.payload_json, {})
        if isinstance(payload, dict) and payload.get("settlement_phase"):
            continue
        side = event.actor_side
        source = detail.source_elf_id or event.actor_elf_id
        if side and side != actor.side or source and source != actor.elf_id:
            continue
        if detail.target_side == actor.side:
            continue
        if (
            side != actor.side
            or source != actor.elf_id
            or detail.target_side not in (Side.SELF, Side.ENEMY)
            or (event.actor_elf_id and source != event.actor_elf_id)
            or (event.skill_id and not event.skill_confirmed)
            or detail.layers_after is None
            or (detail.layers_before is None and detail.change_type != "apply")
            or detail.turn_number != event.turn_number
        ):
            missing.add(detail.effect_id)
            continue
        amount = detail.layers_after - (detail.layers_before or 0)
        if amount <= 0:
            continue
        target = f"side:{detail.target_side}"
        if detail.owner_scope == "elf":
            if not detail.target_elf_id:
                missing.add(detail.effect_id)
                continue
            target = detail.target_elf_id
        facts.append(
            Fact(
                event_id=detail.event_id,
                turn=detail.turn_number,
                actor_id=actor.state_id,
                target_id=target,
                target_side=detail.target_side,
                kind="effect_added",
                subject=detail.effect_id,
                amount=amount,
            )
        )
    return tuple(facts), tuple(sorted(missing))


def _events(db: Session, battle_id: str, turn: int, event_id: str | None = None):
    stmt = (
        select(BattleEvent, EffectChangeEvent)
        .join(EffectChangeEvent, EffectChangeEvent.battle_event_id == BattleEvent.event_id)
        .where(
            BattleEvent.battle_id == battle_id,
            EffectChangeEvent.battle_id == battle_id,
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
            EffectChangeEvent.deleted_at.is_(None),
            BattleEvent.turn_number <= turn,
            EffectChangeEvent.change_type.in_(("apply", "stack")),
        )
        .order_by(BattleEvent.turn_number, BattleEvent.created_at, EffectChangeEvent.event_id)
    )
    if event_id:
        stmt = stmt.where(BattleEvent.event_id == event_id)
    return db.execute(stmt).tuples().all()


def capture_effect_history(
    db: Session, actor: BattleElfState, turn: int, *, complete: bool
) -> History:
    """只有调用方明确本局记录完整时才允许按记录计算，防止手动对局漏记。"""
    with db.no_autoflush:
        facts, missing = _confirmed_deltas(actor, _events(db, actor.battle_id, turn))
        state_ids = {
            (s.side, s.elf_id): s.state_id
            for s in db.scalars(
                select(BattleElfState).where(BattleElfState.battle_id == actor.battle_id)
            )
        }
    resolved = []
    for fact in facts:
        state = state_ids.get((fact.target_side, fact.target_id))
        resolved.append(fact.model_copy(update={"target_id": state}) if state else fact)
    return History(
        battle_id=actor.battle_id,
        turn=turn,
        complete=("effect_added",) if complete else (),
        facts=tuple(resolved),
        incomplete_subjects=missing,
    )


def attach_confirmed_effects(
    db: Session, before: Use, event_id: str, *, dispel_complete: bool = False
) -> Use:
    """关联已确认使用和实际施加详情。对无法核对的事件拒绝推演。"""
    if not before.history or not before.confirmed or not event_id:
        raise ValueError("需要行动前历史、确认使用和事件 ID")
    with db.no_autoflush:
        actor = db.get(BattleElfState, before.actor_id)
        event = db.get(BattleEvent, event_id)
        slot = next(s for s in before.slots if s.slot_id == before.used_slot)
        if (
            actor is None
            or event is None
            or event.is_voided
            or event.deleted_at is not None
            or actor.battle_id != before.battle_id
            or event.battle_id != before.battle_id
            or actor.side != before.side
            or event.actor_side != before.side
            or event.actor_elf_id != actor.elf_id
            or event.turn_number != before.history.turn
            or event.skill_id != slot.skill_id
            or not event.skill_confirmed
        ):
            raise ValueError("事件与本次技能使用不符")
        facts, missing = _confirmed_deltas(
            actor,
            _events(db, before.battle_id, before.history.turn, event_id),
        )
        removed = None
        if dispel_complete:
            removed = 0
            for row in db.scalars(
                select(EffectChangeEvent).where(
                    EffectChangeEvent.battle_id == before.battle_id,
                    EffectChangeEvent.battle_event_id == event_id,
                    EffectChangeEvent.deleted_at.is_(None),
                    EffectChangeEvent.change_type.in_(("clear", "clear_layers", "dispel")),
                    EffectChangeEvent.category == "mark",
                    EffectChangeEvent.owner_scope == "side",
                )
            ):
                if row.target_side == before.side:
                    continue
                if (
                    row.target_side not in (Side.SELF, Side.ENEMY)
                    or row.layers_before is None
                    or row.layers_after is None
                    or row.layers_after < 0
                    or row.layers_before < row.layers_after
                    or row.source_elf_id not in (None, actor.elf_id)
                    or row.source_skill_id not in (None, slot.skill_id)
                ):
                    removed = None
                    break
                removed += row.layers_before - row.layers_after
    history = before.history
    if missing:
        history = history.model_copy(
            update={
                "incomplete_subjects": tuple(
                    sorted(set(history.incomplete_subjects) | set(missing))
                )
            }
        )
    return Use.model_validate(
        {
            **before.model_dump(),
            "history": history,
            "confirmed_effects": facts,
            "dispelled_opponent_marks": removed,
        }
    )
