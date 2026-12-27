"""入场空槽复制的只读确认，不覆盖未知槽，不转移其他精灵的技能强化。"""

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Frozen, Identifier, Slot, Use


class CopiedSkill(Frozen):
    battle_id: Identifier
    actor_id: Identifier
    key: Identifier
    entry_event_id: Identifier
    source_event_id: Identifier
    slot_id: Identifier
    skill_id: Identifier
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    discount: int = Field(strict=True, ge=0)


def confirm_entry_copy(
    program: Program, use: Use, decision: Decision,
) -> tuple[Use, tuple[CopiedSkill, ...]]:
    """确认同次入场提案并返回新槽及费用来源，正式接入须同时保存。"""
    if (decision not in plan(program, use).proposed or not decision.change
            or decision.change.unit != "fill_empty_skill_slots" or not use.entry_skill_copy):
        raise ValueError("需要本次入场有效的空槽复制提案")
    fact = use.entry_skill_copy
    basis = next((d.provenance.basis for d in program.rules.definitions
                  if d.kind == "skill" and d.id == fact.last_skill_id and d.provenance), None)
    if not basis:
        raise MissingFact("敌方最近实际技能缺少版本化面板，不猜测复制结果")
    slots = tuple(Slot(slot_id=key, skill_id=fact.last_skill_id, power=basis.power,
                       energy=basis.energy, confirmed=True) for key in fact.empty_slot_ids)
    records = tuple(CopiedSkill(
        battle_id=use.battle_id, actor_id=use.actor_id, key=decision.key,
        entry_event_id=fact.entry_event_id, source_event_id=fact.last_event_id,
        slot_id=slot.slot_id, skill_id=slot.skill_id, discount=decision.change.value,
        fingerprint=program.fingerprint,
    ) for slot in slots)
    ordered = {s.slot_id: s for s in (*use.slots, *slots)}
    return use.model_copy(update={
        "slots": tuple(ordered[key] for key in fact.slot_order), "entry_skill_copy": None,
    }), records


def copied_discount(program: Program, use: Use, records: tuple[CopiedSkill, ...]) -> int:
    """减费只消费当前携带副本的明确来源，重复记录不叠加。"""
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    seen = {}
    discounts = []
    for record in records:
        if (record.battle_id, record.actor_id) != (use.battle_id, use.actor_id):
            raise ValueError("入场技能复制记录不属于当前对局精灵")
        if record.fingerprint != program.fingerprint:
            raise ValueError("入场技能复制记录不属于当前规则版本")
        key = (record.key, record.slot_id)
        if key in seen:
            if seen[key] != record:
                raise ValueError("同一空槽复制记录有冲突")
            continue
        seen[key] = record
        if record.slot_id != slot.slot_id:
            continue
        if record.skill_id != slot.skill_id:
            raise MissingFact("复制技能已经换位或换招，需确认其费用来源归属")
        discounts.append(record.discount)
    if len(discounts) > 1:
        raise MissingFact("同槽多次复制后需提供当前有效的一份费用来源")
    return discounts[0] if discounts else 0
