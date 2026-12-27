"""局内确认、生命代付、天气系别与治疗替换的组合边界。"""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from app.battle_engine.attack import preview_attack
from app.battle_engine.compiler import compile_rules
from app.battle_engine.conditions import MissingFact
from app.battle_engine.cost import preview_cost
from app.battle_engine.healing import accept_healing_inversion, resolve_healing
from app.battle_engine.payment import quote_payment, resolve_payment
from app.battle_engine.planner import plan
from app.battle_engine.random_skill import (
    SkillPoolMember,
    confirm_random_skill,
    prepare_random_turn,
)
from app.battle_engine.schema import History, Slot
from app.battle_engine.skill_replacement import replace_responded_skill
from app.battle_engine.weather_rules import weather_element
from app.data_pipeline.rocom.season_rules import infer, infer_choice
from app.services.data_packages.archive import encode
from app.tests.test_season_rules import _attack, _context
from app.tests.test_supplement_rules import candidate, effects, use_with

DECEPTION = "造成魔伤，能量不足时，消耗5%生命代替1能量。"
HAND = "造成物伤，自己每失去10%生命，本技能能耗-1。"
RANDOM = "每回合随机变成敌方任意精灵的技能，且该技能能耗-2。"
HISTORY = "敌方获得2层星陨印记，每使用1次，赋予的星陨印记层数永久+1。"


def with_trait(program, text):
    payload = program.rules.payload()
    row = candidate(text, trait=True).rules.payload()["definitions"][0]
    row["id"] = "trait"
    payload["definitions"].append(row)
    return compile_rules(encode(payload))


@pytest.mark.parametrize("hp,maximum,expected", [(100, 100, 15), (100, 119, 15), (100, 120, 18)])
def test_quote_floors_each_missing_energy_unit(hp, maximum, expected):
    program = candidate(DECEPTION, category="magic", energy=4)
    use = use_with(conditions=dict(actor_energy=1))
    quote = quote_payment(program, use, hp=hp, maximum=maximum)
    assert quote.hp_cost == expected
    result = resolve_payment(program, quote, hp=hp, energy=1)
    assert result.energy_spent == 1 and result.hp_spent == expected
    assert result.skill_released and not result.defeated
    assert use.conditions.actor_hp_percent is None  # 选择输入没有被原地修改。


@pytest.mark.parametrize("hp", [1, 14, 15])
def test_cannot_select_when_hp_is_at_or_below_payment(hp):
    program = candidate(DECEPTION, category="magic", energy=4)
    with pytest.raises(ValueError, match="选择时生命不足"):
        quote_payment(program, use_with(conditions=dict(actor_energy=1)), hp=hp, maximum=100)


@pytest.mark.parametrize("hp,defeated", [(14, True), (15, True), (16, False)])
def test_faster_opponent_can_make_reserved_payment_lethal(hp, defeated):
    program = candidate(DECEPTION, category="magic", energy=4)
    quote = quote_payment(program, use_with(conditions=dict(actor_energy=1)), hp=90, maximum=100)
    result = resolve_payment(program, quote, hp=hp, energy=1)
    assert result.defeated is defeated and result.skill_released is not defeated
    assert result.hp_after == (0 if defeated else 1)
    assert result.energy_spent == 1


def test_hand_reprices_using_release_hp_and_stays_alive():
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    quote = quote_payment(program, use_with(conditions=dict(actor_energy=0)), hp=100, maximum=100)
    assert quote.hp_cost == 50 and quote.protected_failure
    result = resolve_payment(program, quote, hp=20, energy=0)
    assert result.hp_spent == 10 and result.hp_after == 10
    assert result.skill_released and not result.defeated
    for hp in range(1, 101):
        if hp == 10:
            exact = resolve_payment(program, quote, hp=hp, energy=0)
            assert exact.skill_released and exact.hp_spent == 0 and exact.hp_after == hp
            continue
        result = resolve_payment(program, quote, hp=hp, energy=0)
        assert result.hp_after > 0 and not result.defeated
        assert result.skill_released
        if hp < 10:
            assert result.hp_spent == 0 and result.hp_after == hp


def test_duplicate_payment_sources_do_not_double_charge_and_quotes_cannot_be_reused():
    program = with_trait(candidate(DECEPTION, energy=4), "能量不足时，消耗5%生命，代替1能量。")
    quote = quote_payment(program, use_with(conditions=dict(actor_energy=1)), hp=90, maximum=100)
    assert quote.hp_cost == 15
    with pytest.raises(ValueError, match="报价"):
        resolve_payment(program, replace(quote, hp_cost=0), hp=80, energy=1)
    repriced = resolve_payment(program, quote, hp=80, energy=0)
    assert repriced.hp_spent == 20 and repriced.energy_spent == 0
    with pytest.raises(ValueError, match="报价"):
        resolve_payment(candidate(DECEPTION, energy=8), quote, hp=80, energy=1)


@pytest.mark.parametrize("weather,element", [
    ((), "light"), (("weather_thunder",), "electric"), (("weather_dream",), "light"),
    (("weather_rain",), "water"), (("weather_blizzard",), "ice"),
])
def test_weather_skill_requires_multipliers_for_actual_element(weather, element):
    assert weather_element(weather) == element
    program = candidate("造成魔伤，本技能系别和天气系别相同。", category="magic")
    use = use_with(conditions=dict(weather=weather))
    stale_context = _context().model_copy(update={"skill_element_type": "fire"})
    stale = preview_attack(program, use, stale_context)
    assert stale.damage_value is None
    assert stale.missing_parts == ["resolved_element_multipliers"]
    context = _context().model_copy(update={"skill_element_type": element})
    result = preview_attack(program, use, context)
    assert result.damage_value is not None


@pytest.mark.parametrize("weather", [
    None, ("weather_sandstorm",), ("weather_rain", "weather_thunder"),
])
def test_unconfirmed_weather_never_defaults_to_light(weather):
    program = candidate("造成魔伤，本技能系别和天气系别相同。", category="magic")
    result = preview_attack(program, use_with(conditions=dict(weather=weather)), _context())
    assert result.damage_value is None and result.missing_parts == ["weather_skill_element"]


@pytest.mark.parametrize("self_added,opponent_added", [(True, False), (False, True), (True, True)])
def test_sweet_recovery_depends_on_each_targets_actual_cute_gain(self_added, opponent_added):
    text = "自己和敌方获得萌化：回复40%生命。"
    definitions = {**effects(), "萌化": ("effect_cute_regression", "elf")}
    branches, pending, _ = infer(text, "skill", definitions, "status")
    assert not pending
    payload = _attack("造成物伤。").rules.payload()
    payload["definitions"][0]["branches"] = branches
    program = compile_rules(encode(payload))
    facts = [dict(event_id="cute" + target, turn=1, actor_id="self", target_id=target,
                  kind="effect_added", subject="effect_cute_regression", amount=1)
             for target, added in [("self", self_added), ("enemy", opponent_added)] if added]
    use = use_with(history=History(battle_id="battle", turn=1, complete=(), facts=()),
                   skill_completion="completed", confirmed_effects=facts)
    heals = [d for d in plan(program, use).proposed if d.change.unit == "requested_max_hp_percent"]
    assert {d.target for d in heals} == {
        target for target, added in [("self", self_added), ("enemy", opponent_added)] if added
    }
    assert all(d.change.value == 40 for d in heals)
    assert not [d for d in plan(program, use.model_copy(update={"skill_completion": "interrupted"}
                                                      )).proposed]


@pytest.mark.parametrize("count", [0, 1, 2, 9])
def test_supernova_uses_original_actor_and_skill_history(count):
    program = candidate(HISTORY, category="status")
    facts = [dict(event_id=f"old{i}", turn=1, actor_id="self", kind="skill_used",
                  subject="attack", amount=1) for i in range(count)]
    facts += [dict(event_id="other-pet", turn=1, actor_id="teammate", kind="skill_used",
                   subject="attack", amount=1)]
    if count:
        facts.append(facts[0])  # 同事件重复采集只计一次。
    use = use_with(skill_completion="completed", history=dict(battle_id="battle", turn=2,
                   complete=["skill_used"], facts=facts))
    assert plan(program, use).proposed[0].change.value == 2 + count
    assert not plan(program, use.model_copy(update={"history": None})).proposed
    assert not plan(program, use.model_copy(update={"skill_completion": "unknown"})).proposed


def test_invoice_inverts_uncapped_request_only_during_its_turn():
    program = candidate(
        "若敌方本回合回复生命，改为失去2倍（含溢出的回复量）。先手+1。", category="status",
    )
    use = use_with(skill_completion="completed", history=History(
        battle_id="battle", turn=2, complete=(), facts=(),
    ))
    result = plan(program, use)
    decision = next(d for d in result.proposed if d.change.unit == "invert_healing_this_turn")
    record = accept_healing_inversion(result, decision)
    args = dict(battle_id="battle", target_id="enemy", turn=2, hp=95, maximum=100,
                requested=20, inversions=(record, record))
    assert resolve_healing(**args).damage == 40
    assert resolve_healing(**args).hp_after == 55
    assert resolve_healing(**args).recovered == 0
    for field, value in [("turn", 3), ("battle_id", "another"), ("target_id", "self")]:
        ordinary = resolve_healing(**{**args, field: value})
        assert ordinary.recovered == 5 and ordinary.overheal == 15 and ordinary.damage == 0


def random_program(text=RANDOM):
    payload = candidate(text, category="status").rules.payload()
    extra = _attack("造成物伤。").rules.payload()["definitions"][0]
    extra["id"] = "observed"
    extra["provenance"]["basis"].update(energy=5, power=60)
    payload["definitions"].append(extra)
    return compile_rules(encode(payload))


def random_use():
    return use_with(trigger="turn_start", used_slot=None,
                    history=History(battle_id="battle", turn=1, complete=(), facts=()))


def test_random_result_confirmation_discount_expiry_and_original_source():
    program = random_program()
    use = random_use()
    decision = plan(program, use).proposed[0]
    pool = (SkillPoolMember(actor_id="enemy", skill_id="observed", side="enemy"),)
    after, record = confirm_random_skill(program, use, decision, "observed", pool_members=pool)
    assert after.slots[0].power == 60 and not after.slots[0].power_is_runtime
    attack = after.model_copy(update={"trigger": "skill", "used_slot": "one"})
    assert preview_cost(program, attack, random_records=(record, record)).cost == 3
    next_turn = after.model_copy(update={"action_id": "next", "history": use.history.model_copy(
        update={"turn": 2},
    )})
    prepared = prepare_random_turn(next_turn, (record,))
    assert prepared.slots == use.slots and len(plan(program, prepared).proposed) == 1
    expired = attack.model_copy(update={"history": next_turn.history})
    assert preview_cost(program, expired, random_records=(record,)).cost is None
    with pytest.raises(MissingFact):
        confirm_random_skill(program, use, decision, "observed")
    with pytest.raises(ValueError, match="阵营"):
        confirm_random_skill(program, use, decision, "observed", pool_members=(
            pool[0].model_copy(update={"side": "self"}),
        ))
    with pytest.raises(ValueError):
        prepare_random_turn(after, (record,))


def test_rewrite_cannot_copy_carried_skill_or_unknown_slots():
    program = random_program("每回合随机变成自己未携带的技能，且该技能能耗-2。")
    use = random_use()
    slots = (use.slots[0], *[Slot(slot_id=f"s{i}", skill_id=f"other{i}", confirmed=True)
                            for i in range(3)])
    use = use.model_copy(update={"slots": slots})
    decision = plan(program, use).proposed[0]
    after, _ = confirm_random_skill(program, use, decision, "observed")
    assert after.slots[0].skill_id == "observed"
    with pytest.raises(ValueError, match="已.*携带"):
        confirm_random_skill(program, use, decision, "attack")
    incomplete = use.model_copy(update={"slots": use.slots[:1]})
    with pytest.raises(MissingFact, match="四槽"):
        confirm_random_skill(program, incomplete, plan(program, incomplete).proposed[0], "observed")


def test_shift_choice_has_no_unresolved_transmission_clause():
    choice = infer_choice("造成物伤，传动1，选择：本技能位于1号位时威力+65或本回合额外传动1。",
                          effects(), "physical")
    assert choice and not choice["pending"]
    assert not any(o["pending"] for o in choice["choices"][0]["options"])
    assert len([b for b in choice["branches"] if b["params"].get("field") == "transmission"]) == 2


@pytest.mark.parametrize("previous,added,layers", [(0, 3, 0), (3, 8, 1), (11, 21, 2)])
def test_moonphase_uses_actual_overheal_threshold_and_deduplicates(previous, added, layers):
    program = candidate(
        "敌方受到中毒效果伤害时，自己回复等量生命。每过量回复10%生命敌方获得1层中毒。",
        trait=True,
    )
    use = use_with(trigger="reaction", used_slot=None, reaction=dict(
        event_id="recovery", owner_id="self", kind="hp_recovered", subject="actor",
        amount=0, overheal=added, overheal_before=previous, maximum_hp=100,
    ))
    result = plan(program, use)
    actual = [d for d in result.proposed if d.change.unit == "requested_layers"]
    assert [d.change.value for d in actual] == ([layers] if layers else [])
    retried = plan(program, use.model_copy(update={"action_id": "retry"}),
                   frozenset(d.key for d in result.proposed))
    assert not retried.proposed
    poison = use_with(trigger="reaction", used_slot=None, reaction=dict(
        event_id="poison", owner_id="self", kind="poison_damage", subject="opponent", amount=13,
    ))
    assert plan(program, poison).proposed[0].change.value == 13
    missing = use_with(trigger="reaction", used_slot=None, reaction=dict(
        event_id="recovery", owner_id="self", kind="hp_recovered", subject="actor", amount=5,
    ))
    assert not plan(program, missing).proposed


def test_partial_overheal_fact_is_rejected():
    with pytest.raises(ValidationError, match="溢出治疗"):
        use_with(trigger="reaction", used_slot=None, reaction=dict(
            event_id="recovery", owner_id="self", kind="hp_recovered", subject="actor",
            amount=5, overheal=3,
        ))


def lens_program():
    text = "造成物伤，选择：敌方携带光系技能时威力+50或应对状态时被应对的技能变为透射。"
    choice = infer_choice(text, effects(), "physical")
    assert choice and not choice["pending"]
    payload = _attack("造成物伤。").rules.payload()
    payload["definitions"][0].update(branches=choice["branches"], choices=choice["choices"])
    beam = _attack("造成物伤。").rules.payload()["definitions"][0]
    beam["id"] = "rocom_skill_836d73f741"
    beam["provenance"]["basis"].update(power=60, energy=4)
    payload["definitions"].append(beam)
    return compile_rules(encode(payload))


def test_lens_light_skill_condition_and_targeted_slot_replacement():
    program = lens_program()
    use = use_with(choices=[dict(choice_id="choice_1", option_id="option_1")],
                   conditions=dict(opponent_skill_elements=["fire", "water", "light", "grass"]))
    result = preview_attack(program, use, _context())
    assert result.explanation["rule_resolution_details"]["season_rules"]["power"] == 80
    with pytest.raises(ValidationError, match="矛盾"):
        use_with({"opponent_has_light_skill": 0}, conditions=dict(
            opponent_skill_elements=["fire", "water", "light", "grass"],
        ))
    use = use_with(choices=[dict(choice_id="choice_1", option_id="option_2")], response="status",
                   skill_completion="completed", history=History(
                       battle_id="battle", turn=1, complete=(), facts=(),
                   ), opponent_action=dict(
                       action_id="enemy-action", skill_id="old", slot_id="enemy-slot",
                       category="status", energy_paid=1, confirmed=True,
                   ))
    result = plan(program, use)
    decision = next(d for d in result.proposed if d.change.unit == "replace_responded_skill")
    enemy = use_with(actor_id="enemy", side="enemy", opponent_id="self", action_id="enemy-action",
                     history=use.history, used_slot="enemy-slot", slots=[
                         Slot(slot_id="enemy-slot", skill_id="old", power=999,
                              power_is_runtime=True, energy=99, energy_is_runtime=True,
                              confirmed=True),
                         Slot(slot_id="same-skill-other-slot", skill_id="old", confirmed=True),
                     ])
    after = replace_responded_skill(program, use, enemy, decision)
    assert after.slots[0].skill_id == "rocom_skill_836d73f741"
    assert after.slots[0].power == 60 and after.slots[0].energy == 4
    assert not after.slots[0].power_is_runtime and not after.slots[0].energy_is_runtime
    assert after.slots[1] == enemy.slots[1]
    with pytest.raises(MissingFact, match="原槽"):
        replace_responded_skill(program, use, after, decision)
    with pytest.raises(ValueError, match="对局"):
        replace_responded_skill(program, use, enemy.model_copy(update={"battle_id": "other"}),
                               decision)


def test_fixed_replacement_skill_must_have_versioned_definition():
    payload = lens_program().rules.payload()
    payload["definitions"] = payload["definitions"][:1]
    with pytest.raises(ValueError, match="版本化面板"):
        compile_rules(encode(payload))


@pytest.mark.parametrize("energy,delta,hp,cost,dead", [
    (0, 0, 100, 20, False), (3, 0, 100, 5, False), (5, 0, 100, 0, False),
    (1, 2, 20, 20, True), (1, -2, 20, 5, False), (0, 0, 19, 19, True),
])
def test_payment_uses_release_energy_and_current_cost(energy, delta, hp, cost, dead):
    program = candidate(DECEPTION, category="magic", energy=4)
    before = use_with(conditions=dict(actor_energy=1))
    quote = quote_payment(program, before, hp=100, maximum=100)
    current = before.model_copy(update={"conditions": before.conditions.model_copy(update={
        "actor_energy": energy, "external_cost_delta": delta,
    })})
    result = resolve_payment(program, quote, hp=hp, energy=energy, release=current)
    assert result.hp_spent == cost and result.defeated is dead
    assert result.skill_released is not dead
    assert result.energy_spent == min(energy, max(0, 4 + delta))
    assert quote.hp_cost == 15  # 释放时重算不改选择时的证据。


def test_release_snapshot_cannot_cross_action_or_hide_energy_conflicts():
    program = candidate(DECEPTION, category="magic", energy=4)
    before = use_with(conditions=dict(actor_energy=1))
    quote = quote_payment(program, before, hp=100, maximum=100)
    with pytest.raises(ValueError, match="同一次行动"):
        resolve_payment(program, quote, hp=80, energy=1,
                        release=before.model_copy(update={"action_id": "other"}))
    with pytest.raises(ValueError, match="能量"):
        resolve_payment(program, quote, hp=80, energy=0, release=before)


def test_hand_cannot_die_from_release_cost_increase():
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    before = use_with(conditions=dict(actor_energy=1))
    quote = quote_payment(program, before, hp=100, maximum=100)
    current = before.model_copy(update={"conditions": before.conditions.model_copy(update={
        "actor_energy": 0, "external_cost_delta": 10,
    })})
    result = resolve_payment(program, quote, hp=20, energy=0, release=current)
    assert result.skill_released and not result.defeated
    assert result.hp_after == 1 and result.hp_spent == 19 and result.energy_spent == 0


@pytest.mark.parametrize("hp", [1, 2, 4, 5, 6, 20, 100])
def test_hand_can_be_selected_at_any_living_hp_and_caps_payment_at_one(hp):
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    quote = quote_payment(program, use_with(conditions=dict(actor_energy=0)), hp=hp, maximum=100)
    assert quote.survives_payment and quote.hp_cost < hp
    result = resolve_payment(program, quote, hp=hp, energy=0)
    assert result.skill_released and not result.defeated and result.hp_after >= 1
    assert result.hp_spent == quote.hp_cost


def test_legacy_hand_payment_keeps_original_revision_one_result():
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    payload = program.rules.payload()
    for row in payload['definitions'][0]['branches']:
        if row['operation'] == 'nonlethal_payment':
            row['revision'] = 1
    legacy = compile_rules(encode(payload))
    before = use_with(conditions=dict(actor_energy=0))
    with pytest.raises(ValueError, match='选择时生命不足'):
        quote_payment(legacy, before, hp=1, maximum=100)
    quote = quote_payment(legacy, before, hp=100, maximum=100)
    result = resolve_payment(legacy, quote, hp=1, energy=0)
    assert not result.skill_released and result.hp_spent == 0 and result.hp_after == 1


def test_revision_two_hand_payment_remains_unchanged():
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    payload = program.rules.payload()
    for row in payload["definitions"][0]["branches"]:
        if row["operation"] == "nonlethal_payment":
            row["revision"] = 2
    old = compile_rules(encode(payload))
    for hp, spent in [(1, 0), (4, 3), (9, 5), (10, 5)]:
        quote = quote_payment(old, use_with(conditions=dict(actor_energy=0)), hp=hp, maximum=100)
        result = resolve_payment(old, quote, hp=hp, energy=0)
        assert result.hp_spent == spent and result.skill_released


@pytest.mark.parametrize("maximum,hp", [(100, 1), (100, 9), (101, 10), (300, 29)])
def test_low_hp_hand_observation_is_applied_at_selection_and_release(maximum, hp):
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    use = use_with(conditions=dict(actor_energy=0))
    quote = quote_payment(program, use, hp=hp, maximum=maximum)
    assert quote.hp_cost == 0
    assert resolve_payment(program, quote, hp=hp, energy=0).hp_after == hp
    assert preview_cost(program, quote.before).cost == 1  # 记录代付现象，不伪造为 0 费。


def test_hand_low_hp_observation_and_extra_fee_boundaries():
    program = with_trait(candidate(HAND, energy=10), "能量不足时，消耗5%生命，代替1能量。")
    use = use_with(conditions=dict(actor_energy=0))
    exact_threshold = quote_payment(program, use, hp=10, maximum=100)
    assert exact_threshold.hp_cost == 0
    assert resolve_payment(program, exact_threshold, hp=10, energy=0).hp_after == 10
    below_threshold = quote_payment(program, use, hp=9, maximum=100)
    assert below_threshold.hp_cost == 0

    increased = use.model_copy(update={"conditions": use.conditions.model_copy(update={
        "external_cost_delta": 1,
    })})
    with pytest.raises(ValueError, match="选择时生命不足"):
        quote_payment(program, increased, hp=9, maximum=100)
    overridden = use.model_copy(update={"slots": (use.slots[0].model_copy(update={
        "energy_is_runtime": True, "energy": 12,
    }),)})
    with pytest.raises(ValueError, match="选择时生命不足"):
        quote_payment(program, overridden, hp=9, maximum=100)
    # 能量足够时不会产生生命代付，即使处于低血量也无需扣血。
    supplied = use.model_copy(update={"conditions": use.conditions.model_copy(update={
        "actor_energy": 10,
    })})
    assert quote_payment(program, supplied, hp=10, maximum=100).hp_cost == 0
