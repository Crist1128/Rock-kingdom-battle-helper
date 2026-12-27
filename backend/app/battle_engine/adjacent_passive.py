"""两侧被动的确认成长与计算。成长绑定原精灵原技能，四槽首尾相邻。"""

from typing import Literal

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.planner import Plan
from app.battle_engine.schema import Frozen, Identifier, Use


class PassiveGrowthRecord(Frozen):
    key: Identifier
    battle_id: Identifier
    actor_id: Identifier
    skill_id: Identifier
    field: Literal["power", "energy"]
    delta: int = Field(strict=True, description="原技能邻接被动幅度的永久增量")


def accepted_passive_growth(
    result: Plan, accepted: frozenset[str],
) -> tuple[PassiveGrowthRecord, ...]:
    """使用后才增强被动，原技能换走时记录保留，新招不会继承。"""
    rows = []
    for row in result.proposed:
        change = row.change
        if row.key not in accepted or not change or change.unit not in (
            "adjacent_passive_growth_add", "adjacent_passive_growth_reduce",
        ):
            continue
        slot = next(s for s in result.before.slots if s.slot_id == row.source_slot)
        rows.append(PassiveGrowthRecord(
            key=row.key, battle_id=result.before.battle_id, actor_id=result.before.actor_id,
            skill_id=slot.skill_id, field=change.field,
            delta=(-change.value if change.unit.endswith("reduce") else change.value),
        ))
    return tuple(rows)


def adjacent_bonus(
    program: Program, use: Use, records: tuple[PassiveGrowthRecord, ...] = (),
) -> tuple[dict[str, int], tuple[str, ...]]:
    """返回当前出招所受的邻招被动，不改变四槽排列或原技能面板。"""
    branches = [b for b in program.branches if b.branch.operation == "lifecycle_value"
                and b.branch.params["unit"] in (
                    "adjacent_passive_power_add", "adjacent_passive_cost_add",
                ) and any(s.skill_id == b.definition.id for s in use.slots)]
    values = dict(power=0, energy=0)
    if not branches:
        return values, ()
    if len(use.slots) != 4 or any(not s.confirmed for s in use.slots) or not use.used_slot:
        return values, ("邻接被动需要完整已确认四槽",)
    used = next(i for i, s in enumerate(use.slots) if s.slot_id == use.used_slot)
    seen = {}
    for record in records:
        if record.key in seen and seen[record.key] != record:
            raise ValueError("邻接被动成长重复键冲突")
        seen[record.key] = record
    for index in ((used - 1) % 4, (used + 1) % 4):
        slot = use.slots[index]
        for branch in branches:
            if branch.definition.id != slot.skill_id:
                continue
            field = branch.branch.params["field"]
            values[field] += branch.branch.params["value"] + sum(
                r.delta for r in seen.values()
                if (r.battle_id, r.actor_id, r.skill_id, r.field) == (
                    use.battle_id, use.actor_id, slot.skill_id, field,
                )
            )
    return values, ()
