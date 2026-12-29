"""在冻结的赛季基础值上应用本次修正，再复用现有普通攻击公式。"""

from decimal import Decimal

from app.battle_engine.adjacent_passive import PassiveGrowthRecord, adjacent_bonus
from app.battle_engine.charge_defense import resolve_charge_defense, stage_components
from app.battle_engine.compiler import Program
from app.battle_engine.dedication import DedicationBonus
from app.battle_engine.growth import GrowthRecord, effective_basis
from app.battle_engine.passive_preview import resolve_passive_defense
from app.battle_engine.planner import Plan, plan
from app.battle_engine.profile_rules import unresolved_profile_adapter
from app.battle_engine.schema import Use
from app.calculation.damage_pipeline import calculate_formula
from app.calculation.formula_context import CalculationPlaceholderResult, DamageFormulaContext
from app.calculation.modifier_resolver import stat_stage_multiplier
from app.calculation.rounding import floor_damage
from app.core.element_aliases import canonical_element_type


def preview_attack(
    program: Program,
    use: Use,
    context: DamageFormulaContext,
    records: tuple[GrowthRecord, ...] = (),
    *,
    passive_records: tuple[PassiveGrowthRecord, ...] = (),
) -> CalculationPlaceholderResult:
    """调用方提供本次已解析攻防与倍率。显式最终威力优先，使用后奖励不倒灌。"""
    if use.trigger != "skill":
        raise ValueError("非技能事件没有攻击威力")
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    if (
        context.battle_id != use.battle_id
        or context.skill_id not in (None, slot.skill_id)
        or context.formula_type != "attack"
    ):
        raise ValueError("计算上下文和当前技能不符")
    rule = next(
        (d for d in program.rules.definitions if d.kind == "skill" and d.id == slot.skill_id), None
    )
    if not rule or not rule.provenance or not rule.provenance.basis:
        raise ValueError("缺少版本化的技能基础面板")
    self_target = False
    if any(b.operation == "attack_target" for b in rule.branches):
        if use.response is None:
            return CalculationPlaceholderResult(
                missing_parts=["attack_target"],
                unknown_factors=["应对结果未知，不能选择受击者面板"],
            )
        self_target = use.response != "status"
        target = use.actor_id if self_target else use.opponent_id
        if (not target or context.attacker_elf_id != use.actor_id
                or context.defender_elf_id != target
                or context.attacker_side != use.side
                or context.defender_side != (use.side if self_target else
                                             "enemy" if use.side == "self" else "self")):
            return CalculationPlaceholderResult(
                missing_parts=["target_damage_context"],
                unknown_factors=["需按本次真实受击对象重新冻结面板、属性增减益和系别倍率"],
            )
        if (self_target
                and context.rule_resolution_details.get("self_target_defense_frozen") is not True):
            return CalculationPlaceholderResult(
                missing_parts=["self_target_defense_snapshot"],
                unknown_factors=["自伤防御及倍率须独立冻结，不能使用敌方持续特性或蓄力双防"],
            )
    if unresolved_profile_adapter(program, use, {
        "power", "hits", "physical_attack", "magic_attack", "physical_defense", "magic_defense",
    }):
        return CalculationPlaceholderResult(
            missing_parts=["trait_profile_adapter"],
            unknown_factors=["入场选择表或在场光环尚未接正式伤害快照消费者"],
            message="特性效果可只读预演，完整伤害需等待选择表适配。",
        )
    basis = effective_basis(use, slot.skill_id, rule.provenance.basis, records)
    if basis.category not in ("physical", "magic") or not basis.hits:
        return CalculationPlaceholderResult(
            missing_parts=["attack_basis"], unknown_factors=list(rule.pending)
        )
    result = plan(program, use)
    inherited = {(b.definition.id, b.branch.key) for b in program.branches
                 if b.branch.operation == "burst_inheritance" and b.branch.phase == "on_use"}
    unresolved_burst = [d for d in result.decisions
                        if ((d.definition_id, d.branch) in inherited
                            or d.branch == "step_inherit_unknown")
                        and d.status in ("unknown", "conflict")]
    if unresolved_burst:
        return CalculationPlaceholderResult(
            missing_parts=["burst_history"], unknown_factors=[d.reason for d in unresolved_burst],
            message="队伍迸发历史或本次资格尚未确认，暂停继承伤害计算。",
        )
    staged_keys = {(b.definition.id, b.branch.key) for b in program.branches
                   if b.branch.operation == "staged_effect_power"}
    unresolved_stages = [d for d in result.decisions
                         if (d.definition_id, d.branch) in staged_keys
                         and d.status in ("unknown", "conflict")]
    if unresolved_stages:
        return CalculationPlaceholderResult(
            missing_parts=["pre_damage_effect_result"],
            unknown_factors=[d.reason for d in unresolved_stages],
            message="伤害前状态施加结果尚未确认，暂停伤害计算。",
        )
    element_rules = {
        (b.definition.id, b.branch.key) for b in program.branches
        if b.branch.operation == "weather_element"
    }
    element_decisions = [d for d in result.decisions
                         if (d.definition_id, d.branch) in element_rules
                         and d.source_slot == use.used_slot]
    if element_decisions:
        known = [d.change.field.removeprefix("element:") for d in element_decisions
                 if d.status == "proposed" and d.change]
        if len(known) != 1 or any(d.status in ("unknown", "conflict") for d in element_decisions):
            return CalculationPlaceholderResult(
                missing_parts=["weather_skill_element"],
                unknown_factors=[d.reason for d in element_decisions if not d.change],
                message="天气系别尚未确定，暂停伤害计算。",
            )
        if canonical_element_type(context.skill_element_type) != known[0]:
            return CalculationPlaceholderResult(
                missing_parts=["resolved_element_multipliers"],
                unknown_factors=[f"请按实际 {known[0]} 系重新冻结本系、克制及天气倍率"],
                explanation={"resolved_skill_element": known[0]},
                message="技能系别已改变，原系别的倍率不能直接复用。",
            )
    if use.skill_completion == "interrupted":
        return CalculationPlaceholderResult(
            missing_parts=["skill_interrupted"],
            unknown_factors=[*context.unknown_factors, *result.pending],
            message="技能已确认被打断，本次不结算攻击伤害。",
        )
    if use.hit_result in ("blocked", "missed"):
        return CalculationPlaceholderResult(
            missing_parts=["hit_damage"],
            unknown_factors=[*context.unknown_factors, *result.pending],
            message=f"第 {use.hit_index} 段未造成伤害（{use.hit_result}），不结算该段攻击。",
        )
    if use.hit_result == "unknown":
        return CalculationPlaceholderResult(
            missing_parts=["hit_result"],
            unknown_factors=[*context.unknown_factors, *result.pending],
            message=f"第 {use.hit_index} 段是否造成伤害尚未确认。",
        )
    if result.choice_blocked:
        return CalculationPlaceholderResult(
            missing_parts=["skill_choice"],
            unknown_factors=[d.reason for d in result.decisions],
            message="等待玩家确认技能选项。",
        )
    if result.selection_blocked:
        return CalculationPlaceholderResult(
            missing_parts=["charge_selection"],
            unknown_factors=[d.reason for d in result.decisions if not d.change],
            message="蓄力期间未能改选或本次行动已中断，不结算伤害。",
        )
    for d in result.decisions:
        if d.phase == "charge" and (
            not d.change or d.change.unit not in ("charge_released", "charge_bypassed")
        ):
            return CalculationPlaceholderResult(
                missing_parts=["successful_release"],
                unknown_factors=[d.reason] if not d.change else [],
                message="蓄力技能尚未成功释放，本次不结算伤害。",
            )
    unknown = [*context.unknown_factors, *result.pending]
    if not use.confirmed or not slot.confirmed:
        unknown.append("本次使用未确认")
    # Slot.power 是行动发生前已确认的本场运行时覆盖值。未提供时才使用
    # 版本化基础值和 GrowthRecord，避免把数据库中的当前威力再次叠加永久成长。
    power = slot.power if slot.power_is_runtime and slot.power is not None else basis.power
    power_source = (
        "runtime_slot" if slot.power_is_runtime and slot.power is not None else "versioned_basis"
    )
    adjacent, adjacent_unknown = adjacent_bonus(program, use, passive_records)
    unknown.extend(adjacent_unknown)
    if power is not None:
        power += adjacent["power"]
    hits = basis.hits
    dedications = use.dedications if basis.dedication_affected else None
    bonus = DedicationBonus.from_snapshot(dedications) if dedications else None
    if basis.dedication_affected:
        if bonus is None:
            unknown.append("己方队伍奉献层数未知")
        else:
            power = power + bonus.power_add if power is not None else None
            hits = hits + bonus.hit_count_delta if hits is not None else None
            if bonus.poison_layers:
                if use.skill_completion != "completed":
                    unknown.append("奉献·中毒需确认整招完成，未计入伤害预演")
                elif use.target_poison_immunity is None:
                    unknown.append("奉献·中毒需确认目标免疫，未计入伤害预演")
            if bonus.lifesteal_percent:
                unknown.append("奉献·吸血只显示理论预测，实际伤害确认后才能记录治疗")
    response_multiplier = context.response_multiplier
    damage_multiplier = Decimal(1)
    ignore_resistance = False
    for d in result.decisions:
        if d.status in ("unknown", "conflict"):
            unknown.append(f"{d.definition_id} {d.reason}")
        change = d.change
        if not change or d.phase != "on_use":
            continue
        if d.source_slot != use.used_slot and d.target != use.actor_id:
            continue
        if change.unit in ("current_damage_multiply", "current_damage_percent_add"):
            factor = (
                Decimal(change.value)
                if change.unit == "current_damage_multiply"
                else 1 + Decimal(change.value) / 100
            )
            damage_multiplier *= factor
            if any(
                item.definition.id == d.definition_id
                and item.branch.key == d.branch
                and item.mechanism.response
                for item in program.branches
            ):
                response_multiplier = 1
            continue
        if change.unit == "ignore_type_resistance":
            ignore_resistance = True
            continue
        if change.unit not in ("current_multiply", "current_set", "current_add"):
            continue
        if change.field == "power" and (power is not None or change.unit == "current_set"):
            power = _modify(power, change.unit, change.value)
            # 只移除同一应对的旧倍率，天气、换宠等条件修正不消耗应对倍率。
            if any(
                item.definition.id == d.definition_id
                and item.branch.key == d.branch
                and item.mechanism.response
                for item in program.branches
            ):
                response_multiplier = 1
        if change.field == "hits":
            hits = _modify(hits, change.unit, change.value)
    fixed = [
        d.change.value for d in result.proposed if d.change and d.change.unit == "fixed_hit_count"
    ]
    if fixed:
        hits = min(fixed)
    trait_percent = sum(
        d.change.value
        for d in result.proposed
        if d.change and d.change.unit == "current_percent_add" and d.change.field == "power"
    )
    entry_percent = sum(
        d.change.value
        for d in result.proposed
        if d.change
        and d.change.unit == "current_percent_add"
        and d.change.field == f"{basis.category}_attack"
    )
    if entry_percent and context.display_power is None and not context.entry_attack_percent:
        values = stage_components(context)
        if values is None:
            unknown.append("原攻防分项未知，保留已有倍率，未叠加入场加成")
        else:
            values[0] += Decimal(entry_percent) / 100
            names = ("attack_up", "attack_down", "defense_up", "defense_down")
            stage_details = dict(zip(names, map(str, values), strict=True))
            stage_details["source"] = "snapshot_stat_modifiers"
            context = context.model_copy(
                update={
                    "stat_stage_multiplier": stat_stage_multiplier(*values),
                    "rule_resolution_details": {
                        **context.rule_resolution_details,
                        "stat_stage_multiplier": stage_details,
                    },
                }
            )
    passive = [
        d
        for d in result.proposed
        if d.change
        and d.change.unit == "current_stat_percent"
        and d.change.field in ("dual_attack", f"{basis.category}_attack")
    ]
    stats_frozen = context.rule_resolution_details.get("conditional_trait_stats", [])
    if passive and not any(
        isinstance(r, dict) and r.get("role") == "attacker" for r in stats_frozen
    ):
        values = stage_components(context)
        if values is None:
            unknown.append("原攻防分项未知，未叠加持续特性属性")
        else:
            for decision in passive:
                change = decision.change
                if change.field in ("dual_attack", f"{basis.category}_attack"):
                    values[0] += Decimal(change.value) / 100
            names = ("attack_up", "attack_down", "defense_up", "defense_down")
            context = context.model_copy(
                update={
                    "stat_stage_multiplier": stat_stage_multiplier(*values),
                    "rule_resolution_details": {
                        **context.rule_resolution_details,
                        "stat_stage_multiplier": {
                            **dict(zip(names, map(str, values), strict=True)),
                            "source": "snapshot_stat_modifiers",
                        },
                    },
                }
            )
    if self_target:
        # 自伤快照由调用方针对自身完成防御解析，禁止再读取 opponent_* 的贡献。
        stage, defense = Decimal(str(context.stat_stage_multiplier)), None
    else:
        context = resolve_passive_defense(program, use, context, unknown, category=basis.category)
        stage, defense = resolve_charge_defense(program, use, context, unknown)
    details = {
        **context.rule_resolution_details,
        "season_rules": {
            "fingerprint": program.fingerprint,
            **({"attack_target": context.defender_elf_id} if any(
                b.operation == "attack_target" for b in rule.branches
            ) else {}),
            "skill_id": slot.skill_id,
            "power": power,
            "power_after_growth": basis.power,
            "power_source": power_source,
            **({"adjacent_passive_power": adjacent["power"]} if adjacent["power"] else {}),
            "runtime_slot_power": slot.power if slot.power_is_runtime else None,
            "power_after_response": power,
            "hits": hits,
            "dedication_effects": {
                "poison_layers": dedications.layers("poison") if dedications else None,
                "lifesteal_layers": dedications.layers("lifesteal")
                if dedications
                else None,
            },
            "dedications": use.dedications.model_dump(mode="json") if use.dedications else None,
            "charge_defense": defense,
            "entry_attack_percent": entry_percent,
            "trait_power_percent": trait_percent,
            "damage_multiplier": str(damage_multiplier),
            "ignore_type_resistance": ignore_resistance,
            "manual_final_power": context.display_power is not None,
            **({"pre_damage_effects": [r.model_dump(mode="json")
                                       for r in use.pre_damage_effects]}
               if use.pre_damage_effects else {}),
        },
    }
    calculated = calculate_formula(
        context.model_copy(
            update={
                "skill_id": slot.skill_id,
                "skill_category": basis.category,
                "skill_element_type": basis.element,
                "base_power": power,
                "power_multiplier": Decimal(str(context.power_multiplier))
                * (1 + Decimal(trait_percent) / 100),
                "stat_stage_multiplier": stage,
                "response_multiplier": response_multiplier,
                # 伤害倍率在显示威力之后、最终取整之前相乘，复用统一公式入口。
                "unstable_multiplier": Decimal(str(context.unstable_multiplier))
                * damage_multiplier,
                "type_multiplier": (
                    max(Decimal(1), Decimal(str(context.type_multiplier)))
                    if ignore_resistance
                    else context.type_multiplier
                ),
                "hit_count": hits,
                "unknown_factors": unknown,
                "rule_resolution_details": details,
            }
        )
    )
    _append_after_use_resource_events(calculated, result, use)
    _append_after_hit_lifesteal(calculated, program, use, result)
    from app.battle_engine.skill_grants import grants_for_use

    if use.hit_index is not None and use.hit_result == "connected":
        chosen = {c.choice_id: c.option_id for c in use.choices or ()}
        for grant in grants_for_use(program, use):
            mechanism = grant.source.mechanism
            if mechanism.kind != "wing_drain_choice" or chosen.get(grant.choice_id) != "enhanced":
                continue
            healing = (use.hit_damage * mechanism.lifesteal_percent // 100
                       if use.hit_damage is not None else None)
            calculated.secondary_events.append(dict(
                type="lifesteal", source="granted_choice", trigger_scope="per_hit",
                status="ready_for_resolution" if healing is not None else "prediction_only",
                target=use.actor_id, percent=mechanism.lifesteal_percent,
                hit_index=use.hit_index, actual_damage=use.hit_damage, actual_healing=healing,
                requires=[] if healing is not None else ["confirmed_damage_per_hit"],
            ))
    # 奉献副作用只输出提案，不写入状态或治疗事实。中毒在整招结束后一次施加。
    if bonus and bonus.poison_layers:
        completion = use.skill_completion
        if completion == "interrupted":
            calculated.secondary_events.append(
                {
                    "type": "dedication_poison",
                    "status": "skipped",
                    "trigger_scope": "once_after_skill_completion",
                    "layers_per_skill": bonus.poison_layers,
                    "reason": "技能已确认被打断，取消整招后的奉献中毒",
                }
            )
        elif completion != "completed":
            calculated.secondary_events.append(
                {
                    "type": "dedication_poison",
                    "status": "pending_confirmation",
                    "trigger_scope": "once_after_skill_completion",
                    "layers_per_skill": bonus.poison_layers,
                    "completion_confirmed": False,
                    "requires": ["confirmed_full_skill_completion"],
                }
            )
        elif use.target_poison_immunity is None:
            calculated.secondary_events.append(
                {
                    "type": "dedication_poison",
                    "status": "pending_confirmation",
                    "trigger_scope": "once_after_skill_completion",
                    "layers_per_skill": bonus.poison_layers,
                    "completion_confirmed": True,
                    "requires": ["target_poison_immunity"],
                }
            )
        elif use.target_poison_immunity:
            calculated.secondary_events.append(
                {
                    "type": "dedication_poison",
                    "status": "skipped",
                    "trigger_scope": "once_after_skill_completion",
                    "layers_per_skill": bonus.poison_layers,
                    "completion_confirmed": True,
                    "reason": "目标已确认免疫中毒",
                }
            )
        else:
            calculated.secondary_events.append(
                {
                    "type": "dedication_poison",
                    "status": "ready_for_resolution",
                    "trigger_scope": "once_after_skill_completion",
                    "layers_per_skill": bonus.poison_layers,
                    "completion_confirmed": True,
                    "requires": [],
                }
            )
    if bonus and bonus.lifesteal_percent:
        rate_percent = bonus.lifesteal_percent
        single_damage = calculated.explanation.get("single_damage")
        predicted_healing_per_hit = (
            floor_damage(Decimal(single_damage) * Decimal(rate_percent) / Decimal(100))
            if isinstance(single_damage, int)
            else None
        )
        calculated.secondary_events.append(
            {
                "type": "dedication_lifesteal",
                "status": "prediction_only",
                "trigger_scope": "per_hit",
                "rate_percent": rate_percent,
                "rounding": "floor_each_hit",
                "predicted_healing_per_hit": predicted_healing_per_hit,
                "predicted_total_healing": (
                    predicted_healing_per_hit * hits
                    if predicted_healing_per_hit is not None
                    else None
                ),
                "requires": ["confirmed_damage_per_hit"],
            }
        )
    return calculated


def _append_after_hit_lifesteal(
    calculated: CalculationPlaceholderResult, program: Program, use: Use, planned: Plan
) -> None:
    """实际伤害已录入时提出本段吸血，否则只显示理论预测。"""
    if use.hit_result != "connected":
        return
    for decision in planned.decisions:
        if (
            decision.phase != "after_hit"
            or not any(
                b.definition.id == decision.definition_id
                and b.branch.key == decision.branch
                and b.branch.operation in ("lifesteal_from_damage", "heal_from_damage_reduced")
                for b in program.branches
            )
            or decision.status not in ("proposed", "unknown")
        ):
            continue
        item = next(
            (
                compiled
                for compiled in program.branches
                if compiled.definition.id == decision.definition_id
                and compiled.branch.key == decision.branch
            ),
            None,
        )
        if item is None or use.hit_index is None:
            continue
        percent = item.mechanism.percent
        if item.branch.operation == "heal_from_damage_reduced":
            actual_healing = (
                use.damage_reduced * percent // 100
                if decision.status == "proposed" and use.damage_reduced is not None
                else None
            )
            calculated.secondary_events.append(
                {
                    "type": "heal_from_damage_reduced",
                    "source": "rule",
                    "trigger_scope": "per_hit",
                    "status": (
                        "ready_for_resolution" if actual_healing is not None else "prediction_only"
                    ),
                    "target": decision.target,
                    "percent": percent,
                    "hit_index": use.hit_index,
                    "actual_reduced_damage": use.damage_reduced,
                    "actual_healing": actual_healing,
                    "definition_id": decision.definition_id,
                    "requires": (
                        [] if actual_healing is not None else ["confirmed_damage_reduced_per_hit"]
                    ),
                }
            )
            continue
        actual_healing = (
            use.hit_damage * percent // 100
            if decision.status == "proposed" and use.hit_damage is not None
            else None
        )
        single_damage = calculated.explanation.get("single_damage")
        predicted = single_damage * percent // 100 if isinstance(single_damage, int) else None
        calculated.secondary_events.append(
            {
                "type": "lifesteal",
                "source": "rule",
                "trigger_scope": "per_hit",
                "status": (
                    "ready_for_resolution" if actual_healing is not None else "prediction_only"
                ),
                "target": decision.target,
                "percent": percent,
                "hit_index": use.hit_index,
                "actual_damage": use.hit_damage,
                "actual_healing": actual_healing,
                "predicted_healing": predicted,
                "definition_id": decision.definition_id,
                "requires": [] if actual_healing is not None else ["confirmed_damage_per_hit"],
            }
        )


def _append_after_use_resource_events(
    calculated: CalculationPlaceholderResult, planned: Plan, use: Use
) -> None:
    """把已识别的使用后固定资源收益作为只读二级事件返回。

    伤害结果和资源提案分开保存，调用方仍需按正式事件链确认写入。
    整招完成事实缺失时只返回待确认，不把回血或回能当成已发生。
    """
    decisions = (
        decision
        for decision in planned.proposed
        if decision.phase == "after_use" and decision.change is not None
    )
    if use.skill_completion == "completed":
        status = "ready_for_resolution"
        requires: list[str] = []
    else:
        status = "pending_confirmation"
        requires = ["confirmed_full_skill_completion"]
    for decision in decisions:
        change = decision.change
        if change.unit == "requested_max_hp_percent" and change.field == "hp":
            calculated.secondary_events.append(
                {
                    "type": "heal",
                    "source": "rule",
                    "trigger_scope": "after_use",
                    "status": status,
                    "target": decision.target,
                    "value": change.value,
                    "value_unit": "max_hp_percent",
                    "definition_id": decision.definition_id,
                    "branch": decision.branch,
                    "requires": requires,
                }
            )
        elif change.unit == "requested_gain" and change.field == "energy":
            calculated.secondary_events.append(
                {
                    "type": "energy_gain",
                    "source": "rule",
                    "trigger_scope": "after_use",
                    "status": status,
                    "target": decision.target,
                    "value": change.value,
                    "value_unit": "energy",
                    "definition_id": decision.definition_id,
                    "branch": decision.branch,
                    "requires": requires,
                }
            )
        elif change.unit in ("next_attack_add", "next_attack_multiply"):
            calculated.secondary_events.append(
                {
                    "type": "next_attack_power",
                    "source": "rule",
                    "trigger_scope": "next_successful_attack_skill",
                    "status": status,
                    "target": decision.target,
                    "mode": "add" if change.unit == "next_attack_add" else "multiply",
                    "value": change.value,
                    "consumption": "successful_attack_use_even_if_blocked_or_missed",
                    "definition_id": decision.definition_id,
                    "branch": decision.branch,
                    "requires": requires,
                }
            )
        elif change.unit == "leave_battlefield" and change.field == "actor":
            calculated.secondary_events.append(
                {
                    "type": "leave_battlefield",
                    "source": "rule",
                    "trigger_scope": "after_use",
                    "status": status,
                    "target": decision.target,
                    "replacement_selection": "manual",
                    "definition_id": decision.definition_id,
                    "branch": decision.branch,
                    "requires": requires,
                }
            )


def _modify(current: int, unit: str, value: int) -> int:
    if unit == "current_add":
        return current + value
    if unit == "current_subtract":
        return max(0, current - value)
    if unit == "current_multiply":
        return current * value
    return value
