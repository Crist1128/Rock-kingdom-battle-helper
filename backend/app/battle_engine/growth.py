"""从已接受的使用后增量重建技能强化。换槽、借用和换宠不改变强化归属。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from app.battle_engine.planner import Plan
from app.battle_engine.schema import Frozen, Identifier, SkillBasis, Use
from app.services.data_packages.archive import digest, encode


class GrowthRecord(Frozen):
    """记录增量，不复制临时手动威力或技能槽上的其他加成。"""

    key: Identifier
    battle_id: Identifier
    actor_id: Identifier
    skill_id: Identifier
    field: Literal["power", "energy", "hits"]
    mode: Literal["add", "multiply", "reduce"]
    value: int = Field(strict=True, gt=0)

    @model_validator(mode="after")
    def validate_discount(self) -> Self:
        if self.mode == "reduce" and self.field != "energy":
            raise ValueError("永久减费只适用于能耗")
        return self


def accepted_growth(result: Plan, accepted: frozenset[str]) -> tuple[GrowthRecord, ...]:
    """仅接受外部已核实的提案。预览本身不能发放强化。"""
    before = result.before
    slots = {s.slot_id: s for s in before.slots}
    records = []
    for decision in result.proposed:
        change = decision.change
        if decision.key not in accepted or not change:
            continue
        if change.unit == "original_skill_permanent_reduce":
            if not any(s.skill_id == change.field for s in before.slots):
                raise ValueError("原技能不在冻结携带列表中")
            records.append(GrowthRecord(
                key=decision.key, battle_id=before.battle_id, actor_id=before.actor_id,
                skill_id=change.field, field="energy", mode="reduce", value=change.value,
            ))
            continue
        if not decision.source_slot:
            continue
        if decision.growth is None:
            continue
        field, mode, value = decision.growth
        targets = (decision.source_slot,)
        if change.related_slots and change.unit in ("permanent_add", "permanent_reduce"):
            targets = change.related_slots
        # 两个相邻槽若携带同一技能，仅强化该原技能一次。
        skill_ids = dict.fromkeys(slots[target].skill_id for target in targets)
        for skill_id in skill_ids:
            records.append(GrowthRecord(
                key=(digest(encode([decision.key, skill_id]))
                     if change.related_slots else decision.key),
                battle_id=before.battle_id,
                actor_id=before.actor_id,
                skill_id=skill_id,
                field=field,
                mode=mode,
                value=value,
            ))
    return tuple(records)


def effective_basis(
    use: Use, skill_id: str, base: SkillBasis, records: tuple[GrowthRecord, ...]
) -> SkillBasis:
    """按确认顺序重算，始终从原始面板起算，禁止用已强化的槽位值再次叠加。"""
    values = base.model_dump()
    seen = {}
    for item in records:
        if (item.battle_id, item.actor_id, item.skill_id) != (
            use.battle_id,
            use.actor_id,
            skill_id,
        ):
            continue
        if item.key in seen:
            if seen[item.key] != item:
                raise ValueError("技能强化重复键存在冲突")
            continue
        seen[item.key] = item
        current = values[item.field]
        if current is None:
            raise ValueError("未知初始值不能叠加强化")
        if item.mode == "reduce":
            # 每条减费分别截断，不允许储蓄负能耗抵消未来的加费。
            values[item.field] = max(0, current - item.value)
        else:
            values[item.field] = (
                current + item.value if item.mode == "add" else current * item.value
            )
    return SkillBasis.model_validate(values)
