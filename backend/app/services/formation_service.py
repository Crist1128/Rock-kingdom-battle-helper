"""携带槽事实。入场冻结与当前四槽分离，不使用热门技能和通用聚能补空位。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.services.entry_service import resolve_entry
from app.utils.json import loads_json


def confirmed_slots(db: Session, state: BattleElfState | None):
    if not state:
        return ()
    known = loads_json(state.confirmed_skill_ids_json, []) or []
    rows = tuple(
        (slot, skill)
        for slot, skill in db.execute(
            select(BattleSkillSlot, SkillDefinition)
            .join(SkillDefinition, SkillDefinition.skill_id == BattleSkillSlot.skill_id)
            .where(
                BattleSkillSlot.battle_id == state.battle_id,
                BattleSkillSlot.side == state.side,
                BattleSkillSlot.elf_id == state.elf_id,
                BattleSkillSlot.deleted_at.is_(None),
                BattleSkillSlot.slot_index.between(0, 3),
                SkillDefinition.deleted_at.is_(None),
                SkillDefinition.skill_id != DEFAULT_COMMON_SKILL_ID,
            )
            .order_by(BattleSkillSlot.slot_index)
        )
        if state.side == "self" or skill.skill_id in known
    )
    if len(rows) != 4 or len({slot.slot_index for slot, _ in rows}) != 4:
        return ()
    return rows


def elements(db: Session, actor: BattleElfState | None) -> tuple[str, ...] | None:
    values = tuple(canonical_element_type(s.element_type) for _, s in confirmed_slots(db, actor))
    if not values or any(item not in ELEMENT_ALIASES.values() for item in values):
        return None
    return values


def frozen_elements(db: Session, actor: BattleElfState, turn: int) -> tuple[str, ...] | None:
    entry = resolve_entry(db, actor, turn)
    if not entry or not entry.entry_event_id:
        return None
    source = db.get(BattleEvent, entry.entry_event_id)
    if not source or source.is_voided or source.deleted_at:
        return None
    facts = loads_json(source.payload_json, {}).get("entry_skill_elements") or {}
    row = facts.get(actor.side) or {}
    values = row.get("elements")
    if row.get("elf_id") == actor.elf_id and isinstance(values, list) and len(values) == 4:
        return tuple(values)
    return None


def capture(db: Session, actor: BattleElfState) -> dict:
    return dict(elf_id=actor.elf_id, elements=elements(db, actor))


def adjacent(
    db: Session, actor: BattleElfState, skill_id: str, slot_id: str | None
) -> list[int] | None:
    """仅按本次出招前的真实位置取左右槽，首尾相邻。"""
    rows = confirmed_slots(db, actor)
    positions = [
        index
        for index, (slot, skill) in enumerate(rows)
        if skill.skill_id == skill_id and (not slot_id or slot.slot_id == slot_id)
    ]
    if len(positions) != 1:
        return None
    powers = []
    for offset in (-1, 1):
        slot, skill = rows[(positions[0] + offset) % 4]
        if skill.battle_category in ("status", "defense"):
            powers.append(0)
            continue
        value = slot.current_power if slot.current_power is not None else skill.base_power
        if value is None:
            return None
        powers.append(value)
    return powers
