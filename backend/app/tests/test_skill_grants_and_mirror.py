"""特性授予、动态选择、镜像、空槽复制与自伤目标的隔离回归。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.battle_engine.attack import preview_attack
from app.battle_engine.buff_mirror import confirm_mirror
from app.battle_engine.choices import available_choices
from app.battle_engine.compiler import compile_rules
from app.battle_engine.cost import preview_cost
from app.battle_engine.entry_skill_copy import confirm_entry_copy
from app.battle_engine.morph import confirm_morph, restore_after_morph_use
from app.battle_engine.planner import plan, plan_hits
from app.battle_engine.replay import _summary, record_preview
from app.battle_engine.schema import Slot, Use
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.data_pipeline.rocom.season_rules import infer
from app.services.data_packages.archive import digest, encode
from app.services.rule_tuning_service import _parameters
from app.tests import test_core_default_skill as core
from app.tests.test_season_rules import _context
from app.tests.test_supplement_rules import effects, use_with

session_factory = core.session_factory

HAT = "在场时，场上双方携带的技能获得巧变：同系别技能。"
WING = "携带的翼系攻击技能获得选择：能耗+1，攻击时吸血100%。"
FOCUS = "自己的聚能获得选择：偷取敌方3能量。"
MIRROR = "入场时，复制敌方的增益。在场时，若敌方获得增益自己也会获得。"
COPY = "入场时自己未携带的技能位置会变为敌方最近使用过的技能，且能耗-2。"
CALAMITY = "对自己造成物伤，应对状态：改为对敌方造成物伤，且本次技能威力+120。"
SONG = "自己携带的「虫鸣」技能威力+20，己方精灵携带的虫系技能获得巧变：虫鸣。"
ENTRY = dict(entry_turn=1, entry_event_id="entry1", entry_reason="switch", elapsed_turns=0)


def program(text=HAT, *, element="fire", category="physical", native=False):
    branches, pending, _ = infer(text, "trait", effects(), None)
    for b in branches:
        if b["operation"] == "skill_grant" and b["params"]["kind"] == "bug_song_morph":
            b["params"]["replacement_id"] = "new"
    skill_branches, _, hits = infer(
        "造成魔法伤害，巧变：魔攻技能。" if native else
        "造成魔伤。" if category == "magic" else "造成物伤。",
        "skill", effects(), category,
    )
    basis = dict(category=category, element=element, power=30, energy=2, hits=hits, reduction=None)
    definitions = [dict(kind="trait", id="trait", name="授予特性", source="test", elf_ids=["form"],
                        branches=branches, pending=pending),
                   dict(kind="skill", id="attack", name="原招", source="test",
                        branches=skill_branches, provenance=dict(
                            source_key="old", description="原招", basis=basis)),
                   dict(kind="skill", id="new", name="新招", source="test", provenance=dict(
                       source_key="new", description="新招", basis={**basis, "power": 80})),
                   dict(kind="skill", id="wrong", name="其他系", source="test", provenance=dict(
                       source_key="wrong", description="其他系",
                       basis={**basis, "element": "water"})),
                   dict(kind="skill", id=DEFAULT_COMMON_SKILL_ID, name="聚能", source="test",
                        branches=[dict(key="gain", operation="energy_gain", revision=1,
                                       phase="on_use", target="actor", params=dict(amount=5))])]
    if category not in ("physical", "magic"):
        for d in definitions[1:4]:
            d["pending"] = ["测试非攻击技能"]
    return compile_rules(encode(dict(format_version="battle-rules/1", season="T", version="grant.1",
                                     definitions=definitions)))


def selected(p, use, option="enhanced"):
    return Use.model_validate({
        **use.model_dump(), "choices": [dict(choice_id=c.id, option_id=option)
                                       for c in available_choices(p, use)],
    })


def external(p, *, active=True, side="enemy", owner="enemy", **updates):
    definition = next(d for d in p.rules.definitions if d.id == "trait")
    return dict(battle_id="battle", owner_id=owner, form_id="form", side=side,
                trait_id="trait", entry_event_id="source-entry", active=active,
                definition_digest=digest(encode(definition.model_dump(mode="json"))), **updates)


def test_hat_manual_same_element_and_morphed_skill_restores_without_retrigger():
    p = program()
    use = use_with(skill_completion="completed", conditions=dict(entry=ENTRY), slots=(Slot(
        slot_id="one", skill_id="attack", power=500, power_is_runtime=True, confirmed=True,
    ),))
    decision = plan(p, use).proposed[0]
    assert decision.change.field == "element:fire"
    with pytest.raises(ValueError, match="不符合"):
        confirm_morph(p, use, decision, "wrong")
    after, record = confirm_morph(p, use, decision, "new")
    assert after.slots[0].power == 80 and not after.slots[0].power_is_runtime
    assert after.morphed_slots == ("one",)
    later = after.model_copy(update={"action_id": "later"})
    assert not plan(p, later).proposed
    assert restore_after_morph_use(record, later).slots == use.slots
    assert not restore_after_morph_use(record, later).morphed_slots
    assert plan(p, use, frozenset([decision.key])).decisions[0].status == "duplicate"


@pytest.mark.parametrize("completion,works", [("completed", True), ("unknown", False),
                                               ("interrupted", False)])
def test_granted_morph_waits_for_whole_skill_completion(completion, works):
    result = plan(program(), use_with(skill_completion=completion))
    assert bool(result.proposed) is works


def test_original_morph_range_wins_over_trait_grant():
    p = program(native=True, category="magic")
    use = use_with(skill_completion="completed")
    proposed = plan(p, use).proposed
    assert len(proposed) == 1 and proposed[0].change.field == "magic"
    _, rec = confirm_morph(p, use, proposed[0], "wrong")
    assert rec.replacement_skill_id == "wrong"


@pytest.mark.parametrize("active,works", [(True, True), (False, False)])
def test_enemy_hat_applies_only_while_confirmed_active(active, works):
    p = program()
    use = use_with(form_id="other", skill_completion="completed",
                   grant_sources=[external(p, active=active)])
    assert bool(plan(p, use).proposed) is works


def test_external_source_rejects_other_rules_and_wrong_side():
    p = program()
    source = external(p)
    source["definition_digest"] = "0" * 64
    with pytest.raises(ValueError, match="摘要"):
        plan(p, use_with(form_id="other", grant_sources=[source]))
    with pytest.raises(ValidationError, match="阵营"):
        use_with(form_id="other", grant_sources=[external(p, side="self")])
    source = external(p)
    source["battle_id"] = "elsewhere"
    with pytest.raises(ValidationError, match="跨对局"):
        use_with(grant_sources=[source])


def test_known_enemy_hat_without_source_does_not_silently_omit_grant():
    p = program()
    use = use_with(form_id="other", conditions=dict(opponent_form_id="form"))
    assert plan(p, use).choice_blocked
    assert preview_cost(p, use).cost is None


def test_different_granted_morph_pools_are_explicit_conflict():
    data = program(SONG, element="bug", category="magic").rules.payload()
    hat = program().rules.payload()["definitions"][0]
    hat.update(id="hat", elf_ids=["hat-form"])
    data["definitions"].append(hat)
    p = compile_rules(encode(data))
    use = use_with(skill_completion="completed", grant_sources=[dict(
        battle_id="battle", owner_id="enemy", form_id="hat-form", side="enemy", trait_id="hat",
        entry_event_id="hat-entry", active=True,
        definition_digest=digest(encode(p.rules.definitions[-1].model_dump(mode="json"))),
    )])
    result = plan(p, use)
    assert len([d for d in result.decisions if d.status == "conflict"]) == 2
    assert not any(d.change and d.change.unit == "request_random_skill_morph"
                   for d in result.proposed)


def test_bug_song_direction_and_explicit_source_lifetime():
    p = program(SONG, element="bug", category="magic")
    use = use_with(form_id="ally-form", skill_completion="completed", grant_sources=[
        external(p, owner="ally", side="self"),
    ])
    decision = next(d for d in plan(p, use).proposed
                    if d.change.unit == "request_random_skill_morph")
    assert decision.change.field == "skill:new"
    after, _ = confirm_morph(p, use, decision, "new")
    assert after.slots[0].skill_id == "new"
    assert not plan(p, use.model_copy(update={"grant_sources": ()})).proposed
    assert p.rules.definitions[0].pending  # 未猜来源离场后的授予期限。


def test_identical_hat_grants_do_not_morph_twice():
    p = program()
    use = use_with(skill_completion="completed", grant_sources=[external(p)])
    assert len(plan(p, use).proposed) == 1


def test_missing_skill_basis_blocks_granted_pool_instead_of_guessing():
    p = program()
    use = use_with(slots=(Slot(slot_id="one", skill_id="unknown", confirmed=True),))
    assert plan(p, use).choice_blocked


@pytest.mark.parametrize("category,element,available", [
    ("physical", "wing", True), ("magic", "wing", True),
    ("status", "wing", False), ("physical", "fire", False),
])
def test_wing_choice_only_applies_to_wing_attacks(category, element, available):
    p = program(WING, category=category, element=element)
    assert bool(available_choices(p, use_with())) is available


def test_wing_choice_cost_and_independent_per_hit_healing():
    p = program(WING, element="wing")
    use = use_with(skill_completion="completed", conditions=dict(external_cost_delta=0))
    assert plan(p, use).choice_blocked
    enhanced = selected(p, use)
    assert preview_cost(p, enhanced).cost == 3
    assert preview_cost(p, selected(p, use, "normal")).cost == 2
    sequence = plan_hits(p, enhanced, 2)
    assert len(sequence.hits) == 2
    assert sequence.hits[0].decisions[0].key != sequence.hits[1].decisions[0].key
    hit = enhanced.model_copy(update={"hit_index": 1, "hit_count": 2,
                                       "hit_result": "connected", "hit_damage": 7})
    heal = next(d for d in plan(p, hit).proposed if d.phase == "after_hit")
    assert heal.change.value == 7
    result = preview_attack(p, hit, _context())
    assert result.secondary_events[-1]["actual_healing"] == 7
    assert not plan_hits(p, enhanced, 2, hit_results=("blocked", "missed")).hits[0].proposed
    with pytest.raises(ValueError, match="不属于"):
        bad = enhanced.model_dump()
        bad["choices"][0]["option_id"] = "fake"
        plan(p, Use.model_validate(bad))


def test_focus_choice_replaces_original_gain_and_steals_independent_amount():
    p = program(FOCUS)
    use = use_with(slots=(Slot(slot_id="one", skill_id=DEFAULT_COMMON_SKILL_ID, confirmed=True),),
                   skill_completion="completed", opponent_energy=1)
    enhanced = selected(p, use)
    changes = [d.change for d in plan(p, enhanced).proposed]
    assert [(c.value, c.unit) for c in changes] == [(3, "requested_gain"), (1, "actual_loss")]
    assert [d.change.value for d in plan(p, selected(p, use, "normal")).proposed] == [5]
    assert not plan(p, enhanced.model_copy(update={"skill_completion": "interrupted"})).proposed
    result = plan(p, enhanced.model_copy(update={"opponent_energy": None}))
    assert any(d.status == "unknown" for d in result.decisions)
    assert all(d.change.value != 5 for d in result.proposed)


def buff_use(**updates):
    fact = dict(event_id="buff1", target_id="enemy", effect_id="effect_physical_attack_up_layered",
                layers=2, category="ordinary_buff", mirrored=False, remaining_turns=3)
    fact.update(updates)
    return use_with(trigger="reaction", used_slot=None, buff_gain=fact,
                   reaction=dict(event_id="buff1", owner_id="self", kind="ordinary_buff_gained",
                                 subject="opponent", subject_id="enemy"))


@pytest.mark.parametrize("updates,works", [({}, True), ({"layers": 0}, False),
                                         ({"category": "protected_buff"}, False),
                                         ({"mirrored": True}, False)])
def test_mirror_only_new_ordinary_nonrecursive_buffs(updates, works):
    p = program(MIRROR)
    use = buff_use(**updates)
    result = plan(p, use)
    assert bool(result.proposed) is works
    if works:
        decision = result.proposed[0]
        record = confirm_mirror(p, use, decision)
        assert record.ordinary and record.mirrored and record.source.remaining_turns == 3
        assert record.source.layers == 2
        later = use.model_copy(update={"action_id": "retry", "use_index": 7})
        assert plan(p, later, frozenset([decision.key])).decisions[0].status == "duplicate"


def test_mirror_rejects_wrong_target_and_requires_gain_fact():
    p = program(MIRROR)
    use = buff_use()
    raw = use.model_dump()
    raw["buff_gain"]["target_id"] = "other"
    with pytest.raises(ValidationError, match="实际新增"):
        Use.model_validate(raw)
    assert not plan(p, use.model_copy(update={"buff_gain": None})).proposed


def test_mirror_matches_formal_actual_delta_without_recursion(session_factory):
    """双边衡量只复制本次普通增益实际新增量，不复制特性增益或再次镜像。"""
    from app.models.static import EffectDefinition
    from app.services.modifier_transfer import MIRROR as FORMAL_MIRROR
    from app.tests.test_core_default_skill import _review_battle
    from app.tests.test_group_skills import _apply, _layers

    candidate = program(MIRROR)
    with session_factory() as db:
        _, service, _, _ = _review_battle(db, FORMAL_MIRROR, FORMAL_MIRROR)
        db.add(EffectDefinition(
            effect_id="effect_trait_test", effect_name="受保护特性增益", category="stat_modifier",
            polarity="positive", display_group="stat_modifier_layered",
            owner_scope="elf", target_scope="single_elf",
            attach_target_type="elf", stack_rule="add_layers", special_rule_id="trait_buff",
        ))
        db.commit()
        for count in (2, 3):
            key = "effect_dual_attack_up_layered"
            before = _layers(db, "self", key)
            _apply(db, service, "enemy", key, count)
            use = buff_use(effect_id=key, layers=count)
            record = confirm_mirror(candidate, use, plan(candidate, use).proposed[0])
            assert _layers(db, "self", key) - before == record.source.layers
            assert _layers(db, "enemy", key) == _layers(db, "self", key)
        _apply(db, service, "enemy", "effect_trait_test", 2)
        assert _layers(db, "enemy", "effect_trait_test") == 2
        assert _layers(db, "self", "effect_trait_test") == 0


def entry_copy_use(**updates):
    data = dict(trigger="entry", used_slot=None, conditions=dict(entry=ENTRY),
                history=dict(battle_id="battle", turn=2, complete=["skill_used"], facts=[dict(
                    event_id="enemy-last", turn=1, actor_id="enemy", kind="skill_used",
                    subject="new", amount=1)]),
                slots=(Slot(slot_id="one", skill_id="attack", confirmed=True),),
                entry_skill_copy=dict(battle_id="battle", actor_id="self", opponent_id="enemy",
                                      entry_event_id="entry1",
                                      empty_slot_ids=["two", "three", "four"],
                                      slot_order=["two", "one", "three", "four"],
                                      last_event_id="enemy-last", last_skill_id="new", turn=1))
    data.update(updates)
    return use_with(**data)


def test_entry_copy_fills_explicit_empty_slots_and_keeps_observed_order():
    p = program(COPY)
    use = entry_copy_use()
    decision = plan(p, use).proposed[0]
    after, records = confirm_entry_copy(p, use, decision)
    assert [s.slot_id for s in after.slots] == ["two", "one", "three", "four"]
    assert len(records) == 3 and len(use.slots) == 1
    action = after.model_copy(update={"trigger": "skill", "used_slot": "two",
                                      "action_id": "new-act"})
    assert preview_cost(p, action, entry_records=records + records).cost == 0
    assert preview_cost(p, action).cost == 2
    original = action.model_copy(update={"used_slot": "one"})
    assert preview_cost(p, original, entry_records=records).cost == 2
    wrong_actor = action.model_copy(update={"actor_id": "other"})
    with pytest.raises(ValueError, match="不属于"):
        preview_cost(p, wrong_actor, entry_records=records)
    changed = action.model_copy(update={"slots": tuple(
        s.model_copy(update={"skill_id": "wrong"}) if s.slot_id == "two" else s
        for s in action.slots
    )})
    assert preview_cost(p, changed, entry_records=records).cost is None
    retry = use.model_copy(update={"action_id": "retry", "use_index": 5})
    assert plan(p, retry, frozenset([decision.key])).decisions[0].status == "duplicate"


@pytest.mark.parametrize("invalid", ["overlap", "incomplete", "event", "skill", "entry", "order"])
def test_entry_copy_never_treats_unknown_or_unrelated_slots_as_empty(invalid):
    raw = entry_copy_use().model_dump()
    if invalid == "overlap":
        raw["entry_skill_copy"]["empty_slot_ids"] = ["one", "three", "four"]
    elif invalid == "incomplete":
        raw["history"]["complete"] = []
    elif invalid == "order":
        raw["entry_skill_copy"]["slot_order"] = ["one"] * 4
    else:
        key = {"event": "last_event_id", "skill": "last_skill_id",
               "entry": "entry_event_id"}[invalid]
        raw["entry_skill_copy"][key] = "wrong"
    with pytest.raises(ValidationError):
        Use.model_validate(raw)


def calamity_program():
    data = program().rules.payload()
    data["definitions"] = [d for d in data["definitions"] if d["id"] == "attack"]
    branches, pending, hits = infer(CALAMITY, "skill", effects(), "physical")
    data["definitions"][0].update(branches=branches, pending=pending)
    data["definitions"][0]["provenance"]["basis"].update(power=60, hits=hits)
    return compile_rules(encode(data))


@pytest.mark.parametrize("response,power,target", [("failed", 60, "self"),
                                                  ("attack", 60, "self"),
                                                  ("status", 180, "enemy")])
def test_calamity_uses_actual_target_context(response, power, target):
    p = calamity_program()
    use = use_with(response=response, skill_completion="completed")
    wrong = preview_attack(p, use, _context())
    assert wrong.damage_value is None and "target_damage_context" in wrong.missing_parts
    context = _context(attacker_elf_id="self", attacker_side="self", defender_elf_id=target,
                       defender_side="self" if target == "self" else "enemy",
                       rule_resolution_details={"self_target_defense_frozen": True})
    result = preview_attack(p, use, context)
    assert result.damage_value is not None
    assert result.explanation["rule_resolution_details"]["season_rules"]["power"] == power
    if target == "self":
        no_snapshot = context.model_copy(update={"rule_resolution_details": {}})
        assert "self_target_defense_snapshot" in preview_attack(p, use, no_snapshot).missing_parts


def test_calamity_unknown_response_stops_and_numeric_parameters_are_tunable():
    result = preview_attack(calamity_program(), use_with(), _context())
    assert "attack_target" in result.missing_parts
    for text, fields in [(WING, {"cost_add", "lifesteal_percent"}),
                         (FOCUS, {"steal_amount"}), (COPY, {"discount"})]:
        assert fields <= {p.field for p in _parameters(program(text).rules.definitions[0], {})}


def test_old_sealed_package_fingerprint_unchanged_and_new_fact_digest_is_not_dropped():
    path = Path(__file__).parents[3] / "data/rocom/cleaned/season-rules/S5/analysis.57.json"
    if path.exists():
        assert compile_rules(path.read_bytes()).fingerprint == (
            "b8f7758cf9f23be5d9c9e42b8163b65fe64a7654d76c5f9ba7eabc2cdca4ba8b"
        )
    p = program(MIRROR)
    use = buff_use()
    result, record = record_preview(p, use)
    assert record.decision_digest == _summary(result)
    assert _summary(result) != _summary(plan(p, buff_use(layers=3)))


@pytest.mark.parametrize("op,phase,params", [
    ("skill_grant", "on_use", {"kind": "field_morph"}),
    ("mirror_buff", "reaction", {}), ("entry_copy_skill", "entry", {}),
])
def test_trait_only_capabilities_cannot_be_injected_into_skill(op, phase, params):
    raw = program().rules.payload()
    raw["definitions"][1]["branches"] = [dict(
        key="bad", operation=op, revision=1, phase=phase, target="actor", params=params,
    )]
    with pytest.raises(ValueError, match="绑定特性"):
        compile_rules(encode(raw))
