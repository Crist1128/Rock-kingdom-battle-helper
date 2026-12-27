"""巧变身份的确认与自动恢复。仅变换冻结输入，正式事件接入时仍需统一事务。"""

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Frozen, Identifier, Slot, Use
from app.core.element_aliases import canonical_element_type


class MorphRecord(Frozen):
    """原技能的槽事实独立保留，切换不会恢复，也不转移原技能的强化。"""

    battle_id: Identifier = Field(description="巧变所属战斗")
    actor_id: Identifier = Field(description="巧变技能所属精灵")
    action_id: Identifier = Field(description="触发巧变的原技能使用事件")
    original: Slot = Field(description="巧变前原技能快照")
    replacement_skill_id: Identifier = Field(description="玩家从局内确认的随机技能身份")


def confirm_morph(
    program: Program, use: Use, decision: Decision, replacement_skill_id: str,
) -> tuple[Use, MorphRecord]:
    """按候选提案校验玩家确认结果，禁止将原槽的运行时威力复制给新技能。"""
    if (decision not in plan(program, use).proposed or not decision.change
            or decision.change.unit != "request_random_skill_morph"):
        raise ValueError("需要当前行动有效的巧变提案")
    basis = next((d.provenance.basis for d in program.rules.definitions
                  if d.kind == "skill" and d.id == replacement_skill_id and d.provenance), None)
    if basis is None:
        raise MissingFact("局内随机结果尚无已确认的技能定义，不能猜测面板")
    pool = decision.change.field
    allowed = (replacement_skill_id == pool.removeprefix("skill:")
               if pool.startswith("skill:") else matches_pool(pool, basis.category, basis.element))
    if not allowed:
        raise ValueError("手动确认的技能不符合巧变范围")
    original = next(s for s in use.slots if s.slot_id == decision.source_slot)
    replacement = Slot(slot_id=original.slot_id, skill_id=replacement_skill_id,
                       power=basis.power, energy=basis.energy, confirmed=True)
    # 新招从它自己的版本基础值及 GrowthRecord 计算，不带原招的临时覆盖。
    after = use.model_copy(update={
        "slots": tuple(replacement if s.slot_id == original.slot_id else s for s in use.slots),
        "morphed_slots": (*use.morphed_slots, original.slot_id),
    })
    return after, MorphRecord(battle_id=use.battle_id, actor_id=use.actor_id,
                             action_id=use.action_id, original=original,
                             replacement_skill_id=replacement_skill_id)


def matches_pool(pool: str, category: str, element: str) -> bool:
    """只验证包里明示的类别和系别，不根据相似技能名猜测。"""
    if pool == "magic":
        return category == "magic"
    if pool.startswith("element:"):
        return canonical_element_type(element) == pool.removeprefix("element:")
    if pool == "mechanical_any":
        return canonical_element_type(element) == "mechanical"
    if pool == "wing_defense":
        return category == "defense" and canonical_element_type(element) == "wing"
    element_name, _, category_name = pool.rpartition("_")
    categories = ("physical", "magic") if category_name == "attack" else (category_name,)
    return bool(element_name) and category in categories and (
        canonical_element_type(element) == element_name
    )


def restore_after_morph_use(record: MorphRecord, use: Use) -> Use:
    """变出的技能使用一次后自动恢复，离场与返场自身不触发恢复。"""
    if (record.battle_id, record.actor_id) != (use.battle_id, use.actor_id):
        raise ValueError("巧变记录与当前精灵或对局不匹配")
    if use.trigger != "skill":
        return use
    if use.action_id == record.action_id:
        raise MissingFact("触发巧变的原行动不能同时作为变出技能已使用的凭据")
    slot = next((s for s in use.slots if s.slot_id == record.original.slot_id), None)
    if slot is None or slot.skill_id != record.replacement_skill_id:
        raise MissingFact("巧变槽位发生变化，需要确认变出技能当前所在槽位")
    if use.used_slot != slot.slot_id:
        return use
    if not use.confirmed or not slot.confirmed or use.skill_completion != "completed":
        raise MissingFact("变出技能尚未确认成功使用，不能恢复原技能")
    return use.model_copy(update={
        "slots": tuple(record.original if s.slot_id == slot.slot_id else s for s in use.slots),
        "morphed_slots": tuple(s for s in use.morphed_slots if s != slot.slot_id),
    })
