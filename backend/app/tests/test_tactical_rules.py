"""四槽快照、历史系别及异常转换的共用机制回归。"""

import pytest

from app.battle_engine.attack import preview_attack
from app.battle_engine.mechanisms import (
    AdjacentPower,
    AppliedStatus,
    FormationModifier,
    GroupChange,
    MissingFact,
    NotTriggered,
    RandomDedication,
    ResponseDedication,
    ReturnToField,
    TimedSkillCost,
    TurnReward,
)
from app.battle_engine.planner import plan
from app.battle_engine.schema import ActionFacts, ActiveEffect, Fact, Slot
from app.tests.test_season_rules import _attack, _context, _use


@pytest.mark.parametrize(
    "mode,amount,facts,field,value,unit",
    [
        (
            "ice",
            10,
            dict(entry_skill_elements=("ice", "ice", "earth", "water"), attack_skill=True),
            "power",
            20,
            "current_percent_add",
        ),
        (
            "water",
            1,
            dict(entry_skill_elements=("water", "ice", "earth", "water")),
            "energy",
            -2,
            "current_cost_add",
        ),
        (
            "poison",
            2,
            dict(entry_skill_elements=("poison", "poison", "earth", "water")),
            "effect_poison",
            4,
            "requested_layers",
        ),
        (
            "drill",
            10,
            dict(opponent_skill_costs=(0, 1, 4, 7), attack_skill=True),
            "power",
            120,
            "current_percent_add",
        ),
        ("sweep", 10, dict(opponent_skill_costs=(0, 1, 4, 7)), "power", 120, "current_set"),
        ("mist", 1, dict(opponent_skill_costs=(0, 1, 4, 8)), "energy", 6, "requested_gain"),
        (
            "diversity",
            10,
            dict(opponent_skill_elements=("ice", "ice", "earth", "water"), attack_skill=True),
            "power",
            30,
            "current_add",
        ),
        ("discount", 10, dict(unit_energy_cost=0, base_energy_cost=3), "power", 30, "current_add"),
        (
            "surcharge",
            50,
            dict(unit_energy_cost=5, base_energy_cost=3),
            "power",
            100,
            "current_add",
        ),
        (
            "drink",
            5,
            dict(unit_energy_cost=1, base_energy_cost=3),
            "effect_dual_attack_up_layered",
            15,
            "requested_layers",
        ),
        (
            "mark_count",
            1,
            dict(opponent_marks=(ActiveEffect(effect_id="a", layers=3),)),
            "effect_starfall_mark",
            3,
            "requested_layers",
        ),
    ],
)
def test_formation_proposes_exact_units(mode, amount, facts, field, value, unit):
    op = FormationModifier(mode=mode, amount=amount)
    use = _use().model_copy(update={"conditions": ActionFacts(**facts)})
    change = op.propose(use, use.slots[0])
    assert (change.field, change.value, change.unit) == (field, value, unit)
    with pytest.raises(MissingFact):
        op.propose(_use(), _use().slots[0])


@pytest.mark.parametrize(
    "text,facts,power",
    [
        ("造成物伤，本技能能耗每+1，威力+50。", dict(unit_energy_cost=3, base_energy_cost=1), 130),
        ("造成魔伤，本技能能耗每-1，威力+10。", dict(unit_energy_cost=0, base_energy_cost=2), 50),
        (
            "造成魔伤，本技能威力等于敌方精灵技能总能耗的10倍。",
            dict(opponent_skill_costs=(0, 2, 3, 4)),
            90,
        ),
    ],
)
def test_skill_power_uses_frozen_cost_without_growing_slot(text, facts, power):
    program = _attack(text)
    use = _use().model_copy(update={"conditions": ActionFacts(**facts)})
    result = preview_attack(program, use, _context())
    assert result.explanation["display_power"] == str(power)
    assert not program.rules.definitions[0].pending
    assert use.slots[0].power == 30
    unknown = preview_attack(program, _use(), _context())
    assert unknown.unknown_factors


@pytest.mark.parametrize(
    "text,power",
    [
        ("造成物伤，技能威力为两侧技能威力和的三分之一，传动1。", 43),
        ("造成魔伤，威力额外增加两侧技能威力差的四分之一，传动1。", 62),
    ],
)
def test_adjacent_power_wraps_uses_frozen_current_values(text, power):
    program = _attack(text)
    use = _use()
    use = use.model_copy(
        update={
            "slots": (
                use.slots[0],
                Slot(slot_id="two", skill_id="b", power=0, confirmed=True),
                Slot(slot_id="three", skill_id="c", power=900, confirmed=True),
                Slot(slot_id="four", skill_id="d", power=130, confirmed=True),
            )
        }
    )
    assert preview_attack(program, use, _context()).explanation["display_power"] == str(power)
    for op in ("sum_third", "difference_quarter"):
        with pytest.raises(MissingFact):
            AdjacentPower(mode=op).propose(_use(), _use().slots[0])


@pytest.mark.parametrize("triggered", [False, True, None])
def test_previous_element_gate_distinguishes_absence_from_missing(triggered):
    text = "造成物伤，若上回合双方有精灵使用萌系技能，自己回复7能量。"
    program = _attack(text)
    known = None if triggered is None else ("cute",) if triggered else ()
    use = _use().model_copy(update={"conditions": ActionFacts(previous_elements=known)})
    result = plan(program, use)
    decision = result.decisions[0]
    assert decision.status == (
        "unknown" if triggered is None else "proposed" if triggered else "skipped"
    )
    if triggered:
        assert decision.change.value == 7


def test_random_dedication_waits_for_response_and_never_guesses_allocation():
    op = ResponseDedication()
    with pytest.raises(MissingFact):
        op.propose(_use(), None)
    assert op.propose(_use(response="failed"), None).unit == "manual_allocation"
    assert (
        op.propose(_use(response="defense"), None).field
        == "dedication:power,hits,poison,energy,lifesteal"
    )
    assert RandomDedication(layers=3).propose(_use(), None).value == 3


def test_timed_cost_requires_confirmed_enemy_used_skill():
    op = TimedSkillCost(group="used", amount=7, turns=3)
    with pytest.raises(MissingFact):
        op.propose(_use(), None)
    assert (
        TimedSkillCost(group="attacks", amount=2, turns=3).propose(_use(), None).unit
        == "cost_add_for_3_turns"
    )


def test_transfer_proposals_are_scoped_to_ordinary_modifiers():
    op = GroupChange(group="ordinary_modifiers", mode="exchange")
    assert op.propose(_use(), None).unit == "request_exchange"
    op = GroupChange(group="marks", mode="dispel_or_steal")
    with pytest.raises(MissingFact):
        op.propose(_use(), None)
    assert op.propose(_use(response="status"), None).unit == "request_steal_all"


def test_applied_status_counts_actual_positive_applications_once():
    op = AppliedStatus(status="effect_freeze", reward="effect_freeze", layers=2)
    use = _use().model_copy(update={"opponent_id": "enemy"})
    with pytest.raises(MissingFact):
        op.propose(use, None)
    fact = Fact(
        event_id="added",
        turn=1,
        actor_id=use.actor_id,
        target_id="enemy",
        kind="effect_added",
        subject="effect_freeze",
        amount=1,
    )
    use = use.model_copy(update={"confirmed_effects": (fact, fact)})
    assert op.propose(use, None).value == 2
    use = use.model_copy(update={"confirmed_effects": (fact.model_copy(update={"amount": 0}),)})
    with pytest.raises(NotTriggered):
        op.propose(use, None)


def test_return_waits_for_completion_then_keeps_two_independent_activations():
    use = _use()
    op = ReturnToField(mode="repeat")
    with pytest.raises(MissingFact):
        op.propose(use, None)
    use = use.model_copy(update={"skill_completion": "completed"})
    assert op.propose(use, None).value == 2
    step = ReturnToField(mode="inherit")
    assert (
        step.propose(use.model_copy(update={"response": "failed"}), None).field
        == "manual_per_attack_slot"
    )
    assert step.propose(use.model_copy(update={"response": "defense"}), None).field == "inherit_all"


def test_turn_reward_reads_only_this_turn():
    op = TurnReward(metric="turn_focus_count", layers=5)
    with pytest.raises(MissingFact):
        op.propose(_use(), None)
    use = _use().model_copy(update={"conditions": ActionFacts(turn_focus_count=2)})
    assert op.propose(use, None).value == 10
    use = use.model_copy(update={"conditions": ActionFacts(turn_focus_count=0)})
    with pytest.raises(NotTriggered):
        op.propose(use, None)


def test_applied_status_deduplication_is_per_fact_across_actions_and_batches():
    from app.battle_engine.compiler import compile_rules
    from app.data_pipeline.rocom.season_rules import infer
    from app.services.data_packages.archive import encode

    text = "使敌方获得冻结时，也会使其获得2层冻结。"
    branches, pending, _ = infer(text, "trait", {"冻结": ("effect_freeze", "elf")}, None)
    assert not pending
    program = compile_rules(
        encode(
            dict(
                format_version="battle-rules/1",
                season="T",
                version="status-facts",
                definitions=[
                    dict(
                        kind="trait",
                        id="snow",
                        name="加个雪球",
                        source="test",
                        elf_ids=["form"],
                        branches=branches,
                    )
                ],
            )
        )
    )
    use = _use().model_copy(update={"opponent_id": "enemy"})
    one = Fact(
        event_id="hit-one",
        turn=1,
        actor_id=use.actor_id,
        target_id="enemy",
        target_side="enemy",
        kind="effect_added",
        subject="effect_freeze",
        amount=1,
    )
    use = use.model_copy(update={"confirmed_effects": (one,)})
    first = plan(program, use)
    assert len(first.proposed) == 1
    applied = frozenset(d.key for d in first.proposed)
    retry = use.model_copy(update={"action_id": "new-record", "confirmed_effects": (one, one)})
    assert not plan(program, retry, applied).proposed
    two = one.model_copy(update={"event_id": "hit-two"})
    batch = retry.model_copy(update={"confirmed_effects": (one, two, two)})
    result = plan(program, batch, applied)
    assert len(result.proposed) == 1
    assert result.proposed[0].change.value == 2
    assert result.proposed[0].key not in applied


@pytest.mark.parametrize(
    "text,effects,hits,count,layers",
    [
        (
            "自己获得物攻+30%，3连击。",
            {"物攻": ("effect_physical_attack_up_layered", "elf")},
            3,
            1,
            3,
        ),
        (
            "敌方获得魔攻-20%，速度-20，2连击。",
            {
                "魔攻": ("effect_magic_attack_down_layered", "elf"),
                "速度": ("effect_speed_down_layered", "elf"),
            },
            2,
            2,
            2,
        ),
    ],
)
def test_multi_hit_status_skills_propose_each_segment(text, effects, hits, count, layers):
    from app.battle_engine.compiler import compile_rules
    from app.battle_engine.planner import plan_hits
    from app.data_pipeline.rocom.season_rules import infer
    from app.services.data_packages.archive import encode

    branches, pending, detected = infer(text, "skill", effects, "status")
    assert not pending and detected == hits
    program = compile_rules(
        encode(
            dict(
                format_version="battle-rules/1",
                season="T",
                version="multi-status",
                definitions=[
                    dict(
                        kind="skill",
                        id="attack",
                        name="多段状态",
                        source="test",
                        branches=branches,
                    )
                ],
            )
        )
    )
    use = _use().model_copy(update={"opponent_id": "enemy"})
    assert not plan(program, use).proposed
    sequence = plan_hits(program, use, hit_count=hits)
    assert len(sequence.hits) == hits
    all_changes = [d for segment in sequence.hits for d in segment.proposed]
    assert len(all_changes) == hits * count
    assert all(d.change.value == layers for d in all_changes)
    assert len({d.key for d in all_changes}) == hits * count
    applied = frozenset(d.key for d in all_changes)
    assert not any(
        segment.proposed
        for segment in plan_hits(program, use, hit_count=hits, applied=applied).hits
    )


def test_sunlight_growth_requires_confirmed_defeat_and_stays_with_original_skill():
    from app.battle_engine.growth import accepted_growth, effective_basis

    program = _attack("造成魔伤，每次击败敌方，本技能威力永久翻倍。")
    assert not program.rules.definitions[0].pending
    assert plan(program, _use()).decisions[0].status == "unknown"
    failure = _use().model_copy(update={"conditions": ActionFacts(opponent_defeated=False)})
    assert not plan(program, failure).proposed
    success = _use().model_copy(update={"conditions": ActionFacts(opponent_defeated=True)})
    result = plan(program, success)
    assert result.proposed[0].change.value == 60
    accepted = frozenset(d.key for d in result.proposed)
    records = accepted_growth(result, accepted)
    base = program.rules.definitions[0].provenance.basis
    assert effective_basis(success, "attack", base, records + records).power == 60
    assert effective_basis(success, "borrowed", base, records).power == 30
    assert not plan(program, success, accepted).proposed
    interrupted = success.model_copy(update={"skill_completion": "interrupted"})
    assert not plan(program, interrupted).proposed
    assert not accepted_growth(result, frozenset())


def test_wishing_well_requests_each_existing_mark_on_both_sides():
    program = _attack("造成魔伤，双方已有的印记层数+1。")
    assert not program.rules.definitions[0].pending
    result = plan(program, _use())
    assert {d.target for d in result.proposed} == {"side:self", "side:enemy"}
    assert {(d.change.field, d.change.value, d.change.unit) for d in result.proposed} == {
        ("marks", 1, "request_add_each"),
    }
    assert not plan(program, _use().model_copy(update={
        "skill_completion": "interrupted",
    })).proposed
