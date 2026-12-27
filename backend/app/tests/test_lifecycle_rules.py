"""生命周期的原技能归属、时点、未知事实与已确认人工口径。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.battle_engine.adjacent_passive import accepted_passive_growth, adjacent_bonus
from app.battle_engine.attack import preview_attack
from app.battle_engine.compiler import compile_rules
from app.battle_engine.cost import preview_cost
from app.battle_engine.growth import accepted_growth, effective_basis
from app.battle_engine.lifecycle import accepted_counters, overheal_steps, starfall_remaining
from app.battle_engine.mechanisms import LifecycleValue
from app.battle_engine.morph import matches_pool
from app.battle_engine.planner import plan
from app.battle_engine.schema import ActionFacts, History, Slot
from app.data_pipeline.rocom.season_rules import infer_choice
from app.services.data_packages.archive import encode
from app.tests.test_season_rules import _attack, _context
from app.tests.test_supplement_rules import candidate, use_with

GEAR = "造成物伤，每回合位置发生变化时，本技能威力永久+15。"
MACHINE = "若回合内自己携带的技能位置发生变化，该技能能耗永久-1。"


def movement(turn=1, **kwargs):
    return use_with(
        trigger="reaction", used_slot=None,
        history=History(battle_id="battle", turn=turn, complete=(), facts=()),
        reaction=dict(event_id="move", owner_id="self", kind="slot_moved",
                      subject="actor", skill_id="attack"), **kwargs,
    )


@pytest.mark.parametrize("trait", [False, True])
def test_movement_reward_once_per_original_skill_per_turn(trait):
    program = candidate(MACHINE if trait else GEAR, trait=trait)
    before = movement()
    first = plan(program, before)
    assert len(first.proposed) == 1
    key = first.proposed[0].key
    records = accepted_growth(first, frozenset([key]))
    assert records[0].skill_id == "attack"
    assert records[0].field == ("energy" if trait else "power")
    moved = before.model_copy(update={
        "action_id": "new-action",
        "slots": (before.slots[0].model_copy(update={"slot_id": "another-slot"}),),
        "reaction": before.reaction.model_copy(update={"event_id": "move-again"}),
    })
    assert plan(program, moved, frozenset([key])).decisions[0].status == "duplicate"
    assert len(plan(program, movement(2), frozenset([key])).proposed) == 1
    assert not plan(program, before.model_copy(update={"history": None})).proposed
    assert not plan(program, before.model_copy(update={"reaction": before.reaction.model_copy(
        update={"skill_id": None},
    )})).proposed


@pytest.mark.parametrize("uses,power", [(0, 30), (1, 60), (2, 90), (6, 210)])
def test_overexposure_counts_each_use_without_distinct_skill_deduplication(uses, power):
    program = candidate("造成魔伤，每使用过1个其他系别技能，本技能威力永久+30。", category="magic")
    use = use_with({"own_other_element_uses": uses})
    result = preview_attack(program, use, _context())
    assert result.explanation["rule_resolution_details"]["season_rules"]["power"] == power
    result_plan = plan(program, use)
    assert not accepted_growth(result_plan, frozenset(d.key for d in result_plan.proposed))
    assert preview_attack(program, use_with(), _context()).unknown_factors


@pytest.mark.parametrize("layers,remaining", [(0, 0), (1, 1), (2, 1), (5, 3), (99, 50)])
def test_starwatch_consumes_floor_half(layers, remaining):
    assert starfall_remaining(layers, half_consumption=True) == remaining
    assert starfall_remaining(layers, half_consumption=False) == 0


@pytest.mark.parametrize("previous,added,maximum,rewards", [
    (0, 3, 100, 0), (3, 3, 100, 1), (6, 19, 100, 4), (0, 5, 103, 0), (5, 1, 103, 1),
])
def test_overheal_accumulates_actual_hp_before_rounding(previous, added, maximum, rewards):
    assert overheal_steps(previous, added, maximum) == rewards


@pytest.mark.parametrize("count,reward,remainder", [(7, 0, 7), (8, 1, 0), (17, 2, 1)])
def test_anemometer_keeps_transmission_remainder(count, reward, remainder):
    program = candidate("携带的技能每累计传动8，自己获得1层风起印记。", trait=True)
    use = use_with({"unrewarded_transmission": count}, trigger="reaction", used_slot=None,
                   reaction=dict(event_id="history", owner_id="self", subject="actor",
                                 kind="history_updated"))
    result = plan(program, use)
    layers = [d.change.value for d in result.proposed if d.change.unit == "requested_layers"]
    assert layers == ([reward] if reward else [])
    updated = accepted_counters(result, frozenset(d.key for d in result.proposed))
    assert updated.values[0].value == remainder


def test_reset_only_after_confirmed_completed_action():
    program = candidate("造成物伤，每使用1次其他火系技能，威力永久+60，使用本技能后重置。")
    before = use_with({"other_fire_uses_since_reset": 2})
    assert not [d for d in plan(program, before).proposed if d.phase == "after_use"]
    completed = before.model_copy(update={"skill_completion": "completed"})
    result = plan(program, completed)
    assert accepted_counters(result, frozenset(d.key for d in result.proposed)).values[0].value == 0
    interrupted = before.model_copy(update={"skill_completion": "interrupted"})
    assert not [d for d in plan(program, interrupted).proposed if d.phase == "after_use"]


def test_conditional_charge_threshold_still_pays_once_and_waits_for_release():
    program = candidate("蓄力，自己获得双攻+80%和速度+30。任意方式蓄力2次后，本技能不再需要蓄力。",
                        category="status")
    # candidate 夹具已通过通用入口生成 charge@2，状态引用保持原有定义。
    use = use_with({"battle_charge_count": 1}, charge=dict(turn=1))
    assert [d.change.unit for d in plan(program, use).proposed] == ["charge_started"]
    assert preview_cost(program, use).cost == 5
    ready = use.model_copy(update={"charge": use.charge.model_copy(update={
        "turn": 2, "ready_skill_id": "attack", "started_turn": 1, "outcome": "success",
    })})
    assert preview_cost(program, ready).cost == 0
    bypass = use_with({"battle_charge_count": 2}, charge=dict(turn=3, outcome="success"))
    result = plan(program, bypass)
    assert result.proposed[0].change.field == "charge_history_threshold"
    assert result.proposed[0].change.unit == "charge_bypassed"
    assert preview_cost(program, bypass).cost == 5
    assert not plan(program, use_with(charge=dict(turn=1))).proposed


def test_original_skill_growth_is_not_transferred_to_replacement():
    program = candidate(GEAR)
    result = plan(program, movement())
    records = accepted_growth(result, frozenset(d.key for d in result.proposed))
    base = program.rules.definitions[0].provenance.basis
    assert effective_basis(movement(), "attack", base, records).power == 45
    assert effective_basis(movement(), "new-skill", base, records).power == 30


def test_lifecycle_numeric_coefficient_available_for_season_tuning():
    from app.services.rule_tuning_service import _parameters

    program = candidate(GEAR)
    values = _parameters(program.rules.definitions[0], {})
    assert any(p.field == "value" and p.value == 15 for p in values)


def test_gene_editing_replaces_basis_before_growth_and_external_cost():
    data = _attack("造成物伤。").rules.payload()
    trait = candidate("自己携带技能的基础能耗，变为上回合双方使用的技能能耗之和。",
                      trait=True).rules.payload()["definitions"][0]
    trait["id"] = "trait"
    data["definitions"].append(trait)
    program = compile_rules(encode(data))
    use = use_with({"previous_both_skill_cost_sum": 6},
                   conditions=dict(external_cost_delta=-2))
    assert preview_cost(program, use).cost == 6
    assert preview_cost(program, use).adjusted_cost == 4
    assert preview_cost(program, use_with()).cost is None


def test_duplicate_carried_skill_does_not_duplicate_turn_growth():
    program = candidate(GEAR)
    use = movement()
    use = use.model_copy(update={"slots": (
        use.slots[0], use.slots[0].model_copy(update={"slot_id": "copy"}),
    )})
    assert len(plan(program, use).proposed) == 1


def test_once_reward_uses_actual_slot_when_same_skill_is_carried_twice():
    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0]["branches"] = [dict(
        key="once", operation="lifecycle_value", revision=1, phase="after_use",
        target="source_slot", listen="used_slot", params=dict(
            field="power", unit="permanent_add", value=15, completed=True, once_scope="battle",
        ),
    )]
    program = compile_rules(encode(data))
    original = use_with().slots[0]
    use = use_with(
        slots=[original, original.model_copy(update={"slot_id": "copy"})], used_slot="copy",
        skill_completion="completed",
        history=History(battle_id="battle", turn=1, complete=(), facts=()),
    )
    first = plan(program, use)
    assert len(first.proposed) == 1 and first.proposed[0].source_slot == "copy"
    used_first_slot = use.model_copy(update={"used_slot": original.slot_id})
    assert not plan(program, used_first_slot, frozenset([first.proposed[0].key])).proposed


def with_passive(text):
    attack = _attack("造成物伤。").rules.payload()
    row = candidate(text, category="status").rules.payload()["definitions"][0]
    row["id"] = "support"
    attack["definitions"].append(row)
    program = compile_rules(encode(attack))
    slots = tuple(Slot(slot_id=f"s{i}", skill_id=skill, confirmed=True)
                  for i, skill in enumerate(("attack", "other1", "other2", "support")))
    return program, use_with(slots=slots, used_slot="s0", skill_completion="completed")


@pytest.mark.parametrize("text,field,base,delta", [
    ("主动：本技能被动永久额外-1能耗，被动：两侧技能能耗-1，传动1。", "energy", -1, -1),
    ("主动：本技能被动永久额外+20威力，被动：两侧技能威力+10，传动1。", "power", 10, 20),
])
def test_ring_adjacent_passive_growth_and_replacement_isolation(text, field, base, delta):
    program, use = with_passive(text)
    assert adjacent_bonus(program, use)[0][field] == base
    cast = use.model_copy(update={"used_slot": "s3"})
    result = plan(program, cast)
    records = accepted_passive_growth(result, frozenset(d.key for d in result.proposed))
    assert len(records) == 1 and records[0].skill_id == "support"
    assert adjacent_bonus(program, use, (*records, *records))[0][field] == base + delta
    if field == "power":
        value = preview_attack(program, use, _context(), passive_records=records)
        assert value.explanation["rule_resolution_details"]["season_rules"]["power"] == 60
    else:
        assert preview_cost(program, use, passive_records=records).cost == 0
    replaced = use.model_copy(update={"slots": (*use.slots[:3], use.slots[3].model_copy(
        update={"skill_id": "replacement"},
    ))})
    assert adjacent_bonus(program, replaced, records)[0][field] == 0
    missing = use.model_copy(update={"slots": use.slots[:3]})
    assert not adjacent_bonus(program, missing)[1]  # 未携带此被动时无需邻接事实。
    unknown = use.model_copy(update={"slots": (use.slots[0], use.slots[-1])})
    assert adjacent_bonus(program, unknown)[1]


@pytest.mark.parametrize("pool,category,element,allowed", [
    ("dragon_status", "status", "龙", True), ("dragon_status", "magic", "龙", False),
    ("water_attack", "physical", "水", True), ("water_attack", "magic", "火", False),
    ("dark_attack", "magic", "恶魔", True), ("poison_status", "status", "毒", True),
])
def test_extended_morph_pool_still_requires_manual_matching_identity(
    pool, category, element, allowed,
):
    assert matches_pool(pool, category, element) == allowed


def test_defense_reaction_requires_active_response_skill_identity():
    program = candidate("减伤80%，应对攻击：期间自己每受到1次攻击伤害，获得双攻+40%。",
                        category="defense")
    kwargs = dict(trigger="reaction", used_slot=None,
                  reaction=dict(event_id="hit", owner_id="self", kind="damage_received",
                                subject="actor", amount=5))
    assert not plan(program, use_with({"incoming_target_responding": 1}, **kwargs)).proposed
    kwargs["reaction"]["response_skill_id"] = "another"
    assert not plan(program, use_with({"incoming_target_responding": 1}, **kwargs)).proposed
    kwargs["reaction"]["response_skill_id"] = "attack"
    result = plan(program, use_with({"incoming_target_responding": 1}, **kwargs))
    assert result.proposed[0].change.value == 40


def test_burst_fact_reuses_existing_snapshot_and_rejects_conflict():
    program = candidate("攻击技能获得迸发：敌方获得全技能能耗+1。", trait=True)
    use = use_with(conditions=dict(burst_active=True, attack_skill=True),
                   skill_completion="completed")
    assert plan(program, use).proposed[0].change.value == 1
    assert not plan(program, use.model_copy(update={"conditions": ActionFacts(
        burst_active=False, attack_skill=True,
    )})).proposed
    with pytest.raises(ValidationError, match="矛盾"):
        use_with({"burst_active": 0}, conditions=dict(burst_active=True))


def test_sonic_choice_replaces_temporary_reward_instead_of_double_grant():
    choice = infer_choice(("自己获得全技能威力+20，选择：本次能耗-1或"
                           "应对防御时改为全技能威力永久+20。"),
                          {}, "status")
    data = _attack("造成物伤。").rules.payload()
    data["definitions"][0].update({k: choice[k] for k in ("branches", "pending", "choices")})
    program = compile_rules(encode(data))
    for option, response, unit in (
        ("option_1", "defense", "ordinary_flat_add"),
        ("option_2", "defense", "ordinary_permanent_flat_add"),
        ("option_2", "failed", "ordinary_flat_add"),
    ):
        result = plan(program, use_with(
            response=response, choices=[dict(choice_id="choice_1", option_id=option)],
            skill_completion="completed",
        ))
        rewards = [d for d in result.proposed if d.phase == "after_use"]
        assert len(rewards) == 1 and rewards[0].change.unit == unit


def test_old_sealed_candidate_fingerprint_unchanged():
    path = Path(__file__).parents[3] / "data/rocom/cleaned/season-rules/S5/analysis.50.json"
    if not path.exists():
        pytest.skip("本机封存候选未随仓库分发")
    program = compile_rules(path.read_bytes())
    assert program.fingerprint == "d4ee3d2df346227b2713796a9567ff5c6ac214e1d52833be4839388c390432d7"


@pytest.mark.parametrize("params", [
    dict(field="energy", unit="original_skill_permanent_reduce", value=1),
    dict(field="x", unit="consume_history_counter", metric="battle_energy_spent", value=1),
    dict(field="power", unit="current_add", moved_skill_only=True),
])
def test_invalid_lifecycle_contracts_rejected(params):
    with pytest.raises(ValidationError):
        LifecycleValue(**params)
