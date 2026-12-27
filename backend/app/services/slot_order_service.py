"""四槽换位的正式执行与重放，技能身份及其运行时强化随技能一起移动。"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.schema import TransmissionSlot, TransmissionSnapshot
from app.battle_engine.transmission import preview_transmission
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.utils.json import loads_json


def is_lever(text: str | None) -> bool:
    """只接受已解析的完整描述，不凭技能名称执行未知版本。"""
    return bool(re.fullmatch(r"自己回复\d+能量，交换两侧技能位置。", (text or "").strip()))


def _owned_slots(slots: dict[str, BattleSkillSlot], report: dict) -> list[BattleSkillSlot]:
    order = report.get("initial_order")
    if not isinstance(order, list) or len(order) != 4 or len(set(order)) != 4:
        return []
    owned = [slots.get(key) for key in order]
    if any(slot is None or slot.deleted_at for slot in owned):
        return []
    if any(slot.side != report.get("side") or slot.elf_id != report.get("elf_id")
           for slot in owned):
        return []
    return owned


def restore_baseline(slots: dict[str, BattleSkillSlot], events: list[BattleEvent]) -> None:
    """包括已作废事件，以各精灵首次冻结的换位前顺序恢复基线，重复重放不翻转。"""
    restored = set()
    for event in events:
        for report in reports(event):
            key = (report.get("side"), report.get("elf_id"))
            owned = _owned_slots(slots, report)
            if key in restored or not owned:
                continue
            for index, slot in enumerate(owned):
                slot.slot_index = index
            restored.add(key)


def reports(event: BattleEvent) -> list[dict]:
    """传动与技能换位共用基线。旧无基线的传动记录仍由原兼容读取处理。"""
    data = loads_json(event.payload_json, {})
    if not isinstance(data, dict):
        return []
    rows = data.get("slot_order_changes", [])
    transmission = data.get("turn_start_transmission", [])
    return [row for group in (transmission, rows) if isinstance(group, list)
            for row in group if isinstance(row, dict)]


def replay_report(slots: dict[str, BattleSkillSlot], report: dict) -> bool:
    """按有效事件的相对操作重建，避免后续最终顺序复活已作废的早先换位。"""
    if report.get("status") != "applied":
        return False
    owned = _owned_slots(slots, report)
    if not owned or {slot.slot_index for slot in owned} != set(range(4)):
        return False
    ordered = sorted(owned, key=lambda slot: slot.slot_index)
    if report.get("operation") == "swap_adjacent_slots":
        source = slots.get(report.get("source_slot_id"))
        if source not in ordered:
            return False
        center = ordered.index(source)
        left, right = (center - 1) % 4, (center + 1) % 4
        ordered[left], ordered[right] = ordered[right], ordered[left]
    elif isinstance(report.get("input_slots"), list):
        facts = {row["slot_id"]: row for row in report["input_slots"]}
        if set(facts) != {slot.slot_id for slot in ordered}:
            return False
        frozen = TransmissionSnapshot(slots=tuple(
            TransmissionSlot(**facts[slot.slot_id]) for slot in ordered
        ))
        result = preview_transmission(frozen)
        ordered = [slots[row.slot_id] for row in result.final_slots]
    else:
        return False
    for index, slot in enumerate(ordered):
        slot.slot_index = index
    return True


def swap_after_use(
    db: Session, event: BattleEvent, actor: BattleElfState, skill: SkillDefinition,
    runtime: dict, payload: dict,
) -> None:
    """共用整招完成入口调用。旧资源操作继续负责回能，此处只换位。"""
    if not is_lever(skill.raw_description):
        return
    slots = list(db.scalars(select(BattleSkillSlot).where(
        BattleSkillSlot.battle_id == event.battle_id,
        BattleSkillSlot.side == actor.side, BattleSkillSlot.elf_id == actor.elf_id,
        BattleSkillSlot.deleted_at.is_(None), BattleSkillSlot.slot_index.between(0, 3),
    ).order_by(BattleSkillSlot.slot_index)))
    base = dict(operation="swap_adjacent_slots", side=actor.side, elf_id=actor.elf_id,
                source_event_id=event.event_id, source_slot_id=runtime.get("slot_id"))
    changes = []
    payload["slot_order_changes"] = changes
    if len(slots) != 4 or {slot.slot_index for slot in slots} != set(range(4)):
        changes.append(dict(base, status="unknown", reason="需要确认完整的四槽顺序"))
        return
    source = next((slot for slot in slots if slot.slot_id == runtime.get("slot_id")
                   and slot.skill_id == skill.skill_id), None)
    if source is None:
        changes.append(dict(base, status="unknown", reason="来源技能不在当前四槽中"))
        return
    for use_index in range(1, runtime["effective_use_count"] + 1):
        before = sorted(slots, key=lambda slot: slot.slot_index)
        center = before.index(source)
        left, right = before[(center - 1) % 4], before[(center + 1) % 4]
        left.slot_index, right.slot_index = right.slot_index, left.slot_index
        db.flush()
        changes.append(dict(
            base, status="applied", use_index=use_index,
            initial_order=[slot.slot_id for slot in before],
            final_order=[slot.slot_id for slot in sorted(slots, key=lambda slot: slot.slot_index)],
            related_slots=[left.slot_id, right.slot_id],
        ))
