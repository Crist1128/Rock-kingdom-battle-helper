"""条件增威、临时与永久能耗、改选蓄力招式的隔离预演。"""

from decimal import Decimal

import pytest

from app.battle_engine.attack import preview_attack
from app.battle_engine.catalog import version_file
from app.battle_engine.choices import available_choices, validate_choices
from app.battle_engine.compiler import compile_rules
from app.battle_engine.cost import preview_cost
from app.battle_engine.dedication import (
    DedicationAllocation,
    RandomDedicationInput,
    apply_random_dedication,
)
from app.battle_engine.growth import accepted_growth
from app.battle_engine.mechanisms import MissingFact, NotTriggered, SkillCooldown
from app.battle_engine.planner import plan, plan_hits
from app.battle_engine.replay import PreviewRecord, record_preview, replay_preview
from app.battle_engine.schema import (
    ActionFacts,
    ActiveEffect,
    ChargeContext,
    ChoiceOption,
    ChoiceSelection,
    DedicationSnapshot,
    OpponentAction,
    SkillChoice,
    Slot,
    Use,
)
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.data_pipeline.rocom.season_rules import infer
from app.services.data_packages.archive import encode
from app.services.rule_tuning_service import _parameters
from app.tests.test_season_rules import _attack, _context, _use


def _facts(**facts):
    return _use().model_copy(update={"conditions": ActionFacts(**facts)})


def _base(text, energy=5):
    data = _attack("造成物伤，" + text).rules.payload()
    data["definitions"][0]["provenance"]["basis"]["energy"] = energy
    return compile_rules(encode(data))


@pytest.mark.parametrize(
    ("text", "facts", "power", "hits"),
    [
        ("若敌方本回合更换精灵，本次技能威力+100。", dict(opponent_switched=True), 130, 1),
        ("若敌方本回合更换精灵，本次技能威力翻倍。", dict(opponent_switched=True), 60, 1),
        ("3连击，若敌方本回合更换精灵，本次技能连击数+3。", dict(opponent_switched=True), 30, 6),
        ("若上回合使用状态技能，本次技能威力+55。", dict(previous_status=True), 85, 1),
        ("若上回合应对成功，本次技能威力+180。", dict(previous_response=True), 210, 1),
        ("自己生命大于80%时，本次技能威力+75。", dict(actor_hp_percent=80), 30, 1),
        ("自己生命大于80%时，本次技能威力+75。", dict(actor_hp_percent=80.01), 105, 1),
        ("3连击，若自己的生命低于50%，本次技能连击数+2。", dict(actor_hp_percent=50), 30, 3),
        ("3连击，若自己的生命低于50%，本次技能连击数+2。", dict(actor_hp_percent=49.99), 30, 5),
        ("自己有减益时，本次技能威力+40。", dict(debuff_layers=3), 70, 1),
        ("敌方每有1只力竭精灵，本次技能威力+30。", dict(defeated_opponents=2), 90, 1),
        ("1连击，若先于敌方攻击，改为3连击。", dict(order="first"), 30, 3),
        ("2连击，若后手攻击，改为3连击。", dict(order="first"), 30, 2),
        ("天气为暴风雪时，本次技能威力+50", dict(weather=["weather_blizzard"]), 80, 1),
    ],
)
def test_current_attack_conditions(text, facts, power, hits):
    program = _base(text)
    assert not program.rules.definitions[0].pending
    result = preview_attack(program, _facts(**facts), _context())
    assert result.explanation["display_power"] == str(power)
    assert result.explanation["hit_count"] == hits
    assert not accepted_growth(plan(program, _facts(**facts)), frozenset())
    assert preview_attack(program, _use(), _context()).unknown_factors
    assert "value" in [p.field for p in _parameters(program.rules.definitions[0], {})]


@pytest.mark.parametrize(
    ("description", "operation"),
    [
        ("自己脱离。", "self_leave_battlefield"),
        ("下次攻击技能威力翻倍。", "next_attack_power"),
        ("减伤100%，应对攻击：减免的伤害变为回复自己生命。", "heal_from_damage_reduced"),
    ],
)
def test_high_frequency_manual_mechanisms_are_compiled(description, operation):
    program = _attack(description)
    assert not program.rules.definitions[0].pending
    assert any(branch.branch.operation == operation for branch in program.branches)


@pytest.mark.parametrize(
    ("description", "field", "value"),
    [
        ("造成物伤，自己回复20%生命。", "hp", 20),
        ("造成物伤，自己回复2能量。", "energy", 2),
    ],
)
def test_attack_fixed_resource_gain_is_preserved_as_after_use_preview(
    description, field, value
):
    program = _attack(description)
    completed = _use().model_copy(update={"skill_completion": "completed"})
    proposed = plan(program, completed).proposed
    assert len(proposed) == 1
    assert proposed[0].phase == "after_use"
    assert proposed[0].change.field == field and proposed[0].change.value == value

    result = preview_attack(program, completed, _context())
    assert len(result.secondary_events) == 1
    event = result.secondary_events[0]
    assert event["status"] == "ready_for_resolution"
    assert event["trigger_scope"] == "after_use"
    assert event["value"] == value
    assert event["value_unit"] == ("max_hp_percent" if field == "hp" else "energy")

    pending = preview_attack(program, _use(), _context())
    assert pending.secondary_events[0]["status"] == "pending_confirmation"
    assert pending.secondary_events[0]["requires"] == ["confirmed_full_skill_completion"]
    interrupted = _use().model_copy(update={"skill_completion": "interrupted"})
    assert preview_attack(program, interrupted, _context()).secondary_events == []


@pytest.mark.parametrize(
    ("description", "field", "value"),
    [
        ("造成物伤，敌方每有1层冻结，自己回复1能量。", "energy", 3),
        ("造成物伤，敌方每有1层冻结，自己回复10%生命。", "hp", 30),
    ],
)
def test_state_layer_resource_gain_uses_the_frozen_opponent_snapshot(description, field, value):
    effects = {"冻结": ("effect_freeze", "elf")}
    branches, pending, hits = infer(description, "skill", effects, "physical")
    assert not pending and hits == 1
    assert len(branches) == 1
    assert branches[0]["phase"] == "after_use"
    assert branches[0]["operation"] == ("energy_gain" if field == "energy" else "heal_percent")

    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0]["branches"] = branches
    program = compile_rules(encode(data))
    use = _use().model_copy(
        update={
            "opponent_id": "enemy",
            "opponent_effects": (ActiveEffect(effect_id="effect_freeze", layers=3),),
            "skill_completion": "completed",
        }
    )
    decision = plan(program, use).proposed[0]
    assert decision.change.field == field and decision.change.value == value
    empty = use.model_copy(update={"opponent_effects": ()})
    assert not plan(program, empty).proposed


@pytest.mark.parametrize(
    ("description", "category", "effect_names", "expected"),
    [
        ("选择：自己回复25%生命或回复8能量。", "status", {}, {"heal_percent", "energy_gain"}),
        (
            "选择：敌方获得7层灼烧或物防-90%。",
            "status",
            {
                "灼烧": ("effect_burn", "elf"),
                "物防降低": ("effect_physical_defense_down_layered", "elf"),
            },
            {"add_layers"},
        ),
        (
            "选择：自己生命大于80%时威力+50或应对状态时自己回复35%生命。",
            "magic",
            {"物防降低": ("effect_physical_defense_down_layered", "elf")},
            {"conditional_modifier", "heal_percent"},
        ),
        (
            "选择：每次使用后威力永久+20或应对状态时本次技能威力+100%。",
            "magic",
            {},
            {"slot_power", "current_attack"},
        ),
    ],
)
def test_choice_parser_preserves_stable_options_and_only_builds_supported_actions(
    description, category, effect_names, expected
):
    from app.data_pipeline.rocom.season_rules import infer, infer_choice

    selected = infer_choice(description, effect_names, category)
    assert selected and len(selected["choices"]) == 1
    choice = selected["choices"][0]
    assert len(choice["options"]) == 2
    assert {branch["operation"] for branch in selected["branches"]} == expected
    assert all(
        branch["choice_id"] == choice["id"]
        for branch in selected["branches"]
        if "choice_id" in branch
    )
    actions, pending, hits = infer(description, "skill", effect_names, category)
    assert actions == selected["branches"] and pending == selected["pending"]
    assert hits == selected["hits"]


def test_choice_use_requires_one_selected_option_and_never_executes_both():
    from app.data_pipeline.rocom.season_rules import infer_choice

    selected = infer_choice("选择：自己回复25%生命或回复8能量。", {}, "status")
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"][0].update(
        choices=selected["choices"], branches=selected["branches"], pending=selected["pending"]
    )
    program = compile_rules(encode(data))
    use = _use()
    assert available_choices(program, use) == program.rules.definitions[0].choices
    result = plan(program, use)
    assert result.choice_blocked and not result.proposed
    assert preview_attack(program, use, _context()).missing_parts == ["skill_choice"]
    assert "技能的二选一结果" in preview_cost(program, use).unknown_factors[0]

    selected_heal = use.model_copy(
        update={"choices": (ChoiceSelection(choice_id="choice_1", option_id="option_1"),)}
    )
    assert not validate_choices(program, selected_heal)
    heal = plan(program, selected_heal)
    assert [(d.change.field, d.change.value) for d in heal.proposed] == [("hp", 25)]
    assert heal.pending == ()

    selected_energy = use.model_copy(
        update={"choices": (ChoiceSelection(choice_id="choice_1", option_id="option_2"),)}
    )
    energy = plan(program, selected_energy)
    assert [(d.change.field, d.change.value) for d in energy.proposed] == [("energy", 8)]
    assert energy.pending == ()

    invalid = use.model_copy(
        update={"choices": (ChoiceSelection(choice_id="choice_1", option_id="third_option"),)}
    )
    with pytest.raises(ValueError, match="不属于当前技能"):
        plan(program, invalid)
    with pytest.raises(ValueError, match="选择选项 ID 重复"):
        SkillChoice(
            id="duplicate",
            options=(ChoiceOption(id="one", label="一"), ChoiceOption(id="one", label="重复")),
        )


def test_choice_options_apply_conditions_only_after_player_selection():
    from app.data_pipeline.rocom.season_rules import infer_choice

    selected = infer_choice(
        "选择：自己生命大于80%时威力+50或应对状态时自己回复35%生命。", {}, "magic"
    )
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"][0].update(
        choices=selected["choices"], branches=selected["branches"], pending=selected["pending"]
    )
    program = compile_rules(encode(data))
    use = _use().model_copy(
        update={
            "choices": (ChoiceSelection(choice_id="choice_1", option_id="option_1"),),
            "conditions": ActionFacts(actor_hp_percent=81),
        }
    )
    assert preview_attack(program, use, _context()).explanation["display_power"] == "80"
    low = use.model_copy(update={"conditions": ActionFacts(actor_hp_percent=80)})
    assert preview_attack(program, low, _context()).explanation["display_power"] == "30"

    response = use.model_copy(
        update={
            "choices": (ChoiceSelection(choice_id="choice_1", option_id="option_2"),),
            "response": "status",
        }
    )
    assert [(d.change.field, d.change.value) for d in plan(program, response).proposed] == [
        ("hp", 35)
    ]
    unknown_response = response.model_copy(update={"response": None})
    decisions = plan(program, unknown_response).decisions
    assert [(d.branch, d.status) for d in decisions if d.branch.endswith("option_2_1")] == [
        ("heal_option_2_1", "unknown")
    ]


def test_selected_partially_understood_option_is_not_partially_executed():
    from app.data_pipeline.rocom.season_rules import infer_choice

    selected = infer_choice(
        "选择：本次技能威力+40，使用后自己生命-10%或自己生命低于50%时本次技能威力+100。",
        {},
        "magic",
    )
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"][0].update(
        choices=selected["choices"], branches=selected["branches"], pending=selected["pending"]
    )
    program = compile_rules(encode(data))
    first = _use().model_copy(
        update={"choices": (ChoiceSelection(choice_id="choice_1", option_id="option_1"),)}
    )
    result = plan(program, first)
    assert result.choice_blocked and not result.proposed
    assert "使用后自己生命-10%" in result.decisions[0].reason
    second = first.model_copy(
        update={
            "choices": (ChoiceSelection(choice_id="choice_1", option_id="option_2"),),
            "conditions": ActionFacts(actor_hp_percent=40),
        }
    )
    assert len(plan(program, second).proposed) == 1


def test_choice_power_bonus_and_debuff_cost_prefix_are_normalized():
    from app.data_pipeline.rocom.season_rules import infer_choice

    power = infer_choice("选择：威力+20或威力+40。", {}, "physical")
    assert power is not None
    assert power["pending"] == []
    assert [
        (branch["choice_option"], branch["operation"], branch["params"]["value"])
        for branch in power["branches"]
    ] == [("option_1", "current_attack", 20), ("option_2", "current_attack", 40)]
    status_power = infer_choice("选择：威力+20或威力+40。", {}, "status")
    assert status_power is not None
    assert status_power["branches"] == []
    assert len(status_power["pending"]) == 2

    debuff_cost = infer_choice(
        "造成魔伤，自己有减益时本技能能耗-1，选择：自己获得萌化或解除萌化。",
        {"萌化": ("effect_cute_regression", "elf")},
        "magic",
    )
    assert debuff_cost is not None
    assert len(debuff_cost["branches"]) == 3
    branch = debuff_cost["branches"][0]
    assert branch["operation"] == "conditional_modifier"
    assert branch["params"] == {
        "condition": {"kind": "debuff"},
        "field": "energy",
        "mode": "reduce",
        "value": 1,
    }
    assert debuff_cost["pending"] == []
    assert [b["choice_option"] for b in debuff_cost["branches"][1:]] == [
        "option_1", "option_2",
    ]


def test_unrecognized_choice_prefix_remains_in_candidate_pending():
    from app.data_pipeline.rocom.season_rules import infer_choice

    selected = infer_choice(
        "造成魔伤，符合神秘条件时获得未知效果，选择：威力+20或威力+40。", {}, "magic"
    )
    assert selected is not None
    assert selected["pending"] == ["符合神秘条件时获得未知效果。"]
    assert [branch["params"]["value"] for branch in selected["branches"]] == [20, 40]


@pytest.mark.parametrize(
    ("description", "kind"),
    [
        ("己方队伍获得1次奉献：威力+20。", "power"),
        ("己方队伍获得2次奉献：连击+1。", "hits"),
        ("己方队伍获得1次奉献：敌方获得2层中毒。", "poison"),
        ("己方队伍获得1次奉献：能耗-2。", "energy"),
        ("己方队伍获得1次奉献：获得10%吸血。", "lifesteal"),
    ],
)
def test_targeted_dedication_gain_is_team_scoped_and_capped_by_schema(description, kind):
    branches, pending, _ = infer(description, "skill", {}, "status")
    assert pending == []
    assert len(branches) == 1
    assert branches[0]["operation"] == "dedication_gain"
    assert branches[0]["target"] == "actor_side"
    assert branches[0]["params"]["kinds"] == [kind]
    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0]["branches"] = branches
    data["definitions"][0]["pending"] = pending
    proposed = plan(compile_rules(encode(data)), _use()).proposed
    assert proposed[0].change.field == f"dedication:{kind}"
    assert proposed[0].change.unit == "requested_dedication_layers"


def test_dedication_affected_skill_grows_energy_once_per_confirmed_use():
    program = _base("本技能会受奉献影响，每被影响1次，能耗永久+1。", energy=0)
    no_dedication = _use().model_copy(
        update={"dedications": DedicationSnapshot.model_validate({"counts": []})}
    )
    assert not _growth(program, no_dedication)

    missing = _use().model_copy(update={"dedications": None})
    missing_plan = plan(program, missing)
    assert missing_plan.proposed == ()
    assert any("奉献层数快照未知" in item.reason for item in missing_plan.decisions)

    affected = _use().model_copy(update={
        "dedications": DedicationSnapshot.model_validate({"counts": [
            {"kind": "poison", "layers": 1}
        ]})
    })
    first = _growth(program, affected)
    assert len(first) == 1
    assert first[0].field == "energy" and first[0].value == 1
    assert preview_cost(program, _use(), first).cost == 1

    second_use = affected.model_copy(update={"action_id": "next"})
    second = _growth(program, second_use)
    assert preview_cost(program, _use(), (*first, *second)).cost == 2

    interrupted = affected.model_copy(update={
        "charge": ChargeContext(turn=2, outcome="interrupted")
    })
    assert not _growth(program, interrupted)

    interrupted_skill = affected.model_copy(update={"skill_completion": "interrupted"})
    assert not _growth(program, interrupted_skill)

    unknown_skill = affected.model_copy(update={"skill_completion": "unknown"})
    unknown_plan = plan(program, unknown_skill)
    assert any("整招是否完成尚未确认" in item.reason for item in unknown_plan.decisions)


def test_team_dedications_boost_every_marked_skill_and_missing_snapshot_is_unknown():
    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0]["provenance"]["basis"]["dedication_affected"] = True
    program = compile_rules(encode(data))
    use = _use().model_copy(update={
        "dedications": DedicationSnapshot.model_validate({"counts": [
            {"kind": "power", "layers": 2},
            {"kind": "hits", "layers": 3},
            {"kind": "energy", "layers": 1},
        ]})
    })
    preview = preview_attack(program, use, _context())
    assert (
        preview.explanation["rule_resolution_details"]["season_rules"]["power_after_response"]
        == 70
    )
    assert preview.explanation["rule_resolution_details"]["season_rules"]["hits"] == 4
    assert preview_cost(program, use).cost == 0
    missing = use.model_copy(update={"dedications": None})
    assert "己方队伍奉献层数未知" in preview_attack(program, missing, _context()).unknown_factors
    assert "己方队伍奉献层数未知" in preview_cost(program, missing).unknown_factors


def test_dedication_side_effects_remain_predictions_until_battle_facts_are_confirmed():
    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0]["provenance"]["basis"]["dedication_affected"] = True
    data["definitions"][0]["provenance"]["basis"]["hits"] = 3
    program = compile_rules(encode(data))
    use = _use().model_copy(update={
        "dedications": DedicationSnapshot.model_validate({
            "counts": [
                {"kind": "poison", "layers": 1},
                {"kind": "lifesteal", "layers": 2},
            ]
        })
    })

    result = preview_attack(program, use, _context())

    ordinary = preview_attack(_attack("造成物伤。"), use, _context())
    assert not ordinary.secondary_events
    assert "奉献·中毒需确认整招完成，未计入伤害预演" in result.unknown_factors
    assert "奉献·吸血只显示理论预测，实际伤害确认后才能记录治疗" in result.unknown_factors
    details = result.explanation["rule_resolution_details"]["season_rules"]["dedication_effects"]
    assert details == {"poison_layers": 1, "lifesteal_layers": 2}
    assert result.secondary_events == [
        {
            "type": "dedication_poison",
            "status": "pending_confirmation",
            "trigger_scope": "once_after_skill_completion",
            "layers_per_skill": 2,
            "completion_confirmed": False,
            "requires": ["confirmed_full_skill_completion"],
        },
        {
            "type": "dedication_lifesteal",
            "status": "prediction_only",
            "trigger_scope": "per_hit",
            "rate_percent": 20,
            "rounding": "floor_each_hit",
            "predicted_healing_per_hit": result.explanation["single_damage"] * 20 // 100,
            "predicted_total_healing": result.explanation["single_damage"] * 20 // 100 * 3,
            "requires": ["confirmed_damage_per_hit"],
        },
    ]


def test_dedication_poison_requires_completion_then_immunity_and_can_be_resolved():
    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0]["provenance"]["basis"]["dedication_affected"] = True
    program = compile_rules(encode(data))
    snapshot = DedicationSnapshot.model_validate({"counts": [{"kind": "poison", "layers": 1}]})

    completed_unknown = _use().model_copy(update={
        "dedications": snapshot,
        "skill_completion": "completed",
    })
    pending = preview_attack(program, completed_unknown, _context())
    assert "奉献·中毒需确认目标免疫，未计入伤害预演" in pending.unknown_factors
    assert pending.secondary_events[0]["requires"] == ["target_poison_immunity"]

    immune = completed_unknown.model_copy(update={"target_poison_immunity": True})
    skipped = preview_attack(program, immune, _context())
    assert skipped.secondary_events[0]["status"] == "skipped"

    susceptible = completed_unknown.model_copy(update={"target_poison_immunity": False})
    ready = preview_attack(program, susceptible, _context())
    assert ready.secondary_events[0]["status"] == "ready_for_resolution"
    assert ready.secondary_events[0]["requires"] == []


def test_completed_multi_hit_skill_must_be_marked_on_final_hit():
    with pytest.raises(ValueError, match="整招完成只能标记在最后一段"):
        Use.model_validate({
            **_use().model_dump(),
            "hit_index": 1,
            "hit_count": 2,
            "hit_result": "connected",
            "skill_completion": "completed",
        })


def test_interrupted_skill_does_not_produce_attack_damage_preview():
    program = _attack("造成物伤。")
    interrupted = _use().model_copy(update={"skill_completion": "interrupted"})
    result = preview_attack(program, interrupted, _context())
    assert result.status == "formula_unavailable"
    assert result.missing_parts == ["skill_interrupted"]
    assert result.damage_value is None


@pytest.mark.parametrize("hit_result", ["blocked", "missed"])
def test_non_connected_hit_does_not_produce_attack_damage_preview(hit_result):
    program = _attack("造成物伤。")
    use = _use().model_copy(update={
        "hit_index": 1,
        "hit_count": 2,
        "hit_result": hit_result,
    })
    result = preview_attack(program, use, _context())
    assert result.missing_parts == ["hit_damage"]
    assert result.damage_value is None


def test_unknown_hit_result_keeps_attack_preview_pending():
    program = _attack("造成物伤。")
    use = _use().model_copy(update={
        "hit_index": 1,
        "hit_count": 2,
        "hit_result": "unknown",
    })
    result = preview_attack(program, use, _context())
    assert result.missing_parts == ["hit_result"]
    assert result.damage_value is None


def test_dedication_snapshot_rejects_duplicates_and_more_than_99_layers():
    with pytest.raises(ValueError, match="不能重复"):
        DedicationSnapshot.model_validate({"counts": [
            {"kind": "power", "layers": 1}, {"kind": "power", "layers": 2}
        ]})
    with pytest.raises(ValueError):
        DedicationSnapshot.model_validate({"counts": [{"kind": "power", "layers": 100}]})


def test_random_dedication_requires_manual_confirmation_and_merges_by_kind():
    snapshot = DedicationSnapshot.model_validate(
        {"counts": [{"kind": "power", "layers": 98}, {"kind": "hits", "layers": 2}]}
    )
    result = RandomDedicationInput(
        expected_layers=3,
        allocations=(
            DedicationAllocation(kind="power", layers=3),
        ),
        source="manual",
        confirmed=True,
    )
    merged = apply_random_dedication(snapshot, result)
    assert merged.layers("power") == 99
    assert merged.layers("hits") == 2

    for incomplete in (
        result.model_copy(update={"confirmed": False}),
        result.model_copy(update={"expected_layers": 2}),
        result.model_copy(update={"allocations": ()}),
    ):
        with pytest.raises(ValueError):
            apply_random_dedication(snapshot, incomplete)


def test_random_dedication_can_use_the_same_contract_for_future_ocr():
    result = RandomDedicationInput(
        expected_layers=2,
        allocations=(
            DedicationAllocation(kind="poison", layers=1),
            DedicationAllocation(kind="lifesteal", layers=1),
        ),
        source="ocr",
        confirmed=True,
    )
    merged = apply_random_dedication(DedicationSnapshot(), result)
    assert merged.layers("poison") == 1
    assert merged.layers("lifesteal") == 1


@pytest.mark.parametrize(
    ("description", "energy", "expected_multiplier"),
    [
        ("造成物伤，若敌方能量小于等于2，造成5倍伤害。", 2, 5),
        ("造成物伤，若敌方能量小于等于2，造成5倍伤害。", 3, 1),
        ("造成物伤，若敌方能量等于0，造成20倍伤害。", 0, 20),
        ("造成物伤，若敌方能量等于0，造成20倍伤害。", 1, 1),
    ],
)
def test_opponent_energy_threshold_changes_attack_multiplier(
    description, energy, expected_multiplier
):
    program = _attack(description)
    use = _use().model_copy(update={"opponent_id": "enemy", "opponent_energy": energy})
    result = preview_attack(program, use, _context())
    assert result.explanation["display_power"] == str(30 * expected_multiplier)
    unknown = use.model_copy(update={"opponent_energy": None})
    assert preview_attack(program, unknown, _context()).unknown_factors


@pytest.mark.parametrize(("defeated", "expected"), [(True, 6), (False, None), (None, None)])
def test_kill_reward_requires_confirmed_current_opponent_defeat(defeated, expected):
    description = "造成物伤，若使用本技能击败敌方，回复6能量。"
    program = _attack(description)
    use = _use().model_copy(
        update={
            "opponent_id": "enemy",
            "conditions": ActionFacts(opponent_defeated=defeated),
        }
    )
    result = plan(program, use)
    if expected is None:
        assert not result.proposed
        assert result.decisions[0].status == ("unknown" if defeated is None else "skipped")
    else:
        assert result.proposed[0].change.value == expected


def test_trait_entry_stat_bonus_is_an_independent_entry_event():
    branches, pending, hits = infer(
        "入场时，获得物攻+100%。",
        "trait",
        {"物攻增加": ("effect_physical_attack_up_layered", "elf")},
        None,
    )
    assert not pending and hits is None
    assert branches[0]["phase"] == "entry"
    assert branches[0]["listen"] == "actor"
    assert branches[0]["params"] == {"effect_id": "effect_physical_attack_up_layered", "layers": 10}
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"] = [
        dict(
            kind="trait",
            id="entry_power",
            name="入场强化",
            source="test",
            elf_ids=["form"],
            branches=branches,
            pending=[],
        )
    ]
    program = compile_rules(encode(data))
    entry = _use().model_copy(update={"trigger": "entry", "used_slot": None})
    decision = plan(program, entry).proposed[0]
    assert decision.phase == "entry" and decision.change.value == 10


@pytest.mark.parametrize(
    ("bonus", "effect_id", "layers"),
    [
        ("全技能能耗-3", "effect_energy_cost_down_layered", 3),
        ("技能威力+20", "effect_skill_power_up_layered", 2),
        ("全技能威力+20", "effect_skill_power_up_layered", 2),
    ],
)
def test_opponent_exit_bonuses_require_the_independent_confirmed_event(
    bonus, effect_id, layers, tmp_path
):
    description = f"敌方精灵离场时，自己获得{bonus}。"
    branches, pending, hits = infer(description, "trait", {"增益": (effect_id, "elf")}, None)
    assert not pending and hits is None
    assert branches[0]["phase"] == "opponent_exit"
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"] = [
        dict(
            kind="trait",
            id="exit_bonus",
            name="离场收益",
            source="test",
            elf_ids=["form"],
            branches=branches,
        )
    ]
    program = compile_rules(encode(data))
    event = Use(
        battle_id="battle",
        action_id="switch-one",
        actor_id="self",
        form_id="form",
        side="self",
        trigger="opponent_exit",
        opponent_id="enemy",
        confirmed=True,
        slots=(),
    )
    result, record = record_preview(program, event)
    assert [(d.target, d.change.field, d.change.value) for d in result.proposed] == [
        ("self", "effect_trait_cost" if "能耗" in bonus else "effect_trait_power", layers)
    ]
    assert result.proposed[0].source_slot is None
    applied = frozenset(d.key for d in result.proposed)
    assert plan(program, event, applied).decisions[0].status == "duplicate"
    again = event.model_copy(update={"action_id": "switch-two"})
    assert len(plan(program, again, applied).proposed) == 1
    assert not plan(program, _use()).proposed
    for trigger in ("entry", "exit", "turn_end"):
        assert not plan(program, event.model_copy(update={"trigger": trigger})).proposed
    assert plan(program, event.model_copy(update={"confirmed": False})).decisions[0].status == (
        "unknown"
    )
    assert not plan(program, event.model_copy(update={"form_id": "other"})).proposed
    version_file(tmp_path, "T", "1").write_bytes(encode(program.rules.payload()))
    assert replay_preview(tmp_path, record) == result


@pytest.mark.parametrize("opponent", [None, "self"])
def test_opponent_exit_requires_a_distinct_departing_opponent(opponent):
    with pytest.raises(ValueError, match="敌方离场事件"):
        Use(
            battle_id="battle",
            action_id="switch",
            actor_id="self",
            form_id="form",
            side="self",
            trigger="opponent_exit",
            opponent_id=opponent,
            confirmed=True,
            slots=(),
        )


@pytest.mark.parametrize(
    "description",
    ["敌方精灵离场时，自己获得技能威力+25。", "敌方精灵离场时，自己获得双攻永久+20%。"],
)
def test_opponent_exit_unsupported_bonus_stays_pending(description):
    branches, pending, _ = infer(
        description, "trait", {"增益": ("effect_skill_power_up_layered", "elf")}, None
    )
    assert not branches and pending == [description]


@pytest.mark.parametrize("prefix", ["", "使用「选择」技能后，会额外使用1次另一种「选择」效果。"])
def test_used_skill_cooldown_targets_actual_slot_and_preserves_unmodeled_choice(prefix):
    description = prefix + "使用任意技能后，该技能冷却1回合。"
    branches, pending, _ = infer(description, "trait", {}, None)
    assert pending == ([prefix] if prefix else [])
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"].append(
        dict(
            kind="trait",
            id="self_cooldown",
            name="使用后冷却",
            source="test",
            elf_ids=["form"],
            branches=branches,
            pending=pending,
        )
    )
    program = compile_rules(encode(data))
    use = _use().model_copy(
        update={"slots": (*_use().slots, Slot(slot_id="unused", skill_id="other", confirmed=True))}
    )
    result = plan(program, use)
    cooldown = next(d for d in result.proposed if d.definition_id == "self_cooldown")
    assert (cooldown.target, cooldown.change.field, cooldown.change.value) == ("self", "one", 1)
    assert cooldown.source_slot is None
    assert not any(
        d.definition_id == "self_cooldown"
        for d in plan(program, use, frozenset([cooldown.key])).proposed
    )
    for trigger in ("entry", "exit", "turn_end"):
        event = use.model_copy(update={"trigger": trigger, "used_slot": None})
        assert not any(d.definition_id == "self_cooldown" for d in plan(program, event).proposed)
    unknown = use.model_copy(update={"confirmed": False})
    assert all(d.status == "unknown" for d in plan(program, unknown).decisions)
    hidden = use.model_copy(
        update={"slots": (use.slots[0].model_copy(update={"confirmed": False}), *use.slots[1:])}
    )
    assert all(d.status == "unknown" for d in plan(program, hidden).decisions)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (dict(turn=1), 0),
        (dict(turn=2, ready_skill_id="attack", started_turn=1, outcome="success"), 1),
        (dict(turn=1, bypass=True, outcome="success"), 1),
        (dict(turn=2, ready_skill_id="attack", started_turn=1), 0),
        (dict(turn=2, ready_skill_id="attack", started_turn=1, outcome="interrupted"), 0),
        (dict(turn=2, ready_skill_id="attack", started_turn=1, outcome="defeated"), 0),
    ],
)
def test_used_skill_cooldown_waits_for_successful_charge_release(state, expected):
    data = _attack("蓄力，造成物伤。").rules.payload()
    branches, _, _ = infer("使用任意技能后，该技能冷却1回合。", "trait", {}, None)
    data["definitions"].append(
        dict(
            kind="trait",
            id="cooldown",
            name="冷却",
            source="test",
            elf_ids=["form"],
            branches=branches,
        )
    )
    program = compile_rules(encode(data))
    use = _use().model_copy(update={"charge": ChargeContext(**state)})
    assert len([d for d in plan(program, use).proposed if d.definition_id == "cooldown"]) == (
        expected
    )


def test_used_skill_cooldown_is_once_per_use_and_replayable(tmp_path):
    data = _base("每次连击自己回复1能量。").rules.payload()
    branches, _, _ = infer("使用任意技能后，该技能冷却1回合。", "trait", {}, None)
    data["definitions"].append(
        dict(
            kind="trait",
            id="cooldown",
            name="冷却",
            source="test",
            elf_ids=["form"],
            branches=branches,
        )
    )
    program = compile_rules(encode(data))
    use = _use()
    result, record = record_preview(program, use)
    assert [d.change.field for d in result.proposed] == ["one"]
    sequence = plan_hits(program, use, 3)
    assert len(sequence.hits) == 3
    assert all(
        not any(d.definition_id == "cooldown" for d in hit.decisions) for hit in sequence.hits
    )
    version_file(tmp_path, "T", "1").write_bytes(encode(program.rules.payload()))
    assert replay_preview(tmp_path, record) == result


@pytest.mark.parametrize("invalid", ["skill", "element", "response"])
def test_opponent_exit_rejects_skill_and_response_conditions(invalid):
    branches, _, _ = infer(
        "敌方精灵离场时，自己获得全技能能耗-3。",
        "trait",
        {"减费": ("effect_energy_cost_down_layered", "elf")},
        None,
    )
    definition = dict(
        kind="trait",
        id="bonus",
        name="离场收益",
        source="test",
        elf_ids=["form"],
        branches=branches,
    )
    if invalid == "skill":
        definition.update(kind="skill", elf_ids=[])
        branches[0]["listen"] = "used_slot"
    elif invalid == "element":
        branches[0]["element"] = "fire"
    else:
        branches[0]["params"]["response"] = "attack"
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"] = [definition]
    with pytest.raises(ValueError, match="非技能阶段"):
        compile_rules(encode(data))


def test_effect_and_mark_counts_use_distinct_snapshots(tmp_path):
    use = _facts(
        opponent_marks=[
            dict(effect_id="effect_starfall_mark", layers=2),
            dict(effect_id="effect_thorn_mark", layers=3),
        ]
    ).model_copy(
        update={
            "opponent_id": "other",
            "opponent_effects": (
                ActiveEffect(effect_id="effect_freeze", layers=4),
                ActiveEffect(effect_id="effect_poison", layers=7),
            ),
        }
    )
    ice = _base("敌方每有1层冻结，本次技能威力+20。")
    assert preview_attack(ice, use, _context()).explanation["display_power"] == "110"
    assert preview_attack(ice, use, _context(display_power=45)).explanation["display_power"] == "45"
    mark = _base("1连击，敌方每有1层星陨印记，本次技能连击数+1。")
    assert preview_attack(mark, use, _context()).explanation["hit_count"] == 3
    all_marks = _base("敌方每有1层印记，本次攻击威力+20。")
    assert preview_attack(all_marks, use, _context()).explanation["display_power"] == "130"
    assert plan(all_marks, _facts(opponent_marks=[])).decisions[0].status == "skipped"
    assert plan(all_marks, _facts()).decisions[0].status == "unknown"
    version_file(tmp_path, "T", "1").write_bytes(encode(mark.rules.payload()))
    expected, record = record_preview(mark, use)
    assert (
        replay_preview(tmp_path, PreviewRecord.model_validate_json(record.model_dump_json()))
        == expected
    )
    legacy_before = record.before.model_dump(mode="json")
    for field in (
        "hit_index",
        "hit_count",
        "hit_result",
        "opponent_action",
        "choices",
    ):
        del legacy_before[field]
    legacy = record.model_copy(update={"before": Use.model_validate(legacy_before)})
    assert replay_preview(tmp_path, legacy) == expected
    altered = record.model_copy(update={"before": _facts(opponent_marks=[])})
    with pytest.raises(ValueError, match="不一致"):
        replay_preview(tmp_path, altered)


@pytest.mark.parametrize(
    ("sentence", "facts", "expected"),
    [
        ("天气为雨天时，本技能能耗-2。", dict(weather=["weather_rain"]), 3),
        ("天气为雨天时，本技能能耗-2。", dict(weather=[]), 5),
        ("天气为雨天时，本技能能耗-2。", dict(weather=["weather_rain", "weather_blizzard"]), None),
        ("自己每有1层减益，本技能能耗-1。", dict(debuff_layers=7), 0),
        ("若敌方生命低于50%，本次技能能耗-3。", dict(opponent_hp_percent=49), 2),
        ("敌方每有1只力竭精灵，本次技能能耗-1。", dict(defeated_opponents=2), 3),
        (
            "敌方每有1层印记，本技能能耗-1。",
            dict(opponent_marks=[dict(effect_id="mark", layers=2)]),
            3,
        ),
    ],
)
def test_current_cost_is_not_permanent(sentence, facts, expected):
    program = _base(sentence)
    use = _facts(**facts)
    assert preview_cost(program, use).cost == expected
    assert preview_cost(program, _use()).cost is None
    assert all(not d.growth for d in plan(program, use).proposed)


@pytest.mark.parametrize(
    ("sentence", "facts", "expected"),
    [
        ("自己每失去5%生命，本次技能威力+10。", dict(actor_hp_percent=89), 50),
        ("敌方每失去10%生命，本次技能威力+20。", dict(opponent_hp_percent=79), 70),
        ("自己每有2能量，本次技能威力+15。", dict(actor_energy=5), 60),
        ("自己每失去5%生命，本次技能威力+10。", dict(actor_hp_percent=100), 30),
    ],
)
def test_action_fact_step_conditions_scale_current_power(sentence, facts, expected):
    program = _base(sentence)

    assert preview_attack(program, _facts(**facts), _context()).explanation["display_power"] == str(
        expected
    )
    assert preview_attack(program, _use(), _context()).unknown_factors


def _growth(program, use):
    result = plan(program, use)
    return accepted_growth(result, frozenset(d.key for d in result.proposed))


def test_permanent_reduction_floors_each_change_and_follows_skill():
    program = _base("应对状态：本技能能耗永久-6。", energy=7)
    assert not _growth(program, _use(response="failed"))
    assert not _growth(program, _use())
    use = _use(response="status")
    assert preview_cost(program, use).cost == 7
    first = _growth(program, use)
    assert preview_cost(program, use, first + first).cost == 1
    second = _growth(program, use.model_copy(update={"action_id": "b"}))
    assert preview_cost(program, _use(slot="another"), first + second).cost == 0
    assert preview_cost(program, _facts(external_cost_delta=1), first + second).adjusted_cost == 1
    assert preview_cost(program, _use(), first + second).adjusted_cost is None
    assert preview_cost(program, _use(actor="other"), first + second).cost == 7
    increase = first[0].model_copy(update=dict(key="third", mode="add", value=1))
    assert preview_cost(program, use, (*first, *second, increase)).cost == 1
    assert preview_cost(program, use, (increase, *first, *second)).cost == 0


def test_runtime_slot_energy_overrides_versioned_basis_and_zero_is_valid():
    """技能槽当前能耗是行动前事实，0 也必须覆盖赛季基础能耗。"""
    program = _base("天气为雨天时，本技能能耗-2。", energy=7)
    use = _facts(weather=["weather_rain"]).model_copy(update={
        "slots": (
            Slot(
                slot_id="one",
                skill_id="attack",
                energy=0,
                energy_is_runtime=True,
                confirmed=True,
            ),
        )
    })
    result = preview_cost(program, use)
    assert result.base == 7
    assert result.after_growth == 0
    assert result.cost == 0


def test_runtime_slot_energy_does_not_repeat_permanent_reduction():
    """已写入技能槽的当前能耗不能再次应用同一条永久减费记录。"""
    program = _base("每次使用后，本技能能耗永久-3。", energy=7)
    use = _use().model_copy(update={
        "slots": (
            Slot(
                slot_id="one",
                skill_id="attack",
                energy=4,
                energy_is_runtime=True,
                confirmed=True,
            ),
        )
    })
    first = plan(program, use)
    records = accepted_growth(first, frozenset(d.key for d in first.proposed))
    assert len(records) == 1
    assert preview_cost(program, use, records).cost == 4


def test_turn_end_has_no_fake_used_slot_and_no_duplicate_growth():
    program = _base("回合结束时，本技能能耗永久-5。", energy=30)
    assert not _growth(program, _use())
    end = Use.model_validate({**_use().model_dump(), "trigger": "turn_end", "used_slot": None})
    records = _growth(program, end)
    assert len(records) == 1
    assert preview_cost(program, _use(), records).cost == 25
    assert not plan(program, end, frozenset([records[0].key])).proposed
    empty = end.model_copy(update={"slots": ()})
    assert not _growth(program, empty)


def test_discount_tracks_other_moves_only():
    program = _base("每使用1次其他普通系技能，本技能能耗永久-2。")
    use = _use().model_copy(update={"element": "normal"})
    assert not _growth(program, use)
    other = use.model_copy(
        update={
            "used_slot": "other",
            "slots": (*use.slots, Slot(slot_id="other", skill_id="borrowed", confirmed=True)),
        }
    )
    assert preview_cost(program, use, _growth(program, other)).cost == 3
    assert not _growth(program, other.model_copy(update={"element": "fire"}))


def _charge_rules():
    data = _base("每次使用后，本技能能耗永久-1。").rules.payload()
    data["charge_selection"] = "locked/1"
    for name, text, kind in (
        ("ready", "蓄力，造成物伤，自己回复3能量。", "skill"),
        ("new", "蓄力，造成物伤，自己回复1能量。", "skill"),
        ("guard", "减伤70%，本技能可以在蓄力状态下使用，应对攻击：下次技能无需蓄力。", "skill"),
        ("jealous", "蓄力状态下，可以使用任一携带技能。", "trait"),
        ("swim", "蓄力时可以使用任一携带技能，且获得双防+100%。", "trait"),
    ):
        actions, pending, _ = infer(text, kind, {}, "physical" if kind == "skill" else None)
        assert not pending
        data["definitions"].append(
            dict(
                id=name,
                name=name,
                source="test",
                kind=kind,
                elf_ids=["swimmer" if name == "swim" else "special"] if kind == "trait" else [],
                branches=actions,
            )
        )
    return compile_rules(encode(data))


def _during(skill="attack", form="form", **state):
    return _use(skill, response="attack").model_copy(
        update={
            "form_id": form,
            "charge": ChargeContext(
                **{"turn": 2, "started_turn": 1, "ready_skill_id": "ready", **state}
            ),
        }
    )


def test_charge_selection_cancels_original_and_only_resolves_new_move():
    program = _charge_rules()
    locked = _during()
    assert plan(program, locked).selection_blocked
    assert not plan(program, locked).proposed
    assert preview_attack(program, locked, _context()).damage_value is None
    assert preview_cost(program, locked).cost is None
    guard = plan(program, _during("guard"))
    assert [d.change.unit for d in guard.proposed] == ["charge_cancelled", "requested_layers"]
    assert guard.proposed[1].change.field == "effect_next_charge_free"
    assert not plan(program, _during("guard", turn=3)).proposed
    use = _during(form="special")
    assert [d.change.unit for d in plan(program, use).proposed] == [
        "charge_cancelled",
        "permanent_reduce",
    ]
    assert preview_attack(program, use, _context()).damage_value is not None
    assert len(plan(program, _during("guard", "special")).proposed) == 2
    release = plan(program, _during("ready", "special", outcome="success"))
    assert [d.change.unit for d in release.proposed] == ["charge_released", "requested_gain"]
    assert release.proposed[1].change.value == 3


def test_charge_allows_focus_energy_but_blocks_other_moves_without_explicit_permission():
    program = _charge_rules()
    raw = program.rules.payload()
    raw["definitions"] = [
        definition
        for definition in raw["definitions"]
        if not any(branch["phase"] == "selection" for branch in definition["branches"])
    ]
    restricted = compile_rules(encode(raw))

    focus = plan(restricted, _during(DEFAULT_COMMON_SKILL_ID))
    assert not focus.selection_blocked
    assert [(item.change.unit, item.change.field) for item in focus.proposed] == [
        ("charge_cancelled", "effect_charge_ready")
    ]

    for skill_id in ("guard", "new", "unknown_skill"):
        result = plan(restricted, _during(skill_id))
        assert result.selection_blocked
        assert not result.proposed


def test_charge_replacement_can_itself_require_charge_or_be_interrupted():
    program = _charge_rules()
    prepared = plan(program, _during("new", "special"))
    assert [d.change.unit for d in prepared.proposed] == ["charge_cancelled", "charge_started"]
    direct = plan(program, _during("new", "special", bypass=True, outcome="success"))
    assert [d.change.unit for d in direct.proposed] == [
        "charge_cancelled",
        "charge_bypassed",
        "requested_gain",
    ]
    assert direct.proposed[-1].change.value == 1
    for outcome in ("interrupted", "defeated"):
        use = _during(form="special", outcome=outcome)
        assert [d.change.unit for d in plan(program, use).proposed] == ["charge_cancelled"]
        assert preview_attack(program, use, _context()).damage_value is None
    assert not plan(
        program, _during(form="special").model_copy(update={"confirmed": False})
    ).proposed


def test_charge_release_reads_negative_status_at_release_for_power_conditions():
    program = _attack("蓄力，造成物伤，自己有减益时，本次技能威力+40。")
    use = _use().model_copy(
        update={
            "charge": ChargeContext(
                turn=2,
                started_turn=1,
                ready_skill_id="attack",
                outcome="success",
            ),
            "skill_completion": "completed",
            "conditions": ActionFacts(debuff_layers=1),
        }
    )
    result = preview_attack(program, use, _context())
    assert result.explanation["display_power"] == "70"


def test_charge_damage_power_uses_confirmed_final_power_of_one_received_hit():
    program = _attack("蓄力，造成物伤，若蓄力期间受到攻击，本技能威力变为敌方技能威力的3倍。")
    release = _use().model_copy(
        update={
            "charge": ChargeContext(
                turn=2,
                started_turn=1,
                ready_skill_id="attack",
                outcome="success",
                received_attack=True,
                received_attack_power=120,
            ),
            "skill_completion": "completed",
        }
    )
    result = plan(program, release)
    power_change = next(item for item in result.proposed if item.branch == "charge_damage_power")
    assert power_change.change is not None
    assert power_change.change.value == 360
    assert preview_attack(program, release, _context()).explanation["display_power"] == "360"


@pytest.mark.parametrize(
    ("received_attack", "received_attack_power", "expected_status"),
    [
        (False, None, "skipped"),
        (True, None, "unknown"),
        (None, None, "unknown"),
    ],
)
def test_charge_damage_power_requires_manual_received_hit_fact(
    received_attack, received_attack_power, expected_status
):
    program = _attack("蓄力，造成物伤，若蓄力期间受到攻击，本技能威力变为敌方技能威力的3倍。")
    use = _use().model_copy(
        update={
            "charge": ChargeContext(
                turn=2,
                started_turn=1,
                ready_skill_id="attack",
                outcome="success",
                received_attack=received_attack,
                received_attack_power=received_attack_power,
            ),
            "skill_completion": "completed",
        }
    )
    decision = next(
        item for item in plan(program, use).decisions if item.branch == "charge_damage_power"
    )
    assert decision.status == expected_status
    assert preview_attack(program, use, _context()).explanation["display_power"] in {"30", None}


def test_charge_damage_power_is_skipped_when_charge_was_interrupted_or_defeated():
    program = _attack("蓄力，造成物伤，若蓄力期间受到攻击，本技能威力变为敌方技能威力的3倍。")
    for outcome in ("interrupted", "defeated"):
        use = _use().model_copy(
            update={
                "charge": ChargeContext(
                    turn=2,
                    started_turn=1,
                    ready_skill_id="attack",
                    outcome=outcome,
                    received_attack=True,
                    received_attack_power=120,
                ),
                "skill_completion": "interrupted",
            }
        )
        assert not any(item.branch == "charge_damage_power" for item in plan(program, use).proposed)


def test_switch_action_cancels_ready_charge_without_executing_original_skill():
    program = _charge_rules()
    use = _during("ready").model_copy(update={"trigger": "exit", "used_slot": None})
    result = plan(program, use)
    assert [(item.branch, item.change.unit) for item in result.proposed] == [
        ("switch_charge_cancel", "charge_cancelled")
    ]


@pytest.mark.parametrize(
    ("state", "phase", "cost"),
    [
        (dict(turn=1), "charge_started", 1),
        (
            dict(turn=2, ready_skill_id="attack", started_turn=1, outcome="success"),
            "charge_released",
            0,
        ),
        (dict(turn=1, bypass=True, outcome="success"), "charge_bypassed", 1),
        (dict(turn=1, bypass=True), "unknown", None),
    ],
)
def test_charge_cost_only_once(state, phase, cost):
    program = _attack("蓄力，造成物伤。")
    use = _facts(external_cost_delta=2).model_copy(update={"charge": ChargeContext(**state)})
    result = preview_cost(program, use)
    assert result.charge_phase == phase and result.cost == cost
    assert result.adjusted_cost == (3 if cost else cost)


def test_charge_defense_is_derived_from_defender_snapshot_and_not_stacked_twice():
    program = _charge_rules()
    use = _facts(opponent_form_id="swimmer").model_copy(
        update={
            "opponent_id": "other",
            "opponent_effects": (ActiveEffect(effect_id="effect_charge_ready", layers=1),),
        }
    )

    def power(**overrides):
        result = preview_attack(program, use, _context(**overrides))
        return Decimal(result.explanation["display_power"])

    assert power() == 15
    assert power(display_power=77) == 77
    row = dict(
        battle_id="battle",
        effect_id="effect_charge_ready",
        owner_scope="elf",
        owner_side="enemy",
        owner_elf_id="same",
        is_active=True,
    )
    frozen = dict(snapshot_id="then", defender_side="enemy", defender_elf_id="same")
    assert power(**frozen, snapshot_payload=[]) == 30
    assert power(**frozen, snapshot_payload=[row]) == 15
    assert power(**frozen, snapshot_payload=[{**row, "owner_side": "self"}]) == 30
    assert power(**frozen, snapshot_payload=[{**row, "is_active": False}]) == 30
    assert preview_attack(program, use, _context(**frozen)).unknown_factors
    with pytest.raises(ValueError, match="所属战斗"):
        power(**frozen, snapshot_payload=[{**row, "battle_id": "other"}])
    stage = dict(
        source="snapshot_stat_modifiers", attack_up=0, attack_down=0, defense_up=1, defense_down=0
    )
    assert (
        power(stat_stage_multiplier="0.5", rule_resolution_details={"stat_stage_multiplier": stage})
        == Decimal(1) / 3 * 30
    )
    assert (
        power(
            stat_stage_multiplier="0.5",
            rule_resolution_details={"stat_stage_multiplier": dict(source="manual_payload")},
        )
        == 15
    )
    cleared = use.model_copy(update={"opponent_effects": ()})
    assert Decimal(preview_attack(program, cleared, _context()).explanation["display_power"]) == 30
    assert not plan(program, _during(form="swimmer")).selection_blocked


@pytest.mark.parametrize(
    ("text", "normal", "success"),
    [
        ("敌方失去3能量，应对防御：改为敌方失去6能量。", 3, 5),
        ("自己回复25%生命，应对防御：改为回复50%生命。", 25, 50),
    ],
)
def test_response_replaces_resource_value(text, normal, success):
    program = _base(text)
    use = _use().model_copy(update={"opponent_id": "other", "opponent_energy": 5})
    assert not plan(program, use).proposed
    for response, value in (("failed", normal), ("defense", success)):
        changes = plan(program, use.model_copy(update={"response": response})).proposed
        assert len(changes) == 1 and changes[0].change.value == value


def test_conditional_layers_and_cost_increase_are_not_guessed():
    effects = {
        "速度增加": ("effect_speed_up_layered", "elf"),
        "魔攻增加": ("effect_magic_attack_up_layered", "elf"),
        "能耗增加": ("effect_energy_cost_up_layered", "elf"),
    }
    for text, values in (
        ("自己获得速度+80，应对防御：改为速度+160。", (8, 16)),
        ("敌方获得全技能能耗+1，应对防御：改为能耗+3。", (1, 3)),
    ):
        actions, pending, _ = infer(text, "skill", effects, "status")
        assert not pending
        params = actions[0]["params"]
        assert (params["layers"], params["response_layers"]) == values
    actions, pending, _ = infer(
        "自己获得魔攻+90%，若敌方本回合更换精灵，自己获得速度+70。", "skill", effects, "status"
    )
    assert not pending
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"][0]["branches"] = actions
    program = compile_rules(encode(data))
    assert [d.change.value for d in plan(program, _facts()).proposed] == [9]
    assert [d.change.value for d in plan(program, _facts(opponent_switched=True)).proposed] == [
        9,
        7,
    ]
    actions, pending, _ = infer(
        "敌方每有1层中毒效果，自己获得魔攻+30%。", "skill", effects, "status"
    )
    data["definitions"][0]["branches"] = actions
    program = compile_rules(encode(data))
    use = _use().model_copy(
        update={
            "opponent_id": "other",
            "opponent_effects": (ActiveEffect(effect_id="effect_poison", layers=4),),
        }
    )
    assert plan(program, use).proposed[0].change.value == 12
    assert not plan(program, _use()).proposed


def test_invalid_conditions_and_unknown_compound_clauses_fail_closed():
    program = _base("若敌方本回合更换精灵，本次技能威力+90且无视敌方系别抵抗。")
    assert program.rules.definitions[0].pending and not program.branches
    data = _base("天气为雨天时，本技能能耗-2。").rules.payload()
    params = data["definitions"][0]["branches"][0]["params"]
    params["condition"] = {"kind": "weather"}
    with pytest.raises(ValueError, match="对应的定义"):
        compile_rules(encode(data))
    params["condition"] = {"kind": "first", "per_unit": True}
    with pytest.raises(ValueError, match="按数量"):
        compile_rules(encode(data))


@pytest.mark.parametrize(
    ("description", "hits", "target", "effect_id", "layers"),
    [
        ("2连击，每次连击使敌方获得2层灼烧。", 2, "opponent", "effect_burn", 2),
        ("3连击，每次连击敌方获得1层冻结。", 3, "opponent", "effect_freeze", 1),
        ("2连击，每次连击使敌方获得1层中毒。", 2, "opponent", "effect_poison", 1),
        ("2连击，每次连击使敌方获得1层星陨印记。", 2, "side:enemy", "effect_starfall_mark", 1),
        (
            "2连击，每次连击敌方获得全技能能耗+1。",
            2,
            "side:enemy",
            "effect_all_skill_energy_cost_up_3_turns",
            1,
        ),
    ],
)
def test_each_combo_hit_gets_an_independent_effect_proposal(
    description, hits, target, effect_id, layers
):
    branches, pending, base_hits = infer(
        description,
        "skill",
        {
            "灼烧": ("effect_burn", "elf"),
            "冻结": ("effect_freeze", "elf"),
            "中毒": ("effect_poison", "elf"),
            "星陨印记": ("effect_starfall_mark", "side"),
            "全技能能耗增加": ("effect_all_skill_energy_cost_up_3_turns", "side"),
        },
        "physical",
    )
    assert not pending and base_hits == hits
    data = _attack("造成物伤，" + description).rules.payload()
    row = data["definitions"][0]
    row["branches"] = branches
    row["pending"] = []
    row["provenance"]["basis"]["hits"] = base_hits
    program = compile_rules(encode(data))
    use = _use().model_copy(update={"opponent_id": "other"})
    sequence = plan_hits(program, use, hits)
    assert not sequence.blocked and len(sequence.hits) == hits
    decisions = [p.proposed[0] for p in sequence.hits]
    assert len({d.key for d in decisions}) == hits
    assert [d.before.hit_index for d in sequence.hits] == list(range(1, hits + 1))
    expected_target = "side:enemy" if target == "side:enemy" else "other"
    assert all(d.phase == "after_hit" and d.target == expected_target for d in decisions)
    assert all((d.change.field, d.change.value) == (effect_id, layers) for d in decisions)
    first = decisions[0]
    retry = plan(program, sequence.hits[0].before, frozenset({first.key}))
    assert retry.decisions[0].status == "duplicate"
    assert plan(program, use).proposed == ()


def test_each_hit_gets_healing_and_use_growth_is_not_repeated():
    branches, pending, hits = infer(
        "2连击，每次连击自己回复8%生命，使用后本技能连击数永久+1。",
        "skill",
        {},
        "magic",
    )
    assert not pending and hits == 2
    data = _attack(
        "造成魔伤，2连击，每次连击自己回复8%生命，使用后本技能连击数永久+1。"
    ).rules.payload()
    data["definitions"][0]["branches"] = branches
    data["definitions"][0]["pending"] = []
    data["definitions"][0]["provenance"]["basis"]["hits"] = 2
    program = compile_rules(encode(data))
    use = _use().model_copy(
        update={"slots": (Slot(slot_id="one", skill_id="attack", power=30, confirmed=True),)}
    )
    per_hit = plan_hits(program, use, 2)
    assert [p.proposed[0].change.value for p in per_hit.hits] == [8, 8]
    assert all(p.proposed[0].change.field == "hp" for p in per_hit.hits)
    normal = plan(program, use)
    assert len(normal.proposed) == 1
    assert normal.proposed[0].growth == ("hits", "add", 1)


def test_each_hit_outcome_is_independent_and_only_connected_hits_trigger_effects():
    program = _base("2连击，每次连击使敌方获得1层中毒。")
    program = compile_rules(
        encode(
            {
                **program.rules.payload(),
                "definitions": [
                    {
                        **program.rules.payload()["definitions"][0],
                        "branches": [
                            {
                                "key": "per_hit_effect",
                                "phase": "after_hit",
                                "target": "opponent",
                                "operation": "per_hit_effect",
                                "revision": 1,
                                "params": {"effect_id": "effect_poison", "layers": 1},
                            }
                        ],
                    }
                ],
            }
        )
    )
    use = _use().model_copy(update={"opponent_id": "other"})
    sequence = plan_hits(program, use, 3, hit_results=("connected", "blocked", "missed"))
    assert [len(hit.proposed) for hit in sequence.hits] == [1, 0, 0]
    assert [hit.decisions[0].status for hit in sequence.hits] == [
        "proposed",
        "skipped",
        "skipped",
    ]
    uncertain = plan_hits(program, use, 1, hit_results=("unknown",))
    assert uncertain.hits[0].decisions[0].status == "unknown"
    assert not uncertain.hits[0].proposed
    with pytest.raises(ValueError, match="数量必须"):
        plan_hits(program, use, 2, hit_results=("connected",))


def test_response_interrupt_targets_confirmed_non_charge_action_and_refunds_paid_status_cost():
    description = "造成物伤，应对状态：造成打断，回复被打断技能能耗的能量。"
    branches, pending, _ = infer(description, "skill", {}, "physical")
    assert not pending and [item["operation"] for item in branches] == [
        "interrupt_action",
        "refund_interrupted_energy",
    ]
    data = _attack(description).rules.payload()
    data["definitions"][0]["branches"] = branches
    data["definitions"][0]["pending"] = []
    program = compile_rules(encode(data))
    base = _use(response="status").model_copy(
        update={
            "opponent_id": "enemy",
            "opponent_action": OpponentAction(
                action_id="enemy-action",
                skill_id="enemy-status",
                category="status",
                energy_paid=3,
                confirmed=True,
                interrupted=True,
            ),
        }
    )
    decisions = plan(program, base).proposed
    assert [(d.target, d.change.field, d.change.value, d.change.unit) for d in decisions] == [
        ("self", "energy", 3, "requested_gain"),
    ]
    pending_action = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"interrupted": None})}
    )
    pending_decisions = plan(program, pending_action).proposed
    assert [(d.change.field, d.change.unit) for d in pending_decisions] == [
        ("enemy-action", "request_interrupt"),
    ]
    assert any(d.branch == "refund_interrupted_energy" and d.status == "unknown"
               for d in plan(program, pending_action).decisions)
    failed_action = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"interrupted": False})}
    )
    assert not plan(program, failed_action).proposed
    free_status = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"energy_paid": 0})}
    )
    assert not plan(program, free_status).proposed
    charge = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"is_charge": True})}
    )
    assert not plan(program, charge).proposed
    wrong_category = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"category": "physical"})}
    )
    assert not plan(program, wrong_category).proposed
    unknown_target = base.model_copy(update={"opponent_action": None})
    assert all(d.status == "unknown" for d in plan(program, unknown_target).decisions)


def test_high_power_wording_preserves_stun_and_uses_versioned_basis():
    actions, pending, hits = infer(
        "造成高额物理伤害，自己下回合获得眩晕。",
        "skill",
        {"眩晕": ("effect_stun", "elf")},
        "physical",
    )
    assert hits == 1
    assert actions[0]["params"] == {"effect_id": "effect_stun", "layers": 1}
    assert not pending


def test_dragon_watch_choice_applies_only_selected_cost_or_interrupt_branch():
    description = (
        "下次技能无需蓄力，本技能可在蓄力状态下使用。选择："
        "本次能耗-1或应对防御时打断，敌方下回合获得眩晕。"
    )
    branches, pending, _ = infer(description, "skill", {"眩晕": ("effect_stun", "elf")}, "status")
    assert not pending
    data = _attack("造成物伤。").rules.payload()
    data["charge_selection"] = "locked/1"
    data["definitions"][0]["provenance"]["description"] = description
    data["definitions"][0]["branches"] = branches
    data["definitions"][0]["pending"] = []
    program = compile_rules(encode(data))
    base = _use().model_copy(
        update={
            "choices": (ChoiceSelection(choice_id="dragon_watch", option_id="energy_discount"),)
        }
    )
    discount = plan(program, base)
    assert [d.change.unit for d in discount.proposed] == ["current_reduce", "requested_layers"]
    assert preview_cost(program, base).cost == 0
    interrupt_use = base.model_copy(
        update={
            "choices": (ChoiceSelection(choice_id="dragon_watch", option_id="interrupt"),),
            "response": "defense",
            "opponent_id": "enemy",
            "opponent_action": OpponentAction(
                action_id="enemy-action",
                skill_id="enemy-skill",
                category="physical",
                energy_paid=2,
                confirmed=True,
            ),
        }
    )
    interrupted = plan(program, interrupt_use)
    assert [d.change.unit for d in interrupted.proposed] == [
        "requested_layers",
        "request_interrupt",
        "requested_layers",
    ]
    unknown = plan(program, base.model_copy(update={"choices": None}))
    assert [
        d.status
        for d in unknown.decisions
        if d.branch in ("conditional_modifier", "interrupt_action", "choice_stun")
    ] == [
        "unknown",
        "unknown",
        "unknown",
    ]


def test_intimidation_requires_confirmed_interrupt_before_buff_and_cooldown():
    branches, pending, _ = infer(
        "打断敌方时，自己获得双攻+30%，被打断的技能进入2回合冷却。",
        "trait",
        {"双攻增加": ("effect_dual_attack_up_layered", "elf")},
        None,
    )
    assert not pending and [branch["operation"] for branch in branches] == [
        "add_layers",
        "skill_cooldown",
    ]
    data = _base("自己回复1能量。").rules.payload()
    data["definitions"] = [
        dict(
            kind="trait",
            id="intimidation",
            name="威慑",
            source="test",
            elf_ids=["form"],
            branches=branches,
            pending=[],
        )
    ]
    program = compile_rules(encode(data))
    action = OpponentAction(
        action_id="enemy-action",
        skill_id="enemy-skill",
        slot_id="enemy-slot",
        category="physical",
        energy_paid=2,
        confirmed=True,
    )
    base = _use().model_copy(update={"opponent_id": "enemy", "opponent_action": action})
    assert all(d.status == "unknown" for d in plan(program, base).decisions)
    failed = base.model_copy(
        update={"opponent_action": action.model_copy(update={"interrupted": False})}
    )
    assert not plan(program, failed).proposed
    succeeded = base.model_copy(
        update={"opponent_action": action.model_copy(update={"interrupted": True})}
    )
    rewards = plan(program, succeeded).proposed
    assert [(d.target, d.change.field, d.change.value, d.change.unit) for d in rewards] == [
        ("self", "effect_dual_attack_up_layered", 3, "requested_layers"),
        ("enemy", "enemy-slot", 2, "set_cooldown"),
    ]
    no_slot = succeeded.model_copy(
        update={"opponent_action": action.model_copy(update={"slot_id": None, "interrupted": True})}
    )
    assert [d.status for d in plan(program, no_slot).decisions] == ["proposed", "unknown"]


def test_skill_cooldown_requires_confirmed_successful_non_charge_interrupt():
    cooldown = SkillCooldown(
        when={"kind": "opponent_action_interrupted"},
        turns=2,
    )
    base = _use().model_copy(
        update={
            "opponent_id": "enemy",
            "opponent_action": OpponentAction(
                action_id="enemy-action",
                skill_id="enemy-skill",
                slot_id="enemy-slot",
                category="physical",
                energy_paid=0,
                confirmed=True,
                interrupted=None,
            ),
        }
    )
    with pytest.raises(MissingFact):
        cooldown.propose(base, None)
    failed = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"interrupted": False})}
    )
    with pytest.raises(NotTriggered, match="目标技能未被打断"):
        cooldown.propose(failed, None)
    succeeded = base.model_copy(
        update={"opponent_action": base.opponent_action.model_copy(update={"interrupted": True})}
    )
    assert cooldown.propose(succeeded, None).field == "enemy-slot"


def test_opponent_action_rejects_contradictory_interrupt_facts():
    with pytest.raises(ValueError, match="未确认的敌方行动不能记录打断结果"):
        OpponentAction(
            action_id="enemy-action",
            skill_id="enemy-skill",
            category="physical",
            energy_paid=0,
            confirmed=False,
            interrupted=True,
        )
    with pytest.raises(ValueError, match="蓄力过程不可被打断"):
        OpponentAction(
            action_id="enemy-action",
            skill_id="enemy-skill",
            category="physical",
            energy_paid=0,
            is_charge=True,
            confirmed=True,
            interrupted=True,
        )


def test_unknown_or_failed_release_does_not_expand_any_hit():
    program = _charge_rules()
    use = _during("ready", outcome="interrupted")
    result = plan_hits(program, use, 3)
    assert result.blocked and result.hits == ()


def test_warmup_and_fearless_match_actual_descriptions():
    from app.battle_engine.completed_skill import FEARLESS, WARMUP

    warmup = _attack(WARMUP)
    for response, value in (("failed", 2), ("defense", 4)):
        use = _use(response=response).model_copy(update={"skill_completion": "completed"})
        assert plan(warmup, use).proposed[0].change.value == value
    guard = _attack(FEARLESS, category="defense")
    use = Use.model_validate(dict(
        _use(response="attack").model_dump(), hit_index=1, hit_count=1, hit_result="blocked",
        damage_reduced=37, skill_completion="completed",
    ))
    assert {d.branch for d in plan(guard, use).proposed} == {
        "heal_from_damage_reduced", "skill_growth",
    }
