"""洗牌、双边交换和泛音列的冻结输入、位置条件与重复确认。"""

from dataclasses import replace

import pytest

from app.battle_engine.compiler import compile_rules
from app.battle_engine.conditions import MissingFact
from app.battle_engine.cost import preview_cost
from app.battle_engine.growth import GrowthRecord, effective_basis
from app.battle_engine.planner import plan
from app.battle_engine.schema import ActionFacts, History, Slot
from app.battle_engine.slot_observation import confirm_loadout_exchange, confirm_permutation
from app.services.data_packages.archive import encode
from app.services.rule_tuning_service import _parameters
from app.tests.test_supplement_rules import candidate, use_with

SHUFFLE = "回合开始时，技能顺序打乱，4号位的技能能耗-4。"
OVERTONE = "使用状态技能后，敌方获得「聒噪」技能的效果，持续3回合。"
EXCHANGE = "与敌方交换携带的技能。"


def program_for(text=SHUFFLE):
    program = candidate(text, trait=text != EXCHANGE, category="status")
    data = program.rules.payload()
    original = data["definitions"][0]
    original["id"] = "trait" if text != EXCHANGE else "s0"
    for i in range(8):
        if i == 0 and text == EXCHANGE:
            continue
        data["definitions"].append(dict(
            kind="skill", id=f"s{i}", name=f"技能{i}", source="test", branches=[],
            provenance=dict(source_key="test", description="测试基础面板",
                            basis=dict(category="physical", element="fire",
                                       power=30 + i, energy=5, hits=1, reduction=None)),
        ))
    return compile_rules(encode(data))


def frozen_use(*, enemy=False, trigger="skill", turn=2, **updates):
    slots = tuple(Slot(slot_id=f"{'e' if enemy else 's'}{i}",
                       skill_id=f"s{i + (4 if enemy else 0)}",
                       power=999, power_is_runtime=True, energy=8, energy_is_runtime=True,
                       confirmed=True) for i in range(4))
    return use_with(
        actor_id="enemy" if enemy else "self", opponent_id="self" if enemy else "enemy",
        side="enemy" if enemy else "self", trigger=trigger,
        used_slot=slots[0].slot_id if trigger == "skill" else None, slots=slots,
        history=History(battle_id="battle", turn=turn, complete=(), facts=()), **updates,
    )


def test_observed_shuffle_preserves_original_slots_and_runtime_values():
    program = program_for()
    use = frozen_use(trigger="turn_start")
    decision = plan(program, use).proposed[0]
    order = ("s3", "s0", "s2", "s1")
    record = confirm_permutation(program, use, decision, order)
    assert tuple(s.slot_id for s in record.after) == order
    assert record.before == use.slots and record.after[0] == use.slots[3]
    assert record.after[0].power == 999 and record.after[0].power_is_runtime
    assert record.fingerprint == program.fingerprint and record.turn == 2
    assert confirm_permutation(program, use, decision, ("s0", "s1", "s2", "s3")).after == use.slots
    # 补录包装、使用序号变化不能再次请求同回合洗牌，下一回合可重新确认。
    retried = use.model_copy(update={"action_id": "retry", "use_index": 9})
    applied = frozenset([record.decision_key])
    assert plan(program, retried, applied).decisions[0].status == "duplicate"
    with pytest.raises(ValueError, match="尚未接受"):
        confirm_permutation(program, retried, decision, order, applied=applied)
    later = frozen_use(trigger="turn_start", turn=3)
    assert plan(program, later, applied).proposed[0].key != decision.key


@pytest.mark.parametrize("order", [("s0",), ("s0", "s1", "s2", "s2"),
                                    ("s0", "s1", "s2", "other")])
def test_shuffle_rejects_partial_duplicate_and_foreign_slots(order):
    program, use = program_for(), frozen_use(trigger="turn_start")
    with pytest.raises(ValueError, match="完整唯一排列"):
        confirm_permutation(program, use, plan(program, use).proposed[0], order)


def test_duplicate_skills_remain_distinguishable_by_original_slot():
    program, use = program_for(), frozen_use(trigger="turn_start")
    use = use.model_copy(update={"slots": tuple(s.model_copy(update={"skill_id": "s0"})
                                               for s in use.slots)})
    record = confirm_permutation(program, use, plan(program, use).proposed[0],
                                 ("s3", "s2", "s1", "s0"))
    assert record.after == tuple(reversed(use.slots))


@pytest.mark.parametrize("position,expected", [(0, 8), (1, 8), (2, 8), (3, 4)])
def test_fourth_position_discount_follows_current_order(position, expected):
    program = program_for()
    use = frozen_use()
    use = use.model_copy(update={"used_slot": use.slots[position].slot_id})
    assert preview_cost(program, use).cost == expected
    # 没有运行时覆盖时用版本面板，基础 5 变 1。
    use = use.model_copy(update={"slots": tuple(s.model_copy(update={
        "energy_is_runtime": False,
    }) for s in use.slots)})
    assert preview_cost(program, use).cost == (1 if position == 3 else 5)


def test_fourth_discount_moves_without_growth_and_stops_at_zero():
    program, use = program_for(), frozen_use()
    use = use.model_copy(update={"used_slot": "s3"})
    assert preview_cost(program, use).cost == 4
    moved = use.model_copy(update={"slots": (use.slots[3], *use.slots[:3])})
    assert preview_cost(program, moved).cost == 8
    new_fourth = moved.model_copy(update={"used_slot": "s2"})
    assert preview_cost(program, new_fourth).cost == 4
    low = new_fourth.model_copy(update={"slots": tuple(s.model_copy(update={
        "energy": 1,
    }) for s in new_fourth.slots)})
    assert preview_cost(program, low).cost == 0
    changed_form = use.model_copy(update={"form_id": "without_trait"})
    assert preview_cost(program, changed_form).cost == 8
    assert not plan(program, use).proposed[0].growth


def test_unknown_shuffle_and_position_are_not_zero():
    program, use = program_for(), frozen_use(trigger="turn_start")
    for unknown in (use.model_copy(update={"history": None}),
                    use.model_copy(update={"slots": use.slots[:3]}),
                    use.model_copy(update={"slots": (use.slots[0].model_copy(
                        update={"confirmed": False}), *use.slots[1:])})):
        assert not plan(program, unknown).proposed
        assert plan(program, unknown).decisions[0].status == "unknown"
    incomplete = frozen_use().model_copy(update={"slots": frozen_use().slots[:3]})
    assert preview_cost(program, incomplete).cost is None


def test_exchange_accepts_observed_order_atomically_without_runtime_or_growth_transfer():
    program = program_for(EXCHANGE)
    use, enemy = frozen_use(skill_completion="completed"), frozen_use(enemy=True)
    decision = plan(program, use).proposed[0]
    record = confirm_loadout_exchange(program, use, enemy, decision,
                                      actor_skills=("s6", "s4", "s7", "s5"),
                                      opponent_skills=("s1", "s3", "s0", "s2"))
    assert record.actor_before == use.slots and record.opponent_before == enemy.slots
    assert tuple(s.slot_id for s in record.actor_after) == ("s0", "s1", "s2", "s3")
    assert tuple(s.skill_id for s in record.actor_after) == ("s6", "s4", "s7", "s5")
    assert all(not s.power_is_runtime and not s.energy_is_runtime for s in record.actor_after)
    assert record.actor_after[0].power == 36 and record.actor_after[0].energy == 5
    growth = (GrowthRecord(key="old", battle_id="battle", actor_id="enemy", skill_id="s6",
                           field="power", mode="add", value=99),)
    basis = next(d.provenance.basis for d in program.rules.definitions if d.id == "s6")
    assert effective_basis(use, "s6", basis, growth).power == 36
    assert effective_basis(enemy, "s6", basis, growth).power == 135
    with pytest.raises(ValueError, match="尚未接受"):
        confirm_loadout_exchange(program, use, enemy, decision,
                                 actor_skills=("s4", "s5", "s6", "s7"),
                                 opponent_skills=("s0", "s1", "s2", "s3"),
                                 applied=frozenset([record.decision_key]))
    assert use.slots[0].skill_id == "s0" and use.slots[0].power == 999


@pytest.mark.parametrize("updates,error", [
    ({"battle_id": "other"}, ValueError), ({"opponent_id": "other"}, ValueError),
    ({"side": "self"}, ValueError), ({"history": None}, MissingFact),
    ({"confirmed": False}, MissingFact),
])
def test_exchange_rejects_wrong_dual_identity_and_unknown_facts(updates, error):
    program = program_for(EXCHANGE)
    use, enemy = frozen_use(skill_completion="completed"), frozen_use(enemy=True)
    with pytest.raises(error):
        confirm_loadout_exchange(program, use, enemy.model_copy(update=updates),
                                 plan(program, use).proposed[0],
                                 actor_skills=("s4", "s5", "s6", "s7"),
                                 opponent_skills=("s0", "s1", "s2", "s3"))


def test_exchange_rejects_unknown_enemy_slots_and_wrong_skill_multisets():
    program = program_for(EXCHANGE)
    use, enemy = frozen_use(skill_completion="completed"), frozen_use(enemy=True)
    decision = plan(program, use).proposed[0]
    for slots in (enemy.slots[:3], (enemy.slots[0].model_copy(update={"confirmed": False}),
                                  *enemy.slots[1:])):
        with pytest.raises(MissingFact, match="热门技能参考"):
            confirm_loadout_exchange(program, use, enemy.model_copy(update={"slots": slots}),
                                     decision, actor_skills=("s4", "s5", "s6", "s7"),
                                     opponent_skills=("s0", "s1", "s2", "s3"))
    with pytest.raises(ValueError, match="重复技能数量"):
        confirm_loadout_exchange(program, use, enemy, decision,
                                 actor_skills=("s4", "s4", "s6", "s7"),
                                 opponent_skills=("s0", "s1", "s2", "s3"))
    missing = program.rules.payload()
    missing["definitions"] = [d for d in missing["definitions"] if d["id"] != "s7"]
    unknown_program = compile_rules(encode(missing))
    with pytest.raises(MissingFact, match="版本化技能面板"):
        confirm_loadout_exchange(unknown_program, use, enemy,
                                 plan(unknown_program, use).proposed[0],
                                 actor_skills=("s4", "s5", "s6", "s7"),
                                 opponent_skills=("s0", "s1", "s2", "s3"))


def test_exchange_accepts_duplicate_skills_with_exact_counts_and_rejects_stale_turn():
    program = program_for(EXCHANGE)
    use, enemy = frozen_use(skill_completion="completed"), frozen_use(enemy=True)
    enemy = enemy.model_copy(update={"slots": tuple(s.model_copy(update={"skill_id": "s4"})
                                                   for s in enemy.slots)})
    decision = plan(program, use).proposed[0]
    record = confirm_loadout_exchange(program, use, enemy, decision,
                                      actor_skills=("s4",) * 4,
                                      opponent_skills=("s0", "s1", "s2", "s3"))
    assert all(s.skill_id == "s4" for s in record.actor_after)
    with pytest.raises(MissingFact, match="同一实际回合"):
        confirm_loadout_exchange(program, use, frozen_use(enemy=True, turn=3), decision,
                                 actor_skills=("s4", "s5", "s6", "s7"),
                                 opponent_skills=("s0", "s1", "s2", "s3"))
    for completion in (None, "interrupted"):
        incomplete = use.model_copy(update={"skill_completion": completion})
        assert not plan(program, incomplete).proposed


@pytest.mark.parametrize("category,completion,status", [
    ("status", "completed", "proposed"), ("defense", "completed", "skipped"),
    ("physical", "completed", "skipped"), ("magic", "completed", "skipped"),
    (None, "completed", "unknown"), ("status", None, "unknown"),
    ("status", "interrupted", "skipped"),
])
def test_overtone_requires_successful_actual_status_skill(category, completion, status):
    program = program_for(OVERTONE)
    use = frozen_use(conditions=ActionFacts(skill_category=category), skill_completion=completion)
    decision = plan(program, use).decisions[0]
    assert decision.status == status
    if status == "proposed":
        assert decision.target == "enemy" and decision.change.field == "attacks"
        assert decision.change.value == 2 and decision.change.unit == "cost_add_for_3_turns"
        assert plan(program, use, frozenset([decision.key])).decisions[0].status == "duplicate"


def test_tuning_and_compiler_guards_for_new_operations():
    program = program_for(OVERTONE)
    trait = program.rules.definitions[0]
    assert {p.field for p in _parameters(trait, {})} == {"amount", "turns"}
    for text, key, bad in ((SHUFFLE, "listen", "carried_slot"),
                            (SHUFFLE, "phase", "after_use"),
                            (OVERTONE, "listen", "used_slot"),
                            (EXCHANGE, "listen", "carried_slot")):
        data = program_for(text).rules.payload()
        data["definitions"][0]["branches"][0][key] = bad
        with pytest.raises(ValueError):
            compile_rules(encode(data))
    use = frozen_use(trigger="turn_start")
    decision = plan(program_for(), use).proposed[0]
    with pytest.raises(ValueError):
        confirm_permutation(program_for(), use, replace(decision, target="enemy"),
                            ("s0", "s1", "s2", "s3"))
    data = program_for().rules.payload()
    duplicate = dict(data["definitions"][0]["branches"][0], key="second_shuffle")
    data["definitions"][0]["branches"].append(duplicate)
    with pytest.raises(ValueError, match="唯一绑定"):
        compile_rules(encode(data))


def test_overtone_uses_same_cost_effect_as_versioned_noise_without_replaying_skill():
    trait_program = program_for(OVERTONE)
    skill_program = candidate("敌方获得全攻击技能能耗+2，持续3回合。", category="status")
    use = frozen_use(conditions=ActionFacts(skill_category="status"),
                     skill_completion="completed")
    trait_change = plan(trait_program, use).proposed[0].change
    skill_change = plan(skill_program, use_with(skill_completion="completed")).proposed[0].change
    assert trait_change == skill_change
    # 只请求效果，不产生聒噪的技能使用、能耗支付、额外成长或使用次数。
    assert len(plan(trait_program, use).proposed) == 1
