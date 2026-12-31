"""跨赛季目录、结算与反推边界。"""

import pytest

from app.battle_engine import tactical
from app.calculation.attack_damage import POISON_ONLY_SKILL_ID, AttackDamageCalculator
from app.calculation.formula_context import DamageFormulaContext
from app.core.config import settings
from app.models.static import SkillDefinition
from app.services.estimate_service import EstimateService
from app.services.live_rule_service import groups, match, season_six
from app.services.situation_service import evaluate


def _item(name):
    return next(x for x in season_six(settings.battle_rule_groups).values() if x[2].name == name)


def test_deltas_are_versioned_and_preserve_the_old_program(monkeypatch):
    delta = season_six(settings.battle_rule_groups)
    assert len(delta) == 28
    for key, item in delta.items():
        group, program, definition = item
        assert program.rules.season == "S6"
        source = definition.provenance
        skill = SkillDefinition(
            skill_id=key, skill_name=definition.name, data_version="nrc_s6_20261231",
            raw_description=source.description, skill_category=source.basis.category,
            element_type=source.basis.element, base_power=source.basis.power,
            base_energy_cost=source.basis.energy,
        )
        assert match(skill) == item
        skill.base_energy_cost += 1
        assert match(skill) is None
        skill.data_version = "S5"
        previous = groups((group,)).get(key)
        if previous:
            skill.raw_description = previous[2].provenance.description
            assert match(skill) == previous
        else:
            assert match(skill) is None
    monkeypatch.setattr(settings, "battle_rule_groups", ())
    assert match(skill) is None


@pytest.mark.parametrize(("name", "facts", "value"), [
    ("回旋踢", {"conditions": {"opponent_switched": True}}, 80),
    ("垂死反击", {"conditions": {"actor_hp_percent": 75}}, 50),
    ("未竟之念", {"opponent_energy": 4}, 50),
    ("火龙卷", {"opponent_id": "e", "opponent_effects": [
        {"effect_id": "effect_burn", "layers": 10},
    ]}, 3),
])
def test_s6_current_modifiers(name, facts, value):
    assert evaluate(_item(name), facts)["modifier"] == {"mode": "current_add", "value": value}


def test_entry_traits_keep_both_seasons():
    for amount in (10, 15):
        text = f"每携带1个冰系技能进入战斗，地系技能威力+{amount}%。"
        assert tactical.loadout_bonus(text, "earth", ("ice", "ice", "earth", "water")) == 2 * amount
    for layers in (1, 2):
        text = tactical.CATCH.replace("2层", f"{layers}层")
        assert tactical.CATCH_LAYERS[text] == layers
        assert tactical.ON_STATUS["effect_freeze", text] == (("effect_energy_cost_up_layered", 1),)


def test_poison_only_skill_cannot_produce_attack_estimates():
    fields = dict(skill_id=POISON_ONLY_SKILL_ID, base_power=80, skill_category="magic")
    ctx = DamageFormulaContext(battle_id="test", **fields)
    assert AttackDamageCalculator().calculate(ctx).missing_parts == ["non_damage_skill"]
    assert EstimateService._attack_formula_factor(fields) is None
