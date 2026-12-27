"""门槛只领一次、两侧强化归属与巧变生命周期，全部使用隔离输入。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.battle_engine.compiler import compile_rules
from app.battle_engine.conditions import MissingFact
from app.battle_engine.growth import accepted_growth, effective_basis
from app.battle_engine.morph import confirm_morph, restore_after_morph_use
from app.battle_engine.planner import plan
from app.battle_engine.replay import _summary, record_preview
from app.battle_engine.schema import Fact, History, Slot
from app.data_pipeline.rocom.season_supplement import MILESTONES
from app.services.data_packages.archive import encode
from app.tests.test_lethal_traits import COCOON, PHOENIX, incoming
from app.tests.test_supplement_rules import candidate, use_with

LINK = "使用后两侧技能的威力永久+20，应对防御：变为威力永久+30。"
SAVE = "减伤80%，应对攻击：两侧技能能耗永久-1。"


def ring_use(**kwargs):
    data = dict(skill_completion="completed", response="failed", slots=(
        Slot(slot_id="one", skill_id="attack", power=30, confirmed=True),
        Slot(slot_id="two", skill_id="left", power=20, energy=0, confirmed=True),
        Slot(slot_id="three", skill_id="other", power=10, energy=1, confirmed=True),
        Slot(slot_id="four", skill_id="right", power=40, energy=2, confirmed=True),
    ))
    data.update(kwargs)
    return use_with(**data)


@pytest.mark.parametrize("text,info", MILESTONES.items())
def test_milestone_is_once_per_battle_actor_and_skill_across_slots_and_results(text, info):
    metric, threshold, field, amount, _ = info
    program = candidate(text)
    use = use_with({metric: threshold - 1}, trigger="reaction", used_slot=None,
                   reaction=dict(event_id="history1", owner_id="self", subject="actor",
                                 kind="history_updated"))
    assert not plan(program, use).proposed
    use = use_with({metric: threshold}, trigger="reaction", used_slot=None,
                   reaction=use.reaction.model_dump())
    result = plan(program, use)
    assert len(result.proposed) == 1
    decision = result.proposed[0]
    keys = frozenset([decision.key])
    records = accepted_growth(result, keys)
    assert len(records) == 1 and records[0].value == amount
    later = use.model_copy(update={
        "action_id": "other-action", "use_index": 9,
        "reaction": use.reaction.model_copy(update={"event_id": "history2"}),
        "slots": (use.slots[0].model_copy(update={"slot_id": "new-position"}),),
    })
    assert plan(program, later, keys).decisions[0].status == "duplicate"
    basis = program.rules.definitions[0].provenance.basis
    grown = effective_basis(use, "attack", basis, records + records)
    base = getattr(basis, field)
    assert getattr(grown, field) == (max(0, base - amount) if field == "energy" else base + amount)
    assert plan(program, later.model_copy(update={"battle_id": "next-battle"}), keys).proposed
    assert plan(program, later.model_copy(update={"actor_id": "another-actor"}), keys).proposed
    assert not plan(program, use.model_copy(update={"rule_facts": None})).proposed
    assert not plan(program, use.model_copy(update={
        "reaction": use.reaction.model_copy(update={"subject": "opponent"}),
    })).proposed


@pytest.mark.parametrize("response,amount", [("failed", 20), ("attack", 20), ("defense", 30)])
def test_adjacent_growth_wraps_and_is_owned_by_original_neighbor_skills(response, amount):
    use = ring_use(response=response)
    result = plan(candidate(LINK), use)
    decision = result.proposed[0]
    assert decision.change.related_slots == ("four", "two")
    records = accepted_growth(result, frozenset([decision.key]))
    assert {(r.skill_id, r.field, r.value) for r in records} == {
        ("left", "power", amount), ("right", "power", amount),
    }
    assert len({r.key for r in records}) == 2
    assert not accepted_growth(result, frozenset())
    basis = candidate("造成物伤。").rules.definitions[0].provenance.basis
    assert effective_basis(use, "borrowed", basis, records) == basis
    assert effective_basis(use, "left", basis, records).power == basis.power + amount


def test_adjacent_discount_completion_missing_response_and_partial_slots():
    program, use = candidate(SAVE, category="defense"), ring_use(response="attack")
    result = plan(program, use)
    records = accepted_growth(result, frozenset(d.key for d in result.proposed))
    assert {r.skill_id for r in records} == {"left", "right"}
    assert all(r.mode == "reduce" for r in records)
    for update in (dict(skill_completion="interrupted"), dict(skill_completion=None),
                   dict(response="failed"), dict(response=None), dict(slots=use.slots[:3])):
        assert not plan(program, use.model_copy(update=update)).proposed
    assert not plan(candidate(LINK), ring_use(response=None)).proposed
    unconfirmed = (use.slots[0], use.slots[1].model_copy(update={"confirmed": False}),
                   *use.slots[2:])
    assert not plan(program, use.model_copy(update={"slots": unconfirmed})).proposed


@pytest.mark.parametrize("text", [COCOON, PHOENIX])
def test_blood_guard_precedes_trait_and_unknown_priority_never_consumes(text):
    program = candidate(text, trait=True)
    assert {b.branch.revision for b in program.branches} == {2}
    for active, status in ((True, "skipped"), (None, "unknown")):
        result = plan(program, incoming(blood_guard_active=active))
        assert all(d.status == status for d in result.decisions)
        assert not result.proposed
    with pytest.raises(ValidationError, match="血气优先"):
        incoming(blood_guard_active=True, cute_added=1, cute_source_event_id="hit1")


def test_previous_lethal_capability_and_saved_summary_remain_compatible():
    raw = candidate(PHOENIX, trait=True).rules.payload()
    for branch in raw["definitions"][0]["branches"]:
        branch["revision"] = 1
    use = incoming(blood_guard_active=None)
    result, record = record_preview(compile_rules(encode(raw)), use)
    assert len(result.proposed) == 2
    assert record.decision_digest == _summary(result)
    # 直接载入已封存 .49 验收，证明新可选字段没有改变旧版求值。
    path = Path(__file__).parents[3] / "data/rocom/cleaned/season-rules/S5/analysis.49.json"
    if path.exists():
        assert compile_rules(path.read_bytes()).rules.version == "analysis.49"


def test_cute_power_only_after_actual_added_layer_and_three_hits_kept(monkeypatch):
    from app.tests import test_supplement_rules

    known = test_supplement_rules.effects()
    known["萌化"] = ("effect_cute_regression", "elf")
    monkeypatch.setattr(test_supplement_rules, "effects", lambda: known)
    program = candidate("造成魔伤，3连击。自己获得萌化：全技能威力永久+10。")
    assert program.rules.definitions[0].provenance.basis.hits == 3
    use = use_with(history=History(battle_id="battle", turn=1, complete=(), facts=()))
    assert not any(d.change.unit == "requested_layers" and "permanent_power" in d.change.field
                   for d in plan(program, use).proposed)
    fact = Fact(event_id="cute", turn=1, actor_id="self", target_id="self",
                kind="effect_added", subject="effect_cute_regression", amount=1)
    result = plan(program, use.model_copy(update={"confirmed_effects": (fact,)}))
    assert any(d.change.field == "effect_skill_permanent_power" and d.change.value == 1
               for d in result.proposed)


@pytest.mark.parametrize("response,field", [("defense", "all"), ("attack", "used:enemy-skill")])
def test_zero_degree_response_selects_scope_without_needing_skill_identity_for_all(response, field):
    text = "本回合敌方使用的技能能耗+3，应对防御：改为全技能能耗+3。"
    use = use_with(response=response, opponent_action=(None if response == "defense" else dict(
        action_id="enemy-action", skill_id="enemy-skill", category="physical", confirmed=True,
        energy_paid=2,
    )))
    result = plan(candidate(text, category="status"), use)
    assert result.proposed[0].change.field == field
    assert result.proposed[0].change.unit == "cost_add_for_1_turns"
    assert not plan(candidate(text, category="status"), use_with(response=None)).proposed


def test_ice_sky_surcharge_keeps_identity_and_switch_lifetime():
    program = candidate("减伤80%，应对攻击：被应对技能能耗+3。", category="defense")
    assert not plan(program, use_with(response="attack")).proposed
    use = use_with(response="attack", opponent_action=dict(
        action_id="enemy-action", skill_id="enemy-skill", category="magic", confirmed=True,
        energy_paid=2,
    ))
    change = plan(program, use).proposed[0].change
    assert (change.field, change.value, change.unit) == (
        "enemy-skill", 3, "skill_cost_add_until_switch",
    )


def morph_program():
    raw = candidate("造成魔法伤害，巧变：魔攻技能。", category="magic").rules.payload()
    result = candidate("造成魔伤。", category="magic").rules.payload()["definitions"][0]
    result.update(id="random-magic", branches=[])
    result["provenance"]["basis"].update(power=80, energy=2)
    raw["definitions"].append(result)
    return compile_rules(encode(raw))


def test_morph_uses_manual_identity_and_no_original_runtime_growth_and_restores_after_use():
    program = morph_program()
    use = use_with(skill_completion="completed", slots=(Slot(
        slot_id="one", skill_id="attack", power=300, energy=0,
        power_is_runtime=True, energy_is_runtime=True, confirmed=True,
    ),))
    decision = plan(program, use).proposed[0]
    after, record = confirm_morph(program, use, decision, "random-magic")
    assert after.slots[0].power == 80 and after.slots[0].energy == 2
    assert not after.slots[0].power_is_runtime
    assert use.slots[0].power == 300
    for trigger in ("exit", "entry"):
        switched = after.model_copy(update={"trigger": trigger, "used_slot": None,
                                            "skill_completion": None})
        assert restore_after_morph_use(record, switched) == switched
    with pytest.raises(MissingFact, match="原行动"):
        restore_after_morph_use(record, after)
    pending = after.model_copy(update={"action_id": "new-use", "skill_completion": "unknown"})
    with pytest.raises(MissingFact, match="尚未确认成功使用"):
        restore_after_morph_use(record, pending)
    restored = restore_after_morph_use(record, after.model_copy(update={"action_id": "new-use"}))
    assert restored.slots == use.slots
    with pytest.raises(MissingFact):
        confirm_morph(program, use, decision, "unseen-skill")
    with pytest.raises(ValueError, match="不匹配"):
        restore_after_morph_use(record, after.model_copy(update={"actor_id": "other"}))


def test_star_companion_converts_before_attack_and_status_does_not_trigger():
    program = candidate("攻击时，将敌方所有印记变为相同层数的星陨印记。", trait=True)
    for category, expected in (("physical", True), ("magic", True), ("status", False)):
        result = plan(program, use_with(conditions=dict(
            skill_category=category, attack_skill=category in ("physical", "magic"),
        )))
        assert bool(result.proposed) == expected
        if expected:
            assert result.proposed[0].phase == "on_use"


def test_new_capability_requires_correct_listeners_and_numeric_tuning():
    from app.services.rule_tuning_service import _parameters

    for text in (LINK, *MILESTONES):
        program = candidate(text)
        assert any(p.field == "amount" for p in _parameters(program.rules.definitions[0], {}))
        raw = program.rules.payload()
        raw["definitions"][0]["branches"][0]["listen"] = "actor"
        with pytest.raises(ValueError):
            compile_rules(encode(raw))


@pytest.mark.parametrize("text,field,value", [
    ("敌方精灵离场后，更换入场的精灵失去3能量。", "energy", 3),
    ("敌方精灵离场后，更换入场的精灵获得5层中毒。", "effect_poison", 5),
])
def test_replacement_traits_only_affect_confirmed_new_opponent(text, field, value):
    program = candidate(text, trait=True)
    assert not plan(program, use_with(trigger="opponent_exit", used_slot=None)).decisions
    fact = dict(event_id="entry1", owner_id="self", subject="opponent", subject_id="enemy",
                kind="opponent_replaced")
    use = use_with(trigger="reaction", used_slot=None, reaction=fact)
    result = plan(program, use)
    assert len(result.proposed) == 1
    decision = result.proposed[0]
    assert (decision.target, decision.change.field, decision.change.value) == (
        "enemy", field, value,
    )
    assert plan(program, use.model_copy(update={"action_id": "retry"}),
                frozenset([decision.key])).decisions[0].status == "duplicate"
    for update in (dict(subject_id="outgoing"), dict(subject_id=None), dict(subject="actor")):
        with pytest.raises(ValidationError):
            use_with(trigger="reaction", used_slot=None, reaction={**fact, **update})


def test_turn_match_buff_uses_known_count_and_protected_permanent_percent():
    text = ("本回合与敌方使用的技能在系别/类型/能耗上每有1项相同，"
            "回合结束时获得物攻和物防永久+10%。")
    program = candidate(text, trait=True)
    for count in (1, 2, 3):
        result = plan(program, use_with({"turn_match_count": count},
                                       trigger="turn_end", used_slot=None))
        assert [(d.change.field, d.change.value, d.change.unit) for d in result.proposed] == [
            (field, count * 10, "protected_permanent_percent_add")
            for field in ("physical_attack", "physical_defense")
        ]
    assert not plan(program, use_with({"turn_match_count": 0},
                                     trigger="turn_end", used_slot=None)).proposed
    assert not plan(program, use_with(trigger="turn_end", used_slot=None)).proposed
    with pytest.raises(ValidationError, match="最多三项"):
        use_with({"turn_match_count": 4})
