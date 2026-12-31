"""普通攻击伤害计算。

本模块只做“已经解析好的公式输入”的纯数学计算，不负责判断应对是否成功、天气是否生效、
减伤来源是否合法等业务分支。这些分支后续由 RuleResolver / ModifierResolver 提供。
"""

from decimal import Decimal
from fractions import Fraction
from math import prod
from typing import Any

from app.calculation.formula_context import CalculationPlaceholderResult, DamageFormulaContext

# 万毒鸩羽的威力仅供换算中毒，不能用于直接伤害或据此反推攻防。
POISON_ONLY_SKILL_ID = "rocom_skill_f3debd5b71"


def level_factor(level: int) -> Fraction:
    """按出招等级计算，60 级恰好为 37/41。"""
    return Fraction(level * 45 + 1000, 4100)


PVP_LEVEL_FACTOR = level_factor(60)


def as_decimal(value: Fraction) -> Decimal:
    """仅将精确比值转为展示或证据用的小数。"""
    return Decimal(value.numerator) / value.denominator


def stage_terms(context: DamageFormulaContext) -> tuple[Decimal, Decimal] | None:
    """只有快照四项与实际倍率一致时才还原分子和分母，手动覆盖不能倒猜。"""
    stage = context.rule_resolution_details.get("stat_stage_multiplier")
    if not isinstance(stage, dict) or stage.get("source") not in {
        "snapshot_stat_modifiers", "manual_stat_layers",
    }:
        return None
    try:
        top = 1 + Decimal(stage["attack_up"]) + Decimal(stage["defense_down"])
        bottom = 1 + Decimal(stage["attack_down"]) + Decimal(stage["defense_up"])
        if bottom > 0 and top / bottom == Decimal(str(context.stat_stage_multiplier)):
            return top, bottom
    except (KeyError, ArithmeticError, TypeError, ValueError):
        return None
    return None


def merge_power_modifiers(
    context: DamageFormulaContext, skill: dict[str, Any], trait: Decimal, extra: Decimal,
) -> None:
    """在规则解析结果上追加槽位、特性和固定加值，保留来源给预览与快照。"""
    if context.type_multiplier < 1 and any(
        row.get("ignore_resistance") for row in skill.get("items", [])
    ):
        context.rule_resolution_details["ignored_resistance"] = str(context.type_multiplier)
        context.type_multiplier = Decimal(1)
    skill_factor = Decimal(str(context.power_multiplier)) * skill["multiplier"]
    context.power_multiplier = skill_factor * trait
    if skill_factor != 1 and trait != 1 and context.display_power is None:
        context.unknown_factors.append("技能与特性威力倍率暂按相乘，叠加方式待实测")
    context.flat_power_bonus = (
        Decimal(str(context.flat_power_bonus)) + skill["flat_power_bonus"] + extra
    )
    context.rule_resolution_details["power_factors"] = {
        "skill": str(skill_factor), "trait": str(trait),
    }


def apply_current_attack(context: DamageFormulaContext, change: dict) -> None:
    """仅作用于本次伤害。预览和补录都在合并已有修正后应用同一分支。"""
    details = context.rule_resolution_details
    factors = details["power_factors"]
    value = Decimal(change["value"])
    if change["mode"] in {"current_add", "current_subtract"}:
        sign = -1 if change["mode"] == "current_subtract" else 1
        context.flat_power_bonus = Decimal(str(context.flat_power_bonus)) + sign * value
    elif change["mode"] == "current_multiply":
        context.power_multiplier = Decimal(str(context.power_multiplier)) * value
        factors["skill"] = str(Decimal(factors["skill"]) * value)
        if Decimal(factors["trait"]) != 1 and context.display_power is None:
            context.unknown_factors.append("技能与特性威力倍率暂按相乘，叠加方式待实测")
    elif change["mode"] == "current_percent_add":
        multiplier = Decimal(1) + value / Decimal(100)
        context.power_multiplier = Decimal(str(context.power_multiplier)) * multiplier
        factors["skill"] = str(Decimal(factors["skill"]) * multiplier)
        if Decimal(factors["trait"]) != 1 and context.display_power is None:
            context.unknown_factors.append("技能与特性威力倍率暂按相乘，叠加方式待实测")
    else:
        raise ValueError("本次威力修正类型未支持")
    details["current_attack"] = change


def effective_power(context: DamageFormulaContext) -> Decimal:
    """威力倍率作用于应对后的基础威力与全部固定加值之和。"""
    return (
        Decimal(str(context.base_power)) * Decimal(str(context.response_multiplier))
        + Decimal(str(context.flat_power_bonus))
    ) * Decimal(str(context.power_multiplier))


def display_power(context: DamageFormulaContext) -> Decimal:
    """手填显示威力已经含本系、克制、攻防和天气。"""
    if context.display_power is not None:
        return Decimal(str(context.display_power))
    return (
        effective_power(context)
        * Decimal(str(context.stat_stage_multiplier))
        * Decimal(str(context.stab_multiplier))
        * Decimal(str(context.type_multiplier))
        * Decimal(str(context.weather_multiplier))
    )


def attack_factor(context: DamageFormulaContext) -> Fraction:
    """正算、反推共享单段系数。循环小数在最终取整前保持精确比值。"""
    if context.display_power is not None:
        power = Fraction(str(context.display_power))
    else:
        terms = stage_terms(context)
        stage = (Fraction(terms[0]) / Fraction(terms[1]) if terms
                 else Fraction(str(context.stat_stage_multiplier)))
        power = (
            Fraction(effective_power(context)) * stage * Fraction(str(context.stab_multiplier))
            * Fraction(str(context.type_multiplier)) * Fraction(str(context.weather_multiplier))
        )
    return (
        level_factor(context.attacker_level) * power * Fraction(context.level_vulnerability)
        * Fraction(str(context.unstable_multiplier))
        * prod(1 - Fraction(str(item)) for item in context.damage_reductions)
    )


class AttackDamageCalculator:
    """最小可用普通攻击伤害计算器。"""

    SUPPORTED_CATEGORIES = {"physical", "magic"}

    def calculate(self, context: DamageFormulaContext) -> CalculationPlaceholderResult:
        """计算单段或固定段数普通攻击伤害。"""
        if context.skill_id == POISON_ONLY_SKILL_ID:
            return CalculationPlaceholderResult(
                status="formula_unavailable", formula_type="attack",
                context_id=context.damage_event_id, missing_parts=["non_damage_skill"],
                unknown_factors=["中毒与中毒印记的层数需按实战确认"],
                message="万毒鸩羽不造成直接伤害，威力仅用于计算中毒效果。",
            )
        missing_parts = self._validate_context(context)
        if missing_parts:
            return CalculationPlaceholderResult(
                status="formula_unavailable",
                formula_type="attack",
                context_id=context.damage_event_id,
                missing_parts=missing_parts,
                unknown_factors=context.unknown_factors.copy(),
                message="普通攻击伤害上下文不完整，无法计算。",
            )

        offense, defense = self._select_offense_defense(context)
        reductions = [Decimal(str(item)) for item in context.damage_reductions]
        reduction_product = prod((1 - item for item in reductions), start=Decimal(1))
        hit_count = max(int(context.hit_count or 1), 1)
        hit_rule_details = context.rule_resolution_details.get("hit_rule", {})
        hit_count_source = (
            hit_rule_details.get("source")
            if isinstance(hit_rule_details, dict)
            else "context"
        )
        raw_single = Fraction(offense) * attack_factor(context) / Fraction(defense)
        single_damage = max(0, raw_single // 1)
        total_damage = single_damage * hit_count

        return CalculationPlaceholderResult(
            status="calculated",
            formula_type="attack",
            damage_value=total_damage,
            confidence=1.0 if not context.unknown_factors else 0.5,
            context_id=context.damage_event_id,
            unknown_factors=context.unknown_factors.copy(),
            message="普通攻击伤害计算完成。",
            explanation={
                "offense_stat": str(offense),
                "defense_stat": str(defense),
                "display_power": str(display_power(context)),
                "unstable_multiplier": str(context.unstable_multiplier),
                "damage_reductions": [str(item) for item in reductions],
                "reduction_product": str(reduction_product),
                "raw_single_damage": str(as_decimal(raw_single)),
                "single_damage": single_damage,
                "hit_count": hit_count,
                "hit_count_source": hit_count_source or "context",
                "total_damage": total_damage,
                "rule_resolution_enabled": context.rule_resolution_enabled,
                "rule_resolution_details": context.rule_resolution_details,
            },
        )

    def _validate_context(self, context: DamageFormulaContext) -> list[str]:
        """返回缺失字段列表；列表为空表示可计算。"""
        missing: list[str] = []
        if context.formula_type != "attack":
            missing.append("unsupported_formula_type")
        if context.attacker_panel_stats is None:
            missing.append("attacker_panel_stats")
        if context.defender_panel_stats is None:
            missing.append("defender_panel_stats")
        if context.defender_panel_stats and context.skill_category in self.SUPPORTED_CATEGORIES:
            if getattr(context.defender_panel_stats, context.skill_category + "_defense") <= 0:
                missing.append("positive_defense_stat")
        if context.skill_category not in self.SUPPORTED_CATEGORIES:
            missing.append("skill_category")
        if context.display_power is None and context.base_power is None:
            missing.append("base_power_or_display_power")
        return missing

    def _select_offense_defense(self, context: DamageFormulaContext) -> tuple[Decimal, Decimal]:
        """根据技能类别选择物攻/物防或魔攻/魔防。"""
        assert context.attacker_panel_stats is not None
        assert context.defender_panel_stats is not None
        if context.skill_category == "physical":
            return (
                Decimal(context.attacker_panel_stats.physical_attack),
                Decimal(context.defender_panel_stats.physical_defense),
            )
        return (
            Decimal(context.attacker_panel_stats.magic_attack),
            Decimal(context.defender_panel_stats.magic_defense),
        )
