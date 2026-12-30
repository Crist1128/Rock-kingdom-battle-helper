"""普通攻击伤害计算测试。"""

from decimal import Decimal

import pytest

from app.calculation.attack_damage import merge_power_modifiers
from app.calculation.damage_calculator import DamageCalculator
from app.calculation.formula_context import DamageFormulaContext, PanelStats
from app.schemas.damage_layers import damage_layers
from app.services.estimate_service import EstimateService


def test_attack_damage_calculator_calculates_basic_physical_damage() -> None:
    """验证最小普通物理伤害公式：floor((A/D * 37/41) * power)。"""
    context = DamageFormulaContext(
        battle_id="battle_1",
        damage_event_id="damage_1",
        attacker_panel_stats=PanelStats(
            hp=300,
            physical_attack=200,
            physical_defense=100,
            magic_attack=100,
            magic_defense=100,
            speed=100,
        ),
        defender_panel_stats=PanelStats(
            hp=300,
            physical_attack=100,
            physical_defense=100,
            magic_attack=100,
            magic_defense=100,
            speed=100,
        ),
        skill_category="physical",
        base_power=50,
    )

    result = DamageCalculator().calculate(context)

    assert result.status == "calculated"
    assert result.damage_value == 90
    assert result.explanation["single_damage"] == 90


def test_attack_damage_calculator_returns_unavailable_when_context_missing() -> None:
    """上下文缺少面板或威力时不得使用临时假公式。"""
    context = DamageFormulaContext(battle_id="battle_1", damage_event_id="damage_1")

    result = DamageCalculator().calculate(context)

    assert result.status == "formula_unavailable"
    assert "attacker_panel_stats" in result.missing_parts
    assert "defender_panel_stats" in result.missing_parts
    assert "base_power_or_display_power" in result.missing_parts


def _attack(**kwargs):
    panel = PanelStats(
        hp=400, physical_attack=123, physical_defense=105, magic_attack=200,
        magic_defense=200, speed=100,
    )
    return DamageFormulaContext(
        battle_id="audit", attacker_panel_stats=panel, defender_panel_stats=panel,
        **kwargs,
    )


@pytest.mark.parametrize("role,key,value", [
    ("attacker", "physical_attack", 123), ("defender", "physical_defense", 105),
])
def test_exact_boundary_and_reverse_open_end(role, key, value):
    """旧版先除后乘得到 73.999…，反推 73 也不能把等于 74 的端点算进去。"""
    context = _attack(skill_category="physical", base_power=70)
    result = DamageCalculator().calculate(context)
    assert result.damage_value == 74
    payload = dict(context.model_dump(mode="json"), enemy_role=role)
    for observed in (73, 74):
        stats, reasons = EstimateService._infer_attack_or_defense_range(
            payload=payload, observed_damage=observed,
        )
        assert not reasons
        assert (stats[key]["integer_min"] <= value <= stats[key]["integer_max"]) == (observed == 74)


def test_damage_layers_and_manual_final_power():
    context = _attack(
        skill_category="magic", base_power=75, response_multiplier=2, flat_power_bonus=20,
        type_multiplier=0.5, stab_multiplier=1.25, damage_reductions=[0.2, 0.25], hit_count=3,
    )
    result = DamageCalculator().calculate(context)
    layers = damage_layers(context, result)
    assert layers.attack.stat == "magic_attack" and layers.defense.stat == "magic_defense"
    assert Decimal(layers.power.effective) == 170
    assert Decimal(layers.settlement.display_power) == Decimal("106.25")
    assert Decimal(layers.settlement.reduction_product) == Decimal("0.6")
    assert layers.settlement.single == 57
    assert layers.settlement.total == result.damage_value == 171
    context.display_power = 100
    result = DamageCalculator().calculate(context)
    assert result.damage_value == 162
    assert damage_layers(context, result).power is None
    context.defender_panel_stats.magic_defense = 0
    assert damage_layers(context, DamageCalculator().calculate(context)) is None


def test_power_stacking_is_visible_and_does_not_constrain_stats():
    context = _attack(skill_category="magic", base_power=75, power_multiplier=1.5)
    merge_power_modifiers(
        context, {"multiplier": Decimal(1), "flat_power_bonus": 0}, Decimal("1.5"), Decimal(0),
    )
    result = DamageCalculator().calculate(context)
    assert result.unknown_factors and result.confidence < 1
    assert result.damage_value == 152
    layers = damage_layers(context, result)
    assert layers.power.trait == layers.power.skill == "1.5"
    assert EstimateService._infer_attack_or_defense_range(
        payload=context.model_dump(mode="json"), observed_damage=152,
    ) == ({}, ["power_stacking_unverified"])


def test_same_direction_stat_stacking_keeps_estimate_open():
    context = _attack(
        skill_category="magic", base_power=75, stat_stage_multiplier=2,
        rule_resolution_details={"stat_stage_multiplier": {
            "source": "snapshot_stat_modifiers", "attack_up": "0.5", "defense_down": "0.5",
            "attack_down": "0", "defense_up": "0",
        }},
    )
    assert DamageCalculator().calculate(context).damage_value == 135
    assert EstimateService._infer_attack_or_defense_range(
        payload=context.model_dump(mode="json"), observed_damage=135,
    ) == ({}, ["stat_stacking_unverified"])


@pytest.mark.parametrize("level", [1, 37, 60, 79, 80, 99])
def test_level_damage_and_reverse(level):
    from fractions import Fraction

    context = _attack(
        skill_category="physical", base_power=80, attacker_level=level,
        defender_level=79, level_vulnerability="1.4", hit_count=3,
    )
    expected = Fraction(123 * (45 * level + 1000) * 7, 105 * 4100 * 5)
    value = DamageCalculator().calculate(context).damage_value
    assert value == int(expected * 80) * 3
    for role, key, original in [
        ("attacker", "physical_attack", 123), ("defender", "physical_defense", 105),
    ]:
        stats, reasons = EstimateService._infer_attack_or_defense_range(
            payload=dict(context.model_dump(mode="json"), enemy_role=role), observed_damage=value,
        )
        assert not reasons and stats[key]["integer_min"] <= original <= stats[key]["integer_max"]
    context.formula_type = "starfall"
    context.trigger_skill_category = "physical"
    context.trigger_skill_element_type = "火"
    context.effect_layers = 3
    assert DamageCalculator().calculate(context).damage_value == int(expected * 57)
