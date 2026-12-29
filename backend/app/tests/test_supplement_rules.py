"""补充候选的数值、事件归属、缺失事实与历史兼容，全部使用隔离内存输入。"""

import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.battle_engine.attack import preview_attack
from app.battle_engine.compiler import compile_rules
from app.battle_engine.cost import preview_cost
from app.battle_engine.growth import accepted_growth, effective_basis
from app.battle_engine.mechanisms import FactValue
from app.battle_engine.planner import plan
from app.battle_engine.replay import _summary, record_preview
from app.battle_engine.rule_facts import ReactionFact, RuleFacts
from app.battle_engine.schema import ActiveEffect, Slot, Use
from app.data_pipeline.rocom.season_rules import infer
from app.data_pipeline.rocom.season_supplement import supplement
from app.services.data_packages.archive import digest, encode
from app.services.rule_tuning_service import _parameters
from app.tests.test_season_rules import _attack, _context, _use


def effects():
    rows = json.loads(
        (Path(__file__).parents[1] / "seed/effect_definitions_p0.json").read_text("utf8")
    )
    return {r["effect_name"]: (r["effect_id"], r["owner_scope"]) for r in rows}


def candidate(text, *, trait=False, category="physical", energy=5):
    branches, pending, hits = infer(text, "trait" if trait else "skill", effects(), category)
    assert not pending, pending
    data = _attack("造成物伤。").rules.payload()
    row = data["definitions"][0]
    row["branches"] = branches
    row["pending"] = []
    if trait:
        row.update(kind="trait", elf_ids=["form"])
        row["provenance"]["basis"] = None
    else:
        row["provenance"]["basis"].update(category=category, hits=hits, energy=energy)
    row["provenance"]["description"] = text
    return compile_rules(encode(data))


def use_with(metrics=None, **kwargs):
    data = _use().model_dump()
    data.update({"opponent_id": "enemy", **kwargs})
    if metrics is not None:
        data["rule_facts"] = {"values": [{"metric": k, "value": v} for k, v in metrics.items()]}
    return Use.model_validate(data)


@pytest.mark.parametrize("text,kind,field,amount", [
    ("造成物伤。自己每进入1次蓄力状态，本技能能耗永久-2。", "charge_started", "energy", 2),
    ("造成物伤，每被攻击1次。本技能能耗永久-1。", "damage_received", "energy", 1),
    ("造成魔伤，每受到1次抵抗的技能攻击（不含连击），本技能威力永久+20。",
     "attack_received", "power", 20),
    ("造成物伤，每受到1次抵抗的技能攻击（不含连击），本技能能耗永久-1。",
     "attack_received", "energy", 1),
])
def test_held_growth_uses_each_actual_result_and_original_skill(text, kind, field, amount):
    program = candidate(text)
    basis = program.rules.definitions[0].provenance.basis
    use = use_with(
        {"incoming_resisted": 1}, trigger="reaction", used_slot=None,
        reaction=dict(event_id="actual1", owner_id="self", subject="actor", kind=kind),
    )
    first = plan(program, use)
    assert len(first.proposed) == 1
    decision = first.proposed[0]
    assert decision.change.field == field and decision.change.value == amount
    accepted = frozenset([decision.key])
    assert plan(program, use.model_copy(update={"action_id": "retry"}), accepted).decisions[
        0
    ].status == "duplicate"
    growth = accepted_growth(first, accepted)
    assert growth[0].skill_id == use.slots[0].skill_id
    value = effective_basis(use, use.slots[0].skill_id, basis, growth)
    expected = getattr(basis, field) + (amount if field == "power" else -amount)
    assert getattr(value, field) == expected
    changed = use.model_copy(update={"slots": (use.slots[0].model_copy(
        update={"skill_id": "borrowed"},
    ),)})
    assert not plan(program, changed).decisions
    assert effective_basis(changed, "borrowed", basis, growth) == basis
    if "抵抗" in text:
        missing = use.model_copy(update={"rule_facts": None})
        assert plan(program, missing).decisions[0].status == "unknown"
    wrong = use.model_copy(update={"reaction": ReactionFact(
        event_id="actual2", owner_id="self", kind=kind, subject="opponent",
    )})
    assert not plan(program, wrong).proposed


def test_infection_converts_only_confirmed_poison_on_direct_defeat():
    program = candidate("若击败敌方则将中毒转化为中毒印记。")
    use = use_with(
        {"opponent_poison_after_damage": 3},
        conditions=dict(opponent_defeated=True),
        skill_completion="completed",
    )
    result = plan(program, use)
    assert len(result.proposed) == 1
    assert result.proposed[0].change.field == "effect_poison_mark"
    assert result.proposed[0].change.value == 3
    assert result.proposed[0].change.unit == "request_convert_poison_layers_to_mark"

    not_defeated = use.model_copy(update={
        "conditions": use.conditions.model_copy(update={"opponent_defeated": False}),
    })
    assert plan(program, not_defeated).decisions[0].status == "skipped"

    unknown_poison = use.model_copy(update={"rule_facts": None})
    assert plan(program, unknown_poison).decisions[0].status == "unknown"


def test_held_discount_stops_at_zero_without_saving_negative_cost():
    program = candidate("造成物伤，每被攻击1次。本技能能耗永久-1。", energy=1)
    use = use_with(trigger="reaction", used_slot=None, reaction=dict(
        event_id="hit1", owner_id="self", kind="damage_received", subject="actor",
    ))
    first = plan(program, use)
    growth = accepted_growth(first, frozenset([first.proposed[0].key]))
    second = plan(program, use.model_copy(update={"reaction": use.reaction.model_copy(
        update={"event_id": "hit2"},
    )}))
    growth += accepted_growth(second, frozenset([second.proposed[0].key]))
    base = program.rules.definitions[0].provenance.basis
    assert effective_basis(use, use.slots[0].skill_id, base, growth).energy == 0
    later = growth[-1].model_copy(update={"key": "later-cost", "mode": "add", "value": 1})
    assert effective_basis(use, use.slots[0].skill_id, base, (*growth, later)).energy == 1
    with pytest.raises(ValidationError, match="永久减费"):
        FactValue(field="power", unit="permanent_reduce", value=1)


def test_combustion_and_survival_are_ordered_explicit_requests():
    program = candidate("使敌方身上的灼烧翻倍，并触发1次灼烧伤害。", category="status")
    changes = plan(program, use_with()).proposed
    assert [d.change.unit for d in changes] == [
        "requested_layer_multiplier", "requested_full_status_settlement",
    ]
    program = candidate(
        "减伤60%，应对攻击：本回合受到致命伤害时，保留1生命值。", category="defense",
    )
    assert not plan(program, use_with()).proposed
    result = plan(program, use_with(response="attack"))
    assert result.proposed[0].change.unit == "survive_each_lethal_this_turn"


@pytest.mark.parametrize("changes", [dict(listen="used_slot"), dict(target="actor"),
                                     dict(element="fire"), dict(phase="incoming_attack")])
def test_held_reaction_rejects_invalid_binding(changes):
    program = candidate("造成物伤，每被攻击1次。本技能能耗永久-1。")
    raw = program.rules.payload()
    raw["definitions"][0]["branches"][0].update(changes)
    with pytest.raises(ValueError):
        compile_rules(encode(raw))


@pytest.mark.parametrize(
    ("text", "metrics", "field", "value"),
    [
        ("自己的能量可以超过能量上限。", {}, "energy", 1),
        ("可获得的萌化层数不受限制。", {}, "cute", 1),
        ("仅可使用1号和3号位技能。", {}, "skills", 5),
        ("携带的技能受能耗变化效果的影响翻倍。", {}, "energy", 2),
        ("自己的能耗增加变为能耗降低；能耗降低变为能耗增加。", {}, "energy", -1),
        ("赋予的印记不会替换其他印记，而是同时生效。", {}, "marks", 1),
        (
            "行动时，敌方每有1层增益，本次行动技能威力+10%，速度+5。",
            {"opponent_buff_layers": 3},
            "power",
            30,
        ),
        (
            "攻击时，若敌方血脉是首领血脉，技能威力+100%。",
            {"opponent_leader_bloodline": 1},
            "power",
            100,
        ),
        (
            "攻击时，若敌方血脉是污染血脉，技能威力+100%。",
            {"opponent_pollution_bloodline": 1},
            "power",
            100,
        ),
        ("本场战斗首次使用的技能获得迅捷。", {"first_skill_in_battle": 1}, "swift", 1),
        ("携带的无额外效果的攻击技能，威力+30%。", {"non_effect_attack": 1}, "power", 30),
        (
            "双方场上每有1种不同的印记，自己获得魔攻+50%。",
            {"field_mark_kinds": 3},
            "magic_attack",
            150,
        ),
        ("入场后首次行动，所选技能使用次数+1。", {"first_action_since_entry": 1}, "uses", 1),
    ],
)
def test_trait_frozen_values(text, metrics, field, value):
    program = candidate(text, trait=True)
    use = use_with(metrics, conditions={"attack_skill": True})
    matching = [d for d in plan(program, use).proposed if d.change.field == field]
    assert len(matching) == 1
    assert matching[0].change.value == value


@pytest.mark.parametrize(
    ("text", "metric", "field", "value"),
    [
        (
            "己方精灵每应对1次，自己入场时水系和武系技能威力+20%。",
            "team_response_count",
            "water_and_martial",
            60,
        ),
        (
            "己方精灵每使用1次状态技能，自己入场时毒系和萌系技能威力+10。",
            "team_status_count",
            "poison_and_cute",
            30,
        ),
        (
            "己方精灵每使用1次防御技能，自己入场时机械系和地系技能威力+10%。",
            "team_defense_count",
            "mechanical_and_earth",
            30,
        ),
        ("己方其他精灵每有1层萌化，自己入场时全技能能耗-1。", "team_cute_layers", "energy", -3),
        (
            "敌方每使用1次「聚能」技能或更换精灵，自己入场时获得魔攻+20%。",
            "enemy_focus_switch_count",
            "magic_attack",
            60,
        ),
        (
            "己方精灵每完整使用1次「选择」技能（「明」和「暗」各1次），自己入场时获得物攻+40%。",
            "paired_choice_count",
            "physical_attack",
            120,
        ),
    ],
)
def test_entry_snapshots_are_values_not_accumulated_rewards(text, metric, field, value):
    program = candidate(text, trait=True)
    first = plan(program, use_with({metric: 3}, trigger="entry", used_slot=None))
    assert first.proposed[0].change.field == field
    assert first.proposed[0].change.value == value
    # 相同历史重新入场得到同一个快照，不把此前数值再次相加。
    second = plan(
        program, use_with({metric: 3}, trigger="entry", used_slot=None, action_id="entry2")
    )
    assert second.proposed[0].change == first.proposed[0].change
    missing = plan(program, use_with(trigger="entry", used_slot=None))
    assert not missing.proposed and missing.decisions[0].status == "unknown"


@pytest.mark.parametrize(
    ("text", "metric", "number", "expected"),
    [
        ("受到自己携带技能系别的攻击伤害-40%。", "incoming_matches_carried", 1, 40),
        ("受到非敌方系别的技能攻击时伤害-50%。", "incoming_off_type", 1, 50),
        ("能耗小于等于1的攻击技能，无法对自己造成伤害。", "incoming_cost", 1, 100),
        ("能量等于0的精灵，无法对自己造成伤害。", "incoming_attacker_energy", 0, 100),
    ],
)
def test_incoming_guards_do_not_run_for_own_attack(text, metric, number, expected):
    program = candidate(text, trait=True)
    outgoing = plan(program, use_with({metric: number}))
    assert not outgoing.decisions
    incoming = plan(program, use_with({metric: number}, trigger="incoming_attack", used_slot=None))
    assert incoming.proposed[0].change.value == expected


@pytest.mark.parametrize(
    ("text", "kind", "subject", "amount", "expected", "unit"),
    [
        (
            "敌方受到中毒效果伤害时，自己回复等量生命。",
            "poison_damage",
            "opponent",
            17,
            17,
            "requested_heal_value",
        ),
        (
            "敌方受到灼烧伤害时，自己回复等量生命。",
            "burn_damage",
            "opponent",
            23,
            23,
            "requested_heal_value",
        ),
        (
            "每回复1能量，同时回复5%生命。",
            "energy_recovered",
            "actor",
            3,
            15,
            "requested_max_hp_percent",
        ),
        (
            "每次进入蓄力状态，获得全技能能耗永久-2。",
            "charge_started",
            "actor",
            None,
            -2,
            "protected_permanent_add",
        ),
        (
            "应对成功后，下次攻击威力翻倍。",
            "response_success",
            "actor",
            None,
            2,
            "next_attack_power_multiply",
        ),
        (
            "获得增益时，额外获得层数+2。",
            "ordinary_buff_gained",
            "actor",
            None,
            2,
            "ordinary_buff_extra_layers",
        ),
        (
            "每受到1次攻击伤害，己方队伍获得1次随机奉献。",
            "damage_received",
            "actor",
            5,
            1,
            "manual_dedication_allocation",
        ),
    ],
)
def test_reactions_use_actual_subject_and_deduplicate_each_result(
    text, kind, subject, amount, expected, unit
):
    program = candidate(text, trait=True)
    reaction = dict(event_id="result1", owner_id="self", kind=kind, subject=subject, amount=amount)
    use = use_with(trigger="reaction", used_slot=None, reaction=reaction)
    decision = plan(program, use).proposed[0]
    assert decision.change.value == expected and decision.change.unit == unit
    accepted = frozenset([decision.key])
    assert plan(program, use, accepted).decisions[0].status == "duplicate"
    retried = use.model_copy(update={"action_id": "another-wrapper", "use_index": 2})
    assert plan(program, retried, accepted).decisions[0].status == "duplicate"
    next_result = use_with(
        trigger="reaction", used_slot=None, reaction={**reaction, "event_id": "result2"}
    )
    assert plan(program, next_result, accepted).proposed
    other = use_with(
        trigger="reaction",
        used_slot=None,
        reaction={
            **reaction,
            "subject": "actor" if subject == "opponent" else "opponent",
        },
    )
    assert plan(program, other).decisions[0].status == "skipped"
    assert not plan(program, use_with()).decisions


def test_skill_granted_opponent_buffs_remain_removable_and_nutrient_is_not_recursive():
    text = "使用技能水弹后，敌方获得双攻+10%，双防-10%。"
    changes = plan(
        candidate(text, trait=True), use_with(conditions={"skill_name": "水弹"})
    ).proposed
    assert [d.change.value for d in changes] == [10, -10]
    assert all(d.change.unit == "ordinary_percent_add" for d in changes)
    box = candidate("自己力竭时，敌方获得攻防+20%。", trait=True)
    use = use_with(
        trigger="reaction",
        used_slot=None,
        reaction={
            "event_id": "death",
            "owner_id": "self",
            "kind": "defeated",
            "subject": "actor",
        },
    )
    assert all(d.change.unit == "ordinary_percent_add" for d in plan(box, use).proposed)
    nutrient = candidate("获得增益时，额外获得层数+2。", trait=True)
    assert not plan(nutrient, use).proposed  # 力竭或特性增益不是普通增益事件。


def test_dynamic_cost_uses_before_state_and_missing_is_not_zero():
    program = candidate("造成魔伤，敌方每有1层中毒效果，本技能能耗-1，敌方获得1层中毒。")
    poisoned = use_with(opponent_effects=(ActiveEffect(effect_id="effect_poison", layers=3),))
    assert preview_cost(program, poisoned).cost == 2
    assert preview_cost(program, use_with(opponent_effects=())).cost == 5
    assert preview_cost(program, use_with()).cost is None
    assert preview_cost(program, use_with()).unknown_factors
    # 新增的一层只在使用后提议，不会提前再减一次费用。
    assert plan(program, poisoned).proposed[-1].change.value == 1
    harden = candidate("减伤90%，若上次使用攻击技则本技能能耗-2，应对攻击。", category="defense")
    assert preview_cost(harden, use_with({"last_used_attack": 1})).cost == 3
    assert preview_cost(harden, use_with({"last_used_attack": 0})).cost == 5
    assert preview_cost(harden, use_with()).cost is None


@pytest.mark.parametrize("response, power", [("failed", 50), ("status", 110)])
def test_poison_power_response_replaces_coefficient(response, power):
    program = candidate(
        "造成魔伤，敌方每有1层中毒效果，本次技能威力+10，应对状态：改为本次威力+40。"
    )
    use = use_with(
        response=response, opponent_effects=(ActiveEffect(effect_id="effect_poison", layers=2),)
    )
    result = preview_attack(program, use, _context())
    assert result.explanation["display_power"] == str(power)
    assert not result.unknown_factors
    unknown = preview_attack(program, use.model_copy(update={"response": None}), _context())
    assert unknown.unknown_factors


def test_actual_damage_multiplier_is_separate_from_power_and_applied_before_floor():
    iron = candidate("造成魔伤，应对状态：本次伤害翻倍。")
    use = use_with(response="status")
    result = preview_attack(iron, use, _context(response_multiplier=2))
    assert result.explanation["display_power"] == "30"
    assert result.damage_value == int(Decimal(30) * 37 / 41 * 2)
    split = candidate("造成魔伤，对混血精灵造成伤害+50%。")
    result = preview_attack(split, use_with({"opponent_is_hybrid": 1}), _context())
    assert result.damage_value == int(Decimal(30) * 37 / 41 * Decimal("1.5"))
    assert result.explanation["display_power"] == "30"


@pytest.mark.parametrize(
    "switched, multiplier, expected", [(True, 0.5, 120), (True, 2, 240), (False, 0.5, 15)]
)
def test_ignore_resistance_keeps_super_effective_and_condition(switched, multiplier, expected):
    program = candidate("造成物伤，若敌方本回合更换精灵，本次威力+90且无视敌方系别抵抗。")
    result = preview_attack(
        program,
        use_with(conditions={"opponent_switched": switched}),
        _context(type_multiplier=multiplier),
    )
    assert Decimal(result.explanation["display_power"]) == expected


@pytest.mark.parametrize(
    ("text", "response", "unit", "value"),
    [
        ("造成物伤，敌方获得3回合禁足。", "failed", "movement_lock_turns", 3),
        ("造成大量物伤，自己等级-5。", "failed", "ordinary_flat_add", -5),
        ("使敌方精灵返场。", "failed", "request_immediate_return", 1),
        ("减伤90%，应对攻击：防御技能冷却-1。", "attack", "request_cooldown_delta", -1),
        ("减伤70%，应对攻击：下回合所选技能使用次数+1。", "attack", "next_turn_uses_add", 1),
        ("光系技能威力永久+50%，应对防御：改为永久+100%。", "failed", "permanent_percent_add", 50),
        (
            "光系技能威力永久+50%，应对防御：改为永久+100%。",
            "defense",
            "permanent_percent_add",
            100,
        ),
        (
            "携带的攻击技能获得附加中毒3，应对防御：改为获得附加中毒6。",
            "defense",
            "carried_attack_poison_add",
            6,
        ),
    ],
)
def test_lifetime_and_target_units_are_explicit(text, response, unit, value):
    proposed = plan(candidate(text), use_with(response=response)).proposed
    assert any(d.change.unit == unit and d.change.value == value for d in proposed)


def test_permanent_power_is_attached_to_original_skill_and_not_current_damage():
    program = candidate("造成魔伤，若自己上回合未使用攻击技能，本技能威力永久+20。")
    use = use_with({"previous_attack": 0})
    planned = plan(program, use)
    records = accepted_growth(planned, frozenset(d.key for d in planned.proposed))
    assert len(records) == 1 and records[0].skill_id == "attack"
    assert preview_attack(program, use, _context()).explanation["display_power"] == "30"
    basis = program.rules.definitions[0].provenance.basis
    assert effective_basis(use, "attack", basis, records).power == 50
    assert effective_basis(use, "another", basis, records).power == 30


def test_slot_lock_also_applies_when_another_skill_is_used():
    program = candidate("造成物伤，此技能位置不会改变。")
    use = use_with(
        used_slot="two",
        slots=(
            Slot(slot_id="one", skill_id="attack", confirmed=True),
            Slot(slot_id="two", skill_id="other", confirmed=True),
        ),
    )
    proposed = plan(program, use).proposed
    assert len(proposed) == 1 and proposed[0].target == "one"
    assert proposed[0].change.unit == "slot_lock"


@pytest.mark.parametrize("value", [True, "1", -1, 1.1])
def test_extended_values_are_strict_nonnegative_integers(value):
    with pytest.raises(ValidationError):
        RuleFacts.model_validate({"values": [{"metric": "opponent_poison", "value": value}]})


def test_fact_validation_rejects_duplicates_conflicts_and_wrong_owners():
    with pytest.raises(ValidationError, match="重复"):
        RuleFacts(values=({"metric": "unit_cost", "value": 1},) * 2)
    with pytest.raises(ValidationError, match="0 或 1"):
        use_with({"last_used_attack": 2})
    with pytest.raises(ValidationError, match="矛盾"):
        use_with({"unit_cost": 4}, conditions={"unit_energy_cost": 3})
    with pytest.raises(ValidationError, match="当前监听者"):
        use_with(
            trigger="reaction",
            used_slot=None,
            reaction={
                "event_id": "r",
                "owner_id": "enemy",
                "kind": "damage_received",
                "subject": "actor",
            },
        )
    with pytest.raises(ValidationError):
        ReactionFact(event_id="r", owner_id="self", kind="damage_received")
    with pytest.raises(ValidationError):
        FactValue(field="power", unit="ordinary_percent_add", event="arbitrary_code")


def test_tuning_exposes_only_numeric_coefficients_and_templates_keep_future_clauses_pending():
    text = "造成魔伤，敌方每有1层中毒效果，本次技能威力+10，应对状态：改为本次威力+40。"
    program = candidate(text)
    fields = {p.field for p in _parameters(program.rules.definitions[0], {}) if p.branch}
    assert fields == {"value", "alternate"}
    assert supplement(text + "并触发新效果。", "skill", effects(), "magic") is None
    assert infer(text + "并触发新效果。", "skill", effects(), "magic")[1]


def test_new_optional_fields_preserve_old_record_digest_and_new_facts_affect_digest():
    program = _attack("造成物伤。")
    planned, record = record_preview(program, _use())
    # 复现新增字段前的摘要输入，而非拿当前函数自己验证自己。
    before = _use().model_dump(mode="json")
    for name in (
        "conditions",
        "hit_index",
        "hit_count",
        "hit_result",
        "skill_completion",
        "target_poison_immunity",
        "opponent_action",
        "choices",
        "transmission",
        "rule_facts",
        "reaction",
        "lethal_damage",
        "trait_profile",
        "pre_damage_effects",
        "response_progress",
        "burst_history",
        "step_inheritance",
        "threat_assessment",
        "grant_sources",
        "morphed_slots",
        "buff_gain",
        "entry_skill_copy",
        "used_slot_position",
    ):
        before.pop(name)
    expected = digest(
        encode(
            {
                "before": before,
                "decisions": [asdict(d) for d in planned.decisions],
                "pending": planned.pending,
            }
        )
    )
    assert record.decision_digest == expected
    assert _summary(plan(program, _use().model_copy(
        update={"used_slot_position": 0},
    ))) != expected
    changed = plan(program, use_with({"last_used_attack": 0}))
    assert _summary(changed) != record.decision_digest


def test_after_use_recovery_does_not_change_cost_and_cooldown_needs_no_interrupt():
    defense = candidate("减伤70%，应对攻击：回复能量，回复值等于被应对技能能耗的2倍。")
    # 恢复量未知可以挂起恢复提案，不能因此推断本招支付费用也未知。
    assert preview_cost(defense, use_with(response="attack")).cost == 5
    regain = plan(defense, use_with({"opponent_unit_cost": 3}, response="attack"))
    assert regain.proposed[0].change.value == 6
    cooldown = candidate("敌方获得双防-80%，应对防御：额外使被应对技能冷却2回合。")
    use = use_with(
        response="defense",
        opponent_action={
            "confirmed": True,
            "slot_id": "enemy-slot",
            "action_id": "enemy-action",
            "energy_paid": 2,
            "skill_id": "defense",
            "category": "defense",
        },
    )
    assert any(
        d.change.unit == "set_cooldown" and d.change.value == 2
        for d in plan(cooldown, use).proposed
    )
    missing = use.model_copy(update={"opponent_action": None})
    assert any(d.status == "unknown" for d in plan(cooldown, missing).decisions)


def test_zero_recovery_cannot_be_claimed_as_actual_recovery():
    with pytest.raises(ValidationError, match="不能为零"):
        ReactionFact(
            event_id="r", owner_id="self", kind="energy_recovered", subject="actor", amount=0
        )
