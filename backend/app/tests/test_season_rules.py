"""独立小样本验证全量清洗、同名特性、版本保护、条件与持久强化。"""

import json
import sqlite3
from pathlib import Path

import pytest

from app.battle_engine.attack import preview_attack
from app.battle_engine.compiler import compile_rules
from app.battle_engine.cost import preview_cost
from app.battle_engine.growth import GrowthRecord, accepted_growth, effective_basis
from app.battle_engine.mechanisms import Change
from app.battle_engine.planner import apply_slot_swap, plan, plan_hits
from app.battle_engine.schema import ActionFacts, EntryContext, Slot, Use
from app.calculation.formula_context import DamageFormulaContext, PanelStats
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.data_pipeline.rocom.season_rules import generate, infer, summarize

REVIEWED = Path(__file__).parents[2] / "rules/seasons/S5/reviewed.json"


def _attack(description, name="物攻技能", category="physical"):
    branches, pending, hits = infer(description, "skill", {}, category)
    return compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="T",
                version="1",
                definitions=[
                    dict(
                        kind="skill",
                        id="attack",
                        name=name,
                        source="test",
                        branches=branches,
                        pending=pending,
                        provenance=dict(
                            source_key="test",
                            description=description,
                            basis=dict(
                                category="physical",
                                element="fire",
                                power=30,
                                energy=1,
                                hits=hits,
                                reduction=None,
                            ),
                        ),
                    )
                ],
            )
        ).encode()
    )


def _use(skill="attack", slot="one", actor="self", response=None):
    return Use(
        battle_id="battle",
        action_id="a",
        actor_id=actor,
        side="self",
        form_id="form",
        used_slot=slot,
        confirmed=True,
        response=response,
        slots=(Slot(slot_id=slot, skill_id=skill, power=30, confirmed=True),),
    )


@pytest.mark.parametrize("used_index", range(4))
def test_lever_exchange_swaps_the_two_ring_neighbors(used_index):
    branches, pending, _ = infer("自己回复2能量，交换两侧技能位置。", "skill", {}, "status")
    assert not pending
    assert {branch["operation"] for branch in branches} == {"energy_gain", "swap_adjacent_slots"}
    program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="T",
                version="lever.1",
                definitions=[
                    dict(
                        kind="skill",
                        id="attack",
                        name="杠杆置换",
                        source="test",
                        branches=branches,
                    )
                ],
            )
        ).encode()
    )
    skill_ids = [f"skill{i + 1}" for i in range(4)]
    skill_ids[used_index] = "attack"
    slots = tuple(
        Slot(slot_id=f"s{i + 1}", skill_id=skill_ids[i], confirmed=True) for i in range(4)
    )
    use = _use().model_copy(
        update={
            "form_id": "form",
            "used_slot": f"s{used_index + 1}",
            "slots": slots,
            "skill_completion": "completed",
            "conditions": ActionFacts(actor_alive_after_use=True),
        }
    )
    result = plan(program, use)
    swap = next(
        item
        for item in result.proposed
        if item.change and item.change.unit == "swap_adjacent_slots"
    )
    updated = apply_slot_swap(use, swap)
    expected = skill_ids.copy()
    left, right = (used_index - 1) % 4, (used_index + 1) % 4
    expected[left], expected[right] = expected[right], expected[left]
    assert [slot.skill_id for slot in updated.slots] == expected
    assert updated.slots[used_index].skill_id == "attack"
    energy = next(item for item in result.proposed if item.change and item.change.field == "energy")
    assert energy.change.value == 2 and energy.change.unit == "requested_gain"


@pytest.mark.parametrize(
    ("completion", "alive", "status"),
    [
        ("completed", None, "unknown"),
        ("unknown", True, "unknown"),
        ("completed", False, "skipped"),
        ("interrupted", True, "skipped"),
    ],
)
def test_lever_exchange_requires_completed_use_and_survival(completion, alive, status):
    branches, _, _ = infer("自己回复2能量，交换两侧技能位置。", "skill", {}, "status")
    program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="T",
                version="lever.2",
                definitions=[
                    dict(
                        kind="skill",
                        id="attack",
                        name="杠杆置换",
                        source="test",
                        branches=branches,
                    )
                ],
            )
        ).encode()
    )
    skill_ids = ["attack", "skill2", "skill3", "skill4"]
    slots = tuple(
        Slot(slot_id=f"s{i + 1}", skill_id=skill_ids[i], confirmed=True) for i in range(4)
    )
    use = _use().model_copy(
        update={
            "form_id": "form",
            "used_slot": "s1",
            "slots": slots,
            "skill_completion": completion,
            "conditions": ActionFacts(actor_alive_after_use=alive),
        }
    )
    swap = next(
        item
        for item in plan(program, use).decisions
        if item.change is None or item.change.unit == "swap_adjacent_slots"
    )
    assert swap.status == status
    energy = next(
        item
        for item in plan(program, use).decisions
        if item.branch.startswith("energy_gain")
    )
    assert energy.status == {
        "interrupted": "skipped",
        "unknown": "unknown",
        "completed": "proposed",
    }[completion]


@pytest.mark.parametrize(
    "description",
    [
        "每回合随机变成己方队伍中其他精灵的技能。",
        "每回合随机变成自己未携带的技能，且该技能能耗-2。",
        "每回合随机变成敌方任意精灵的技能，且该技能能耗-2。",
    ],
)
def test_random_skill_replacement_waits_for_battle_input(description):
    branches, pending, hits = infer(description, "skill", {}, "status")
    assert not pending and hits is None
    assert len(branches) == 1
    assert branches[0]["operation"] == "random_skill_offer"
    assert branches[0]["phase"] == "turn_start"
    assert branches[0]["listen"] == "carried_slot"
    # 原技能未得到局内随机结果前依旧不能按面板费用出招。
    program = _attack(description, category="status")
    assert preview_cost(program, _use()).cost is None


def test_burst_use_count_is_structured_and_requires_burst():
    branches, pending, hits = infer("造成魔伤，迸发：本技能使用次数+1。", "skill", {}, "magic")
    assert not pending and hits == 1
    assert branches == [
        {
            "key": "burst_use_count",
            "phase": "on_use",
            "target": "source_slot",
            "operation": "burst_modifier",
            "revision": 1,
            "params": {"field": "use_count", "delta": 1},
        }
    ]
    program = compile_rules(
        json.dumps(
            {
                "format_version": "battle-rules/1",
                "season": "T",
                "version": "burst.1",
                "definitions": [
                    {
                        "kind": "skill",
                        "id": "attack",
                        "name": "双联脉冲",
                        "source": "test",
                        "branches": branches,
                    }
                ],
            },
            ensure_ascii=False,
        ).encode()
    )
    burst_use = _use().model_copy(
        update={"conditions": ActionFacts(burst_active=True)}
    )
    regular_use = _use().model_copy(
        update={"conditions": ActionFacts(burst_active=False)}
    )
    assert plan(program, burst_use).proposed[0].change.unit == "current_add"
    assert plan(program, regular_use).decisions[0].status == "skipped"


def test_all_energy_power_keeps_formula_unknown():
    branches, pending, _ = infer(
        "造成魔伤，使用时消耗全部能量，能量越高，伤害越高。", "skill", {}, "magic"
    )
    assert branches == []
    assert pending


def test_trait_burst_modifier_is_modeled_for_attack_skills():
    branches, pending, _ = infer(
        "携带的攻击技能获得迸发：威力+40。", "trait", {}, None
    )
    assert not pending
    assert branches[0]["operation"] == "burst_modifier"
    assert branches[0]["listen"] == "actor"
    assert branches[0]["target"] == "actor"
    data = {
        "format_version": "battle-rules/1",
        "season": "T",
        "version": "trait-burst.1",
        "definitions": [
            {
                "kind": "trait",
                "id": "trait-burst",
                "name": "电流刺激",
                "source": "test",
                "elf_ids": ["form"],
                "branches": branches,
            }
        ],
    }
    program = compile_rules(json.dumps(data, ensure_ascii=False).encode())
    use = _use().model_copy(
        update={"form_id": "form", "conditions": ActionFacts(burst_active=True, attack_skill=True)}
    )
    decision = plan(program, use).proposed[0]
    assert decision.change.field == "power" and decision.change.value == 40
    status = use.model_copy(
        update={"conditions": ActionFacts(burst_active=True, attack_skill=False)}
    )
    assert not plan(program, status).proposed
    actions, pending, _ = infer("攻击技能获得迸发：敌方获得全技能能耗+1。", "trait", {}, None)
    assert not pending and actions[0]["operation"] == "lifecycle_value"
    actions, pending, _ = infer("携带的电系技能获得迸发：能耗-2。", "trait", {}, None)
    assert actions[0]["element"] == "electric" and not pending


@pytest.mark.parametrize(
    ("description", "field", "delta"),
    [
        ("造成物伤，迸发：本次技能威力+30。", "power", 30),
        ("造成物伤，迸发：本次技能威力+40。", "power", 40),
        ("造成魔伤，迸发：本技能能耗-2。", "energy", -2),
        ("造成魔伤，2连击，迸发：本次技能威力+20。", "power", 20),
        ("造成魔伤，迸发：本技能使用次数+1。", "use_count", 1),
    ],
)
def test_known_skill_burst_effects_are_structured(description, field, delta):
    branches, pending, _ = infer(description, "skill", {}, "magic")
    branch = next(item for item in branches if item["operation"] == "burst_modifier")
    assert branch["params"] == {"field": field, "delta": delta}
    assert not any("迸发附加效果" in item for item in pending)


@pytest.mark.parametrize(
    "description",
    ["造成魔伤，并吸血100%。", "造成物伤，2连击，并吸血100%。"],
)
def test_lifesteal_is_parsed_as_an_independent_per_hit_effect(description):
    category = "physical" if "物伤" in description else "magic"
    branches, pending, hits = infer(description, "skill", {}, category)
    assert not pending
    assert hits == (2 if "2连击" in description else 1)
    assert len(branches) == 1
    assert branches[0]["operation"] == "lifesteal_from_damage"
    assert branches[0]["phase"] == "after_hit"


def test_lifesteal_uses_actual_hit_damage_and_keeps_formula_as_prediction():
    program = _attack("造成物伤，并吸血100%。")
    use = _use().model_copy(
        update={
            "hit_index": 1,
            "hit_count": 1,
            "hit_result": "connected",
            "hit_damage": 17,
        }
    )
    result = preview_attack(program, use, _context())
    healing = next(event for event in result.secondary_events if event["type"] == "lifesteal")
    assert healing["status"] == "ready_for_resolution"
    assert healing["actual_damage"] == 17 and healing["actual_healing"] == 17

    prediction = preview_attack(
        program,
        use.model_copy(update={"hit_damage": None}),
        _context(),
    )
    event = next(item for item in prediction.secondary_events if item["type"] == "lifesteal")
    assert event["status"] == "prediction_only"
    assert event["actual_healing"] is None and event["predicted_healing"] is not None

    blocked = preview_attack(
        program,
        use.model_copy(update={"hit_result": "blocked", "hit_damage": None}),
        _context(),
    )
    assert not any(item["type"] == "lifesteal" for item in blocked.secondary_events)


def test_skill_event_hit_damage_requires_confirmed_connected_segment():
    from pydantic import ValidationError

    from app.schemas.event import SkillUseEventCreate

    base = {"skill_id": "skill", "hit_count": 1, "hit_index": 1, "hit_damage": 0}
    with pytest.raises(ValidationError, match="已确认命中"):
        SkillUseEventCreate(**base, hit_result="unknown")
    with pytest.raises(ValidationError):
        SkillUseEventCreate(skill_id="skill", hit_result="connected", hit_damage=1)
    valid = SkillUseEventCreate(**base, hit_result="connected")
    assert valid.hit_damage == 0


def test_lifesteal_supported_percentages_and_unknown_ratio():
    branches, pending, hits = infer("造成物伤，吸血50%。", "skill", {}, "physical")
    assert not pending and hits == 1 and branches[0]["params"]["percent"] == 50
    branches, pending, hits = infer("造成物伤，吸血45%。", "skill", {}, "physical")
    assert not branches and hits == 1 and pending == ["吸血45%。"]


def _context(**kwargs):
    stats = PanelStats(
        hp=100,
        speed=100,
        physical_attack=100,
        physical_defense=100,
        magic_attack=100,
        magic_defense=100,
    )
    return DamageFormulaContext(
        battle_id="battle", attacker_panel_stats=stats, defender_panel_stats=stats, **kwargs
    )


@pytest.mark.parametrize(
    ("description", "field", "value"),
    [
        ("造成物伤，每次使用后，本技能威力永久+20。", "power", 50),
        ("造成物伤，2连击，每次使用后，本技能连击数永久+2。", "hits", 4),
        ("造成物伤，每次使用后，本技能能耗永久+1。", "energy", 2),
    ],
)
def test_growth_follows_skill_instead_of_slot(description, field, value):
    program = _attack(description)
    base = program.rules.definitions[0].provenance.basis
    result = plan(program, _use())
    assert not accepted_growth(result, frozenset())
    records = accepted_growth(result, frozenset(d.key for d in result.proposed))
    assert len(records) == 1
    assert effective_basis(_use("borrowed"), "borrowed", base, records) == base
    assert effective_basis(_use(actor="friend"), "attack", base, records) == base
    returned = effective_basis(_use(slot="two"), "attack", base, records + records)
    assert getattr(returned, field) == value
    if field == "hits":
        assert preview_attack(program, _use(), _context()).explanation["hit_count"] == 2
        assert (
            preview_attack(program, _use(slot="two"), _context(), records).explanation["hit_count"]
            == 4
        )


def test_entry_bonus_expires_even_during_extended_burst():
    data = _attack("造成物伤，迸发：本技能能耗-1。").rules.model_dump(mode="json")
    branches, pending, _ = infer("入场首回合，获得物攻+100%。", "trait", {}, None)
    assert not pending
    data["definitions"].append(dict(
        kind="trait", id="focus", name="专注力", source="test",
        elf_ids=["form"], branches=branches,
    ))
    program = compile_rules(json.dumps(data).encode())
    for elapsed, expected in [(0, 60), (1, 30)]:
        entry = EntryContext(entry_turn=3, elapsed_turns=elapsed, entry_reason="return")
        facts = ActionFacts(entry=entry, burst_active=True, attack_skill=True)
        use = _use().model_copy(update={"conditions": facts})
        assert preview_cost(program, use).cost == 0
        result = preview_attack(program, use, _context())
        assert float(result.explanation["display_power"]) == expected
    assert not plan(program, _use()).proposed


def test_entry_growth_occurs_once_per_entry_and_never_on_cast():
    program = _attack("造成魔伤，每次入场，本技能威力永久+40。")
    moment = _use().model_copy(update={"trigger": "entry", "used_slot": None})
    first = plan(program, moment)
    assert first.proposed[0].change == Change("current_power", 70, "set")
    keys = frozenset(d.key for d in first.proposed)
    assert not plan(program, moment, keys).proposed
    assert not plan(program, _use()).proposed
    returned = plan(program, moment.model_copy(update={"action_id": "returned"}), keys)
    records = accepted_growth(first, keys) + accepted_growth(
        returned, frozenset(d.key for d in returned.proposed)
    )
    result = preview_attack(program, _use(), _context(), records)
    assert result.explanation["display_power"] == "110"


def test_use_response_is_not_assumed_or_counted_twice():
    program = _attack("造成物伤，应对状态：本次技能威力变为3倍。")
    assert preview_attack(program, _use(), _context()).unknown_factors
    use = _use(response="status")
    result = preview_attack(program, use, _context(response_multiplier=3))
    assert result.explanation["display_power"] == "90"
    manual = preview_attack(program, use, _context(display_power=82))
    assert manual.explanation["display_power"] == "82"
    assert (
        preview_attack(program, _use(response="failed"), _context()).explanation["display_power"]
        == "30"
    )
    assert not plan(program, use).proposed[0].growth


@pytest.mark.parametrize(
    ("description", "positions", "field", "mode", "value"),
    [
        ("造成物伤，本技能位于1号位时威力+60，传动1。", [1], "power", "add", 60),
        ("造成物伤，2连击，本技能位于1号或3号位时连击+1，传动1。", [1, 3], "hits", "add", 1),
        ("造成魔伤，本技能位于3号位时威力+40，传动1。", [3], "power", "add", 40),
        ("本技能位于1号位、2号位时能耗-2。", [1, 2], "energy", "reduce", 2),
    ],
)
def test_explicit_skill_slot_position_text_is_compiled(
    description, positions, field, mode, value
):
    category = "magic" if "魔伤" in description else "physical"
    actions, pending, hits = infer(description, "skill", {}, category)
    modifier = next(item for item in actions if item["operation"] == "conditional_modifier")
    assert modifier["slot_positions"] == positions
    assert modifier["params"] == {"field": field, "mode": mode, "value": value}
    assert not pending
    if field != "energy":
        assert hits == (2 if field == "hits" else 1)
    program = _attack(description, category=category)
    base = program.rules.definitions[0].provenance.basis
    for position in range(1, 5):
        slots = tuple(
            Slot(slot_id=f"slot-{index}", skill_id="other", power=10, confirmed=True)
            if index != position
            else Slot(slot_id=f"slot-{index}", skill_id="attack", power=base.power, confirmed=True)
            for index in range(1, 5)
        )
        expected = position in positions
        use = _use(slot=f"slot-{position}").model_copy(update={"slots": slots})
        if field == "power":
            outcome = preview_attack(program, use, _context())
            assert outcome.explanation["display_power"] == str(
                base.power + (value if expected else 0)
            )
        elif field == "hits":
            outcome = preview_attack(program, use, _context())
            assert outcome.explanation["hit_count"] == base.hits + (value if expected else 0)
        else:
            decisions = plan(program, use).decisions
            assert any(
                item.status == ("proposed" if expected else "skipped")
                for item in decisions
                if item.branch == modifier["key"]
            )


def test_ambiguous_slot_position_effect_remains_pending():
    actions, pending, _ = infer(
        "减伤50%，本技能位于1号位或3号位时额外减伤40%，应对攻击，传动1。",
        "skill",
        {},
        "defense",
    )
    assert not actions
    assert pending


def test_explicit_slot_position_stat_bonus_is_bound_to_matching_branch():
    effects = {
        "速度增加": ("effect_speed_up_layered", "elf"),
        "物攻增加": ("effect_physical_attack_up_layered", "elf"),
    }
    actions, pending, _ = infer(
        "自己获得速度+30，本技能位于1号或3号位时额外获得物攻+80%，传动1。",
        "skill",
        effects,
        "status",
    )
    assert [action["params"]["effect_id"] for action in actions] == [
        "effect_speed_up_layered",
        "effect_physical_attack_up_layered",
    ]
    assert "slot_positions" not in actions[0]
    assert actions[1]["slot_positions"] == [1, 3]
    assert not pending


def test_runtime_slot_power_overrides_versioned_basis_without_double_growth():
    """本场技能槽威力是已确认事实时，不能再把同一份永久成长叠加一次。"""
    program = _attack("造成物伤，每次使用后，本技能威力永久+20。")
    use = _use().model_copy(update={
        "slots": (
            Slot(
                slot_id="one",
                skill_id="attack",
                power=88,
                power_is_runtime=True,
                confirmed=True,
            ),
        )
    })
    records = accepted_growth(plan(program, use), frozenset())
    result = preview_attack(program, use, _context(), records)
    assert result.explanation["display_power"] == "88"
    rules = result.explanation["rule_resolution_details"]["season_rules"]
    assert rules["power_source"] == "runtime_slot"
    assert rules["runtime_slot_power"] == 88


def test_missing_runtime_slot_power_keeps_confirmed_growth_path():
    """没有运行时覆盖时，预演仍按版本化基础值叠加已接受成长。"""
    program = _attack("造成物伤，每次使用后，本技能威力永久+20。")
    use = _use().model_copy(update={
        "slots": (Slot(slot_id="one", skill_id="attack", confirmed=True),)
    })
    records = (
        GrowthRecord(
            key="confirmed-power-growth",
            battle_id="battle",
            actor_id="self",
            skill_id="attack",
            field="power",
            mode="add",
            value=20,
        ),
    )
    result = preview_attack(program, use, _context(), records)
    assert result.explanation["display_power"] == "50"
    assert (
        result.explanation["rule_resolution_details"]["season_rules"]["power_source"]
        == "versioned_basis"
    )


def test_stat_and_mark_targets_and_unresolved_text():
    effects = {
        "双攻增加": ("effect_dual_attack_up_layered", "elf"),
        "技能威力增加": ("effect_skill_power_up_layered", "elf"),
        "速度降低": ("effect_speed_down_layered", "elf"),
        "物防增加": ("effect_physical_defense_up_layered", "elf"),
        "星陨印记": ("effect_starfall_mark", "side"),
    }
    stats, _, _ = infer("自己获得物防+140%和速度-30。", "skill", effects, "status")
    assert [b["params"]["layers"] for b in stats] == [14, 3]
    trait, _, _ = infer("使用火系技能后，获得双攻+20%。", "trait", effects, None)
    assert trait[0]["params"] == {"effect_id": "effect_dual_attack_up_layered", "layers": 2}
    mark, _, _ = infer("敌方获得4层星陨印记。", "skill", effects, "status")
    assert mark[0]["target"] == "opponent_side"
    for text in ["自己获得物防+145%。", "自己获得物防+140%和3回合禁足。", "敌方获得4层未定义。"]:
        actions, pending, _ = infer(text, "skill", effects, "status")
        assert not actions and pending == [text]


def test_combined_energy_recovery_and_stat_boosts_are_split():
    effects = {
        "魔攻增加": ("effect_magic_attack_up_layered", "elf"),
        "魔防增加": ("effect_magic_defense_up_layered", "elf"),
        "速度增加": ("effect_speed_up_layered", "elf"),
    }
    actions, pending, _ = infer(
        "自己回复1能量和10%生命，并获得魔攻魔防+10%，速度+10。",
        "skill",
        effects,
        "status",
    )
    assert not pending
    assert [item["operation"] for item in actions] == [
        "energy_gain",
        "heal_percent",
        "add_layers",
        "add_layers",
        "add_layers",
    ]
    assert [item["params"].get("layers") for item in actions[2:]] == [1, 1, 1]


def test_combined_energy_and_explicit_dedication_are_split():
    actions, pending, _ = infer(
        "自己回复2能量，己方队伍获得1次奉献：能耗-2。", "skill", {}, "status"
    )
    assert not pending
    assert actions[0]["operation"] == "energy_gain"
    assert actions[1]["operation"] == "dedication_gain"
    assert actions[1]["params"] == {"kinds": ["energy"], "layers": 1}


def test_combined_healing_and_explicit_dedication_are_split():
    actions, pending, _ = infer(
        "自己回复20%生命，己方队伍获得1次奉献：获得10%吸血。", "skill", {}, "status"
    )
    assert not pending
    assert actions[0]["operation"] == "heal_percent"
    assert actions[0]["params"] == {"percent": 20}
    assert actions[1]["operation"] == "dedication_gain"
    assert actions[1]["params"] == {"kinds": ["lifesteal"], "layers": 1}


def test_switch_extra_full_skill_power_uses_same_layered_effect():
    effects = {"技能威力增加": ("effect_skill_power_up_layered", "elf")}
    actions, pending, _ = infer(
        "自己获得全技能威力+40，若敌方本回合更换精灵，额外获得威力+50。",
        "skill",
        effects,
        "status",
    )
    assert not pending and len(actions) == 2
    assert [item["params"]["layers"] for item in actions] == [4, 5]
    assert actions[1]["params"]["when"] == {"kind": "opponent_switched"}


def test_weather_requires_definition_and_successful_use():
    sentence = "将天气改为雨天，持续8回合。"
    assert infer(sentence, "skill", {}, "status")[1] == [sentence]
    branches, pending, _ = infer(sentence, "skill", {"雨天": ("weather_rain", "field")}, "status")
    assert not pending
    program = compile_rules(json.dumps(dict(
        format_version="battle-rules/1", season="S5", version="test",
        definitions=[dict(kind="skill", id="attack", name="落雨", source="test",
                          branches=branches)],
    )).encode())
    assert not plan(program, _use()).proposed
    assert not plan(program, _use().model_copy(update={"skill_completion": "interrupted"})).proposed
    complete = _use().model_copy(update={"skill_completion": "completed"})
    assert [d.change for d in plan(program, complete).proposed] == [
        Change("weather_rain", 8, "weather_turn_ends")
    ]


def test_super_effective_trait_requires_explicit_fact_and_splits_rewards():
    effects = {
        "物攻增加": ("effect_physical_attack_up_layered", "elf"),
        "魔攻增加": ("effect_magic_attack_up_layered", "elf"),
        "物防增加": ("effect_physical_defense_up_layered", "elf"),
        "魔防增加": ("effect_magic_defense_up_layered", "elf"),
        "速度增加": ("effect_speed_up_layered", "elf"),
    }
    actions, pending, _ = infer(
        "造成克制伤害后，获得攻防速+20%，并回复2能量。", "trait", effects, None
    )
    assert not pending and len(actions) == 6
    for element, key in zip("光草火水", ("light", "grass", "fire", "water"), strict=True):
        branches, missing, _ = infer(
            f"造成克制伤害后，获得攻防速+20%，回复2能量，首个技能替换为{element}系愿力冲击。",
            "trait", effects, None,
        )
        assert not missing and branches[:-1] == actions
        leader = compile_rules(json.dumps(dict(
            format_version="battle-rules/1", season="S5", version="test",
            definitions=[dict(kind="trait", id="trait_leader", name="首领", source="test",
                              elf_ids=["form"], branches=branches)],
        )).encode())
        use = _use().model_copy(update={"trigger": "leader_activation", "used_slot": None})
        assert [d.change for d in plan(leader, use).proposed] == [
            Change("core_wish_slot_" + key, 1, "replace_skill_at_position"),
        ]
        assert not plan(leader, use.model_copy(update={"trigger": "entry"})).proposed
        assert not plan(leader, _use()).proposed
    assert {item["operation"] for item in actions} == {"trait_layers", "energy_gain"}
    assert all(
        item["params"]["when"] == {"kind": "actor_dealt_super_effective"}
        for item in actions
    )

    program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="S5",
                version="test",
                definitions=[
                    dict(
                        kind="trait",
                        id="trait_super",
                        name="克制后奖励",
                        source="test",
                        elf_ids=["form"],
                        branches=actions,
                    )
                ],
            )
        ).encode()
    )
    assert not plan(program, _use()).proposed
    unknown = plan_hits(program, _use(), 1).hits[0]
    assert unknown.decisions[0].status == "unknown"
    missed = _use().model_copy(
        update={"conditions": ActionFacts(actor_dealt_super_effective=False)}
    )
    assert not plan_hits(program, missed, 1).hits[0].proposed
    effective = missed.model_copy(
        update={"conditions": ActionFacts(actor_dealt_super_effective=True)}
    )
    result, blocked, last = plan_hits(
        program, effective, 3, hit_results=("connected", "blocked", "connected")
    ).hits
    assert not blocked.proposed
    assert len(result.proposed) == len(last.proposed) == 6
    assert {d.key for d in result.proposed}.isdisjoint(d.key for d in last.proposed)
    assert {item.change.field for item in result.proposed} == {
        "effect_trait_physical_attack",
        "effect_trait_magic_attack",
        "effect_trait_physical_defense",
        "effect_trait_magic_defense",
        "effect_trait_speed_percent",
        "energy",
    }


@pytest.mark.parametrize(("text", "changes"), [
    ("己方精灵每使用过1个不同系别的技能，自己入场时获得双攻+10%。",
     {"effect_trait_dual_attack": 3}),
    ("己方精灵每使用1次武系或地系技能，自己入场时获得攻防+5%。",
     {"effect_trait_stats_five": 5}),
    ("入场前己方精灵每使用1次火系技能，获得攻防+10%，速度+10。（最多触发10次）",
     {"effect_trait_dual_attack": 10, "effect_trait_dual_defense": 10,
      "effect_trait_entry_speed": 10}),
    ("初始能量为0，入场前己方精灵每放1次地系技能，回复3能量。", {"energy": 6}),
])
def test_team_entry_history(text, changes):
    branches, pending, _ = infer(text, "trait", {}, None)
    assert not pending
    program = compile_rules(json.dumps(dict(
        format_version="battle-rules/1", season="S5", version="test",
        definitions=[dict(kind="trait", id="trait_history", name="入场", source="test",
                          elf_ids=["form"], branches=branches)],
    )).encode())
    use = _use().model_copy(update={"trigger": "entry", "used_slot": None})
    assert not plan(program, use).proposed
    facts = ActionFacts(team_element_uses=(
        dict(element="fire", count=12), dict(element="earth", count=2),
        dict(element="fighting", count=3),
    ))
    proposals = plan(program, use.model_copy(update={"conditions": facts})).proposed
    assert {v.change.field: v.change.value for v in proposals} == changes
    start = plan(program, use.model_copy(update={"trigger": "battle_start"}))
    assert [v.change for v in start.proposed] == (
        [Change("energy", 0, "set")] if "energy" in changes else []
    )


def test_defeat_and_entry_traits_use_permanent_stat_boosts():
    defeated, pending, _ = infer(
        "主动击败敌方精灵时，自己永久获得双攻+50%。", "trait", {}, None
    )
    assert not pending and defeated[0]["operation"] == "permanent_stat_boost"
    assert defeated[0]["params"]["when"] == {"kind": "opponent_defeated"}
    program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="S5",
                version="test",
                definitions=[
                    dict(
                        kind="trait",
                        id="trait_defeat",
                        name="击败增益",
                        source="test",
                        elf_ids=["form"],
                        branches=defeated,
                    )
                ],
            )
        ).encode()
    )
    use = _use().model_copy(update={"conditions": ActionFacts(opponent_defeated=True)})
    assert plan(program, use).proposed[0].change == Change(
        "dual_attack", 50, "permanent_percent_add"
    )

    entry, pending, _ = infer("每入场1次，永久获得双攻+30%。", "trait", {}, None)
    assert not pending and entry[0]["phase"] == "entry"
    entry_program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="S5",
                version="test",
                definitions=[
                    dict(
                        kind="trait",
                        id="trait_entry",
                        name="入场增益",
                        source="test",
                        elf_ids=["form"],
                        branches=entry,
                    )
                ],
            )
        ).encode()
    )
    moment = _use().model_copy(update={"trigger": "entry", "used_slot": None, "slots": ()})
    assert plan(entry_program, moment).proposed[0].change == Change(
        "dual_attack", 30, "permanent_percent_add"
    )


@pytest.mark.parametrize(("text", "field", "stat"), [
    ("入场时，若自己魔力值为1，自己获得双攻+100%。", "actor_entry_mana", "dual_attack"),
    ("入场时，若敌方魔力值为1，自己获得双防+100%。", "opponent_entry_mana", "dual_defense"),
])
def test_entry_mana_trait_requires_frozen_points(text, field, stat):
    branches, pending, _ = infer(text, "trait", {}, None)
    assert not pending
    program = compile_rules(json.dumps(dict(
        format_version="battle-rules/1", season="S5", version="test", definitions=[dict(
            kind="trait", id="trait_mana", name="入场魔力", source="test",
            elf_ids=["form"], branches=branches,
        )],
    )).encode())
    moment = _use().model_copy(update={"trigger": "entry", "used_slot": None, "slots": ()})
    assert plan(program, moment).decisions[0].status == "unknown"
    for mana in (0, 1, 2):
        entry = moment.model_copy(update={"conditions": ActionFacts(**{field: mana})})
        changes = [d.change for d in plan(program, entry).proposed]
        expected = Change("effect_trait_" + stat, 10, "requested_layers")
        assert changes == ([expected] if mana == 1 else [])
    assert not plan(program, _use()).proposed


def test_conditional_attack_traits_use_only_captured_facts():
    from app.battle_engine.schema import ActiveEffect

    def proposals(text, **facts):
        actions, pending, _ = infer(text, "trait", {}, None)
        assert actions and not pending
        program = compile_rules(json.dumps(dict(
            format_version="battle-rules/1", season="S5", version="test", definitions=[dict(
                kind="trait", id="attack_trait", name="攻击特性", source="test",
                elf_ids=["form"], branches=actions,
            )],
        )).encode())
        use = _use().model_copy(update={
            "conditions": ActionFacts(attack_skill=True, **facts), "element": "地",
        })
        return plan(program, use).decisions[0]

    cost = "携带的能耗大于3的技能，威力+40%。"
    assert proposals(cost).status == "unknown"
    assert proposals(cost, unit_energy_cost=3).change is None
    assert proposals(cost, unit_energy_cost=4).change == Change("power", 40, "current_percent_add")
    star = "敌方每有1层星陨印记，自己的地系技能威力+20%。"
    marks = (ActiveEffect(effect_id="effect_starfall_mark", layers=4),)
    assert proposals(star, opponent_marks=marks).change == (
        Change("power", 80, "current_percent_add")
    )
    assert proposals("自己每有1层萌化，获得连击数+3。", actor_cute_layers=2).change == (
        Change("hits", 6, "current_add")
    )


def test_permanent_stat_growth_uses_confirmed_unit_cost():
    branches, pending, _ = infer(
        "使用能耗为3的技能后，获得双攻和双防永久+20%。", "trait", {}, None
    )
    assert not pending
    program = compile_rules(json.dumps(dict(
        format_version="battle-rules/1", season="S5", version="test", definitions=[dict(
            kind="trait", id="trait_cost", name="三鼓作气", source="test",
            elf_ids=["form"], branches=branches,
        )],
    )).encode())
    assert all(d.status == "unknown" for d in plan(program, _use()).decisions)
    use = _use().model_copy(update={"conditions": ActionFacts(unit_energy_cost=3)})
    assert {d.change.field for d in plan(program, use).proposed} == {"dual_attack", "dual_defense"}
    other = _use().model_copy(update={"conditions": ActionFacts(unit_energy_cost=6)})
    assert not plan(program, other).proposed


def test_response_success_permanent_stat_boost_requires_response_result():
    actions, pending, _ = infer("应对成功后，永久获得双攻+30%。", "trait", {}, None)
    assert not pending and actions[0]["params"]["when"] == {"kind": "response_success"}
    program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="S5",
                version="test",
                definitions=[
                    dict(
                        kind="trait",
                        id="trait_response",
                        name="应对增益",
                        source="test",
                        elf_ids=["form"],
                        branches=actions,
                    )
                ],
            )
        ).encode()
    )
    assert plan(program, _use()).decisions[0].status == "unknown"
    success = _use(response="status")
    assert plan(program, success).proposed[0].change == Change(
        "dual_attack", 30, "permanent_percent_add"
    )
    assert not plan(program, _use(response="failed")).proposed


def test_received_skill_attack_effect_is_explicit_and_not_per_combo_hit():
    effects = {"暗涌印记": ("effect_dark_tide_mark", "side")}
    actions, pending, _ = infer(
        "每受到1次技能攻击（不含连击），敌方获得1层暗涌印记。",
        "trait",
        effects,
        None,
    )
    assert not pending
    assert actions[0]["operation"] == "received_skill_attack_effect"
    assert actions[0]["target"] == "opponent_side"
    rule = dict(
        kind="trait",
        id="trait_received",
        name="受击特性",
        source="test",
        elf_ids=["form"],
        branches=actions,
    )
    program = compile_rules(
        json.dumps(
            dict(format_version="battle-rules/1", season="S5", version="1", definitions=[rule])
        ).encode()
    )
    before = _use().model_copy(
        update={"conditions": ActionFacts(received_skill_attack=None)}
    )
    assert not plan(program, before).proposed
    assert plan(program, before).decisions[0].status == "unknown"
    missed = before.model_copy(update={"conditions": ActionFacts(received_skill_attack=False)})
    assert plan(program, missed).decisions[0].status == "skipped"
    received = before.model_copy(update={"conditions": ActionFacts(received_skill_attack=True)})
    result = plan(program, received)
    assert result.proposed[0].change.field == "effect_dark_tide_mark"
    assert result.proposed[0].target == "side:enemy"
    # 连击段应由调用方只提交一次 after_use 事实，重复执行仍受去重键保护。
    applied = frozenset(d.key for d in result.proposed)
    assert not plan(program, received, applied).proposed


def test_received_attack_damage_trait_requires_actual_damage_hits():
    effects = {"星陨印记": ("effect_starfall_mark", "side")}
    actions, pending, _ = infer(
        "每受到1次攻击伤害，敌方获得3层星陨印记。", "trait", effects, None
    )
    assert not pending and actions[0]["operation"] == "received_skill_attack_effect"
    definition = dict(kind="trait", id="shell", name="乌龟塔理论", source="test",
                      elf_ids=["form"], branches=actions)
    program = compile_rules(json.dumps(dict(
        format_version="battle-rules/1", season="S5", version="1", definitions=[definition]
    )).encode())
    before = _use().model_copy(update={"conditions": ActionFacts(received_skill_attack=True)})
    assert not plan(program, before).proposed
    actual = before.model_copy(update={"conditions": ActionFacts(received_damage_hits=3)})
    assert plan(program, actual).proposed[0].change.value == 9


def test_energy_empty_after_use_is_required_for_conditional_power():
    program = _attack("造成物伤，使用后若能量耗尽，本次技能威力+120。")
    unknown = plan(program, _use())
    assert not unknown.proposed and unknown.decisions[0].status == "unknown"
    facts = _use().model_copy(
        update={"conditions": ActionFacts(actor_energy_empty_after_use=False)}
    )
    assert plan(program, facts).decisions[0].status == "skipped"
    depleted = facts.model_copy(
        update={"conditions": ActionFacts(actor_energy_empty_after_use=True)}
    )
    result = plan(program, depleted)
    assert result.proposed[0].change == Change("power", 120, "current_add")


def test_turn_end_skill_power_growth_uses_current_slot_value():
    actions, pending, _ = infer(
        "造成物伤，回合结束时，本技能威力永久+20。", "skill", {}, "physical"
    )
    assert not pending and actions[0]["phase"] == "turn_end"
    rule = dict(
        kind="skill",
        id="wave",
        name="水波术",
        source="test",
        branches=actions,
        provenance=dict(
            source_key="test",
            description="造成物伤，回合结束时，本技能威力永久+20。",
            basis=dict(
                category="physical", element="water", power=50, energy=1, hits=1, reduction=None
            ),
        ),
    )
    program = compile_rules(
        json.dumps(
            dict(
                format_version="battle-rules/1",
                season="S5",
                version="test",
                definitions=[rule],
            )
        ).encode()
    )
    use = _use(skill="wave").model_copy(
        update={
            "trigger": "turn_end",
            "used_slot": None,
            "slots": (Slot(slot_id="one", skill_id="wave", power=70, confirmed=True),),
        }
    )
    result = plan(program, use)
    assert len(result.proposed) == 1
    assert result.proposed[0].change == Change("current_power", 90, "set")
    assert result.proposed[0].growth == ("power", "add", 20)


def test_turn_end_team_energy_and_mobius_require_explicit_facts():
    team, pending, _ = infer("回合结束时，双方队伍中的所有精灵回复1能量。", "trait", {}, None)
    assert not pending and {item["target"] for item in team} == {"actor_side", "opponent_side"}
    mobius, pending, _ = infer("回合结束时，若自己能量为0，回复10能量。", "trait", {}, None)
    assert not pending and mobius[0]["params"]["when"]["kind"] == "actor_energy_empty_at_turn_end"

    def trait_program(branches):
        return compile_rules(
            json.dumps(
                dict(
                    format_version="battle-rules/1",
                    season="S5",
                    version="test",
                    definitions=[
                        dict(
                            kind="trait",
                            id="trait",
                            name="回合末特性",
                            source="test",
                            elf_ids=["form"],
                            branches=branches,
                        )
                    ],
                )
            ).encode()
        )

    moment = _use().model_copy(update={"trigger": "turn_end", "used_slot": None, "slots": ()})
    team_result = plan(trait_program(team), moment)
    assert {d.target for d in team_result.proposed} == {"side:self", "side:enemy"}
    mobius_program = trait_program(mobius)
    unknown = plan(mobius_program, moment)
    assert unknown.decisions[0].status == "unknown"
    empty = moment.model_copy(
        update={"conditions": ActionFacts(actor_energy_empty_at_turn_end=True)}
    )
    assert plan(mobius_program, empty).proposed[0].change == Change(
        "energy", 10, "requested_gain"
    )


def test_season_source_is_independent_from_old_rules(tmp_path):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE skill_definition(skill_id,skill_name,deleted_at);
        CREATE TABLE elf_definition(elf_id,forms_json,deleted_at);
        CREATE TABLE effect_definition(effect_id,effect_name,owner_scope,deleted_at);
        INSERT INTO skill_definition VALUES ('hit','测试',NULL);
    """)
    db.execute("INSERT INTO skill_definition VALUES (?,'聚能',NULL)", (DEFAULT_COMMON_SKILL_ID,))
    for i in (1, 2):
        db.execute(
            "INSERT INTO elf_definition VALUES (?,?,NULL)",
            (
                f"elf{i}",
                json.dumps(
                    {
                        "avatar_source": {"identity_key": f"nrc:00{i}:形态{i}"},
                        "ability": {"name": "同名"},
                    }
                ),
            ),
        )
    reviewed = json.loads(REVIEWED.read_bytes())
    reviewed["definitions"] = [
        d for d in reviewed["definitions"] if d["id"] == DEFAULT_COMMON_SKILL_ID
    ]
    skill = """<table><tr><th>名</th></tr><tr data-skill-catalog-id="s1"
      data-skill-catalog-category="物攻" data-skill-catalog-type="普通">
      <td></td><td><a href="/nrc/测试">测试</a></td><td></td><td></td><td>2</td>
      <td>45</td><td>造成物伤，2连击。</td></tr></table>"""
    traits = "".join(
        f"""<div class="nrc-feature-catalog-card" data-skill-catalog-id="t{i}">
      <a href="/nrc/同名{i}"></a><b class="nrc-skill-catalog-card-name">同名</b>
      <i class="nrc-feature-card-description">随机{i}点</i></div>"""
        for i in (1, 2)
    )
    elves = "".join(
        f"""<tr><td>00{i}</td><td></td><td>形态{i}</td><td></td>
                      <td><a href="/nrc/同名{i}">同名</a></td></tr>"""
        for i in (1, 2)
    )
    for name, source in {
        "技能列表": skill,
        "特性图鉴": traits,
        "精灵列表": f"<table><tr></tr>{elves}</table>",
    }.items():
        (tmp_path / f"{name}.html").write_text(source, encoding="utf8")

    def build():
        return generate(tmp_path, db, json.dumps(reviewed).encode(), "S5", "full")

    program = build()
    assert summarize(program)["bindings"] == 2
    assert program.rules.engine_min_version is not None
    assert {(item.id, item.revision) for item in program.rules.required_capabilities} == {
        (item.branch.operation, item.branch.revision) for item in program.branches
    }
    assert program.rules.definitions[0].provenance.basis.hits == 2
    first, second = program.rules.definitions[1:3]
    assert first.name == second.name and first.id != second.id and first.elf_ids != second.elf_ids
    assert build().fingerprint == program.fingerprint
    reviewed["definitions"].append(first.model_dump())
    (tmp_path / "特性图鉴.html").write_text(traits.replace("随机1点", "随机9点"), encoding="utf8")
    with pytest.raises(ValueError, match="重新审核"):
        build()
    db.close()


def test_reward_is_driven_by_actual_removal_only():
    program = _attack("造成物伤，驱散敌方所有印记，每驱散1层，获得魔攻+20%。")
    before = _use()
    assert plan(program, before).decisions[-1].status == "unknown"
    empty = before.model_copy(update={"dispelled_opponent_marks": 0})
    assert plan(program, empty).decisions[-1].status == "skipped"
    actual = before.model_copy(update={"dispelled_opponent_marks": 3})
    result = plan(program, actual)
    assert result.proposed[0].change.unit == "request_dispel_all"
    assert result.proposed[1].change.field == "effect_magic_attack_up_layered"
    assert result.proposed[1].change.value == 6
    assert (
        len(
            infer("造成物伤，驱散敌方所有印记，每驱散1层，获得魔攻+25%。", "skill", {}, "physical")[
                0
            ]
        )
        == 0
    )


def test_conditional_layers_and_recovery_require_correct_response():
    layers, pending, _ = infer(
        "减伤80%，应对攻击：敌方获得2层冻结。",
        "skill",
        {"冻结": ("effect_freeze", "elf")},
        "defense",
    )
    assert not pending and layers[0]["params"] == {
        "effect_id": "effect_freeze",
        "layers": 2,
        "response": "attack",
    }
    program = _attack("造成物伤，应对状态：自己回复50%生命和5能量。")
    assert not plan(program, _use(response="failed")).proposed
    assert not plan(program, _use()).proposed
    assert [d.change.value for d in plan(program, _use(response="status")).proposed] == [50, 5]
    acts, _, _ = infer("使用草系技能时，敌方获得3层中毒。", "trait", {}, None)
    assert acts[0]["phase"] == "on_use" and acts[0]["params"]["layers"] == 3


@pytest.mark.parametrize(("left", "loss"), [(0, 0), (1, 1), (3, 3), (8, 3), (None, None)])
def test_energy_steal_does_not_cap_gain_by_loss(left, loss):
    program = _attack("造成物伤，偷取敌方3能量。")
    use = _use().model_copy(update={"opponent_id": "other", "opponent_energy": left})
    debit, credit = plan(program, use).decisions
    assert credit.target == "self" and credit.change.value == 3
    assert debit.target == "other"
    if loss is None:
        assert debit.status == "unknown"
    else:
        assert debit.change.value == loss


@pytest.mark.parametrize(
    ("sentence", "phase", "amount"),
    [
        ("入场时偷取敌方场上所有精灵2能量。", "entry", 2),
        ("离场时回复10能量。", "exit", 10),
        ("回合结束时，回复3能量。", "turn_end", 3),
    ],
)
def test_trait_lifecycle_is_not_skill_use(sentence, phase, amount):
    actions, missing, _ = infer(sentence, "trait", {}, None)
    assert not missing
    rule = dict(
        kind="trait", id="test", name="测试", source="test", elf_ids=["form"], branches=actions
    )
    program = compile_rules(
        json.dumps(
            dict(format_version="battle-rules/1", season="S5", version="1", definitions=[rule])
        ).encode()
    )
    assert not plan(program, _use()).proposed
    moment = Use(
        battle_id="b",
        action_id="e",
        actor_id="one",
        side="self",
        form_id="form",
        trigger=phase,
        confirmed=True,
        opponent_id="two",
        opponent_energy=1,
        slots=(),
    )
    result = plan(program, moment)
    assert result.proposed[-1].change.value == amount
    assert not plan(program, moment, frozenset(d.key for d in result.proposed)).proposed


@pytest.mark.parametrize(
    ("state", "success"),
    [
        (None, False),
        (dict(turn=1), False),
        (dict(turn=2, started_turn=1, ready_skill_id="attack"), False),
        (dict(turn=2, started_turn=1, ready_skill_id="other", outcome="success"), False),
        (dict(turn=2, started_turn=1, ready_skill_id="attack", outcome="interrupted"), False),
        (dict(turn=2, started_turn=1, ready_skill_id="attack", outcome="defeated"), False),
        (dict(turn=2, started_turn=1, ready_skill_id="attack", outcome="success"), True),
        (dict(turn=1, bypass=True, outcome="success"), True),
        (dict(turn=1, bypass=True, outcome="interrupted"), False),
    ],
)
def test_charge_gates_damage_and_rewards(state, success):
    from app.battle_engine.schema import ChargeContext

    program = _attack("蓄力，造成物伤，5连击。")
    use = _use().model_copy(update={"charge": ChargeContext(**state) if state else None})
    result = preview_attack(program, use, _context())
    assert (result.damage_value is not None) == success
    if success:
        assert result.explanation["hit_count"] == 5
    actions, remaining, _ = infer(
        "蓄力，自己获得2层龙噬印记。",
        "skill",
        {"龙噬印记": ("effect_dragon_bite_mark", "side")},
        "status",
    )
    assert not remaining
    rule = dict(kind="skill", id="attack", name="咒火", source="test", branches=actions)
    program = compile_rules(
        json.dumps(
            dict(format_version="battle-rules/1", season="S5", version="1", definitions=[rule])
        ).encode()
    )
    marks = [d for d in plan(program, use).proposed if d.change.field == "effect_dragon_bite_mark"]
    assert bool(marks) == success
    if success:
        assert marks[0].change.value == 2 and marks[0].target == "side:self"


def test_charge_exemption_source():
    stance, _, _ = infer("自己回复20%生命，下次技能无需蓄力。", "skill", {}, "status")
    assert len(stance) == 2 and stance[1]["params"]["effect_id"] == "effect_next_charge_free"
    guard, pending, _ = infer(
        "减伤70%，本技能可以在蓄力状态下使用，应对攻击：下次技能无需蓄力。", "skill", {}, "defense"
    )
    assert guard[0]["params"]["response"] == "attack" and not pending
    assert guard[1]["operation"] == "charge_option"
