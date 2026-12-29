"""行动前能耗预演。仅计算技能本身，独立于支付、回能和使用后成长。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.battle_engine.adjacent_passive import PassiveGrowthRecord, adjacent_bonus
from app.battle_engine.compiler import Program
from app.battle_engine.dedication import DedicationBonus
from app.battle_engine.growth import GrowthRecord, effective_basis
from app.battle_engine.planner import plan
from app.battle_engine.profile_rules import unresolved_profile_adapter
from app.battle_engine.schema import Use

if TYPE_CHECKING:
    from app.battle_engine.entry_skill_copy import CopiedSkill
    from app.battle_engine.random_skill import RandomSkillRecord


@dataclass(frozen=True)
class CostPreview:
    fingerprint: str
    skill_id: str
    base: int
    after_growth: int
    reduction: int | None
    cost: int | None
    external_delta: int | None
    adjusted_cost: int | None
    charge_phase: str | None
    unknown_factors: tuple[str, ...]


def preview_cost(
    program: Program, use: Use, records: tuple[GrowthRecord, ...] = (), *,
    passive_records: tuple[PassiveGrowthRecord, ...] = (),
    random_records: tuple[RandomSkillRecord, ...] = (),
    entry_records: tuple[CopiedSkill, ...] = (),
) -> CostPreview:
    """正常蓄力准备时付费，成功释放不再支付，跳过准备则在使用时付一次。"""
    if use.trigger != "skill":
        raise ValueError("非技能事件没有技能能耗")
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    skill = next(
        (d for d in program.rules.definitions if d.kind == "skill" and d.id == slot.skill_id), None
    )
    if not skill or not skill.provenance or not skill.provenance.basis:
        raise ValueError("缺少版本化的技能基础面板")
    basis = skill.provenance.basis
    result = plan(program, use)
    unknown = list(result.pending)
    if unresolved_profile_adapter(program, use, {"energy"}):
        unknown.append("入场选择表与在场光环尚未接费用快照消费者，不能按零修正支付")
    if any(b.operation == "random_skill_offer" for b in skill.branches):
        unknown.append("每回合随机技能尚未由玩家确认")
    base_writers = {
        (b.definition.id, b.branch.key) for b in program.branches
        if b.branch.operation == "lifecycle_value"
        and b.branch.phase == "on_use"
        and b.branch.params["unit"] == "current_skill_cost_set"
    }
    base_decisions = [d for d in result.decisions
                      if (d.definition_id, d.branch) in base_writers]
    unknown.extend(d.reason for d in base_decisions if d.status in ("unknown", "conflict"))
    overrides = [d.change.value for d in base_decisions if d.change and d.status == "proposed"]
    if len(overrides) > 1:
        unknown.append("多个基础能耗替换来源冲突")
    effective = effective_basis(
        use, skill.id, basis.model_copy(update={"energy": overrides[0]}) if overrides else basis,
        records,
    )
    # Slot.energy 代表行动前已确认的运行时能耗覆盖值。缺失时沿用版本化基础值
    # 和已确认的永久成长，0 也必须视为有效覆盖。
    slot_energy = slot.energy if slot.energy_is_runtime else None
    energy = slot_energy if slot_energy is not None else effective.energy
    if basis.dedication_affected and use.dedications is None:
        energy_unknown = True
    else:
        energy_unknown = False
        if basis.dedication_affected:
            bonus = DedicationBonus.from_snapshot(use.dedications)
            energy = max(0, energy + bonus.energy_cost_delta)
    if energy_unknown:
        unknown.append("己方队伍奉献层数未知")
    phase = None
    if result.choice_blocked:
        unknown.extend(d.reason for d in result.decisions)
    if result.selection_blocked:
        unknown.append("蓄力改选未通过或行动已中断")
    if not slot.confirmed or not use.confirmed:
        unknown.append("本次使用未确认")
    modifiers = {
        b.key
        for b in skill.branches
        if b.operation == "conditional_modifier" and b.params["field"] == "energy"
    }
    reduction = 0
    if entry_records:
        from app.battle_engine.conditions import MissingFact
        from app.battle_engine.entry_skill_copy import copied_discount

        try:
            reduction += copied_discount(program, use, entry_records)
        except MissingFact as exc:
            unknown.append(str(exc))
    if random_records:
        from app.battle_engine.conditions import MissingFact
        from app.battle_engine.random_skill import random_discount

        try:
            reduction += random_discount(program, use, random_records)
        except MissingFact as exc:
            unknown.append(str(exc))
    adjacent, adjacent_unknown = adjacent_bonus(program, use, passive_records)
    reduction -= adjacent["energy"]
    unknown.extend(adjacent_unknown)
    fixed_cost: int | None = None
    burst_costs = {
        (b.definition.id, b.branch.key)
        for b in program.branches
        if (
            (
                b.branch.operation in ("burst_modifier", "action_modifier", "burst_inheritance")
                or (
                    b.branch.operation in ("fact_value", "lifecycle_value")
                    and b.branch.params["unit"] == "current_cost_add"
                    and b.branch.phase == "on_use"
                )
            )
            and b.branch.params["field"] == "energy"
            and b.branch.target != "opponent"
        )
        or (b.branch.operation == "formation_modifier" and b.branch.params["mode"] == "water")
    }
    granted_costs = {(b.definition.id, b.branch.key + ".cost") for b in program.branches
                     if b.branch.operation == "skill_grant"
                     and b.mechanism.kind == "wing_drain_choice"}
    for d in result.decisions:
        if ((d.definition_id, d.branch) in granted_costs and d.phase == "on_use" and d.change
                and d.change.field == "energy" and d.change.unit == "current_cost_add"):
            reduction -= d.change.value
            continue
        if (d.definition_id, d.branch) in base_writers:
            continue
        if (d.definition_id, d.branch) in burst_costs or d.branch in (
            "step_inherit_energy", "step_inherit_unknown",
        ):
            if d.status in ("unknown", "conflict"):
                unknown.append(d.reason)
            elif d.change and d.change.unit == "current_cost_add":
                reduction -= d.change.value
            continue
        if d.definition_id != skill.id or d.source_slot != use.used_slot:
            continue
        if d.phase == "charge":
            phase = d.change.unit if d.change else "unknown"
            if phase not in ("charge_started", "charge_released", "charge_bypassed"):
                unknown.append("蓄力结果不明确或已中断，未推断支付")
        is_cost_writer = d.change and d.change.unit == "current_set" and d.change.field == "energy"
        if d.branch not in modifiers and not is_cost_writer:
            continue
        if d.status in ("unknown", "conflict"):
            unknown.append(d.reason)
        if is_cost_writer:
            fixed_cost = d.change.value
        if d.change and d.change.unit == "current_reduce":
            reduction += d.change.value
    delta = use.conditions.external_cost_delta if use.conditions else None
    cost = adjusted = None
    if phase == "charge_released":
        cost = adjusted = 0
    elif not unknown:
        cost = max(0, (fixed_cost if fixed_cost is not None else energy) - reduction)
        if delta is not None:
            adjusted = max(
                0,
                (fixed_cost if fixed_cost is not None else energy) + delta - reduction,
            )
    return CostPreview(
        fingerprint=program.fingerprint,
        skill_id=skill.id,
        base=basis.energy,
        after_growth=energy,
        reduction=None if unknown else reduction,
        cost=cost,
        external_delta=delta,
        adjusted_cost=adjusted,
        charge_phase=phase,
        unknown_factors=tuple(unknown),
    )
