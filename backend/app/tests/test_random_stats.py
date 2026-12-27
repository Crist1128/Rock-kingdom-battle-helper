"""随机属性只接受局内分配，检查原始层数、普通增益生命周期与重复接受。"""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from app.battle_engine.compiler import compile_rules
from app.battle_engine.planner import plan
from app.battle_engine.random_stats import StatDistribution, confirm_random_stats
from app.services.data_packages.archive import encode
from app.tests.test_supplement_rules import candidate, use_with

GOOD = "造成魔伤，自己每使用过1次选择技能，自己获得3层随机永久属性增益，使用后重置。"
SELFISH = "造成魔伤，自己每使用过1次选择技能，敌方获得3层随机永久属性减益，使用后重置。"
SUPERPOSITION = "自己获得随机16层属性增益，巧变：幻系攻击技能。"
MIXED = "敌方获得随机10层属性减益。"


def allocation(**values):
    return StatDistribution(values=tuple(dict(field=k, layers=v) for k, v in values.items()))


@pytest.mark.parametrize("text,count,total,target,permanent,polarity", [
    (GOOD, 2, 6, "self", True, "buff"),
    (SELFISH, 3, 9, "enemy", True, "debuff"),
    (SUPERPOSITION, None, 16, "self", False, "buff"),
    (MIXED, None, 10, "enemy", False, "debuff"),
])
def test_exact_random_requests_and_confirmation(text, count, total, target, permanent, polarity):
    program = candidate(text, category="status" if count is None else "magic")
    metrics = {"choice_uses_since_skill_use": count} if count is not None else None
    use = use_with(metrics, skill_completion="completed")
    decision = next(d for d in plan(program, use).proposed
                    if d.change.unit.startswith("request_random_stats_"))
    assert decision.change.value == total and decision.target == target
    record = confirm_random_stats(program, use, decision, allocation(physical_attack=total))
    assert record.polarity == polarity and record.permanent is permanent
    assert record.choice_count_consumed == count
    assert record.target_id == target and record.fingerprint == program.fingerprint
    assert record.skill_id == use.slots[0].skill_id and record.source_slot == use.used_slot
    # 预演和确认均不原地修改累计历史，也不把随机结果转成猜测百分比。
    assert use.rule_facts is None or use.rule_facts.values[0].value == count
    assert record.distribution.values[0].layers == total
    assert len(plan(program, use).proposed) == (2 if text == SUPERPOSITION else 1)
    with pytest.raises(ValueError, match="尚未接受"):
        confirm_random_stats(program, use, decision, allocation(physical_attack=total),
                             applied=frozenset([record.decision_key]))


def test_unknown_count_is_not_zero_or_paired_choice_count():
    program = candidate(GOOD, category="magic")
    use = use_with({"paired_choice_count": 5}, skill_completion="completed")
    result = plan(program, use)
    assert not result.proposed and result.decisions[0].status == "unknown"
    zero = use_with({"choice_uses_since_skill_use": 0}, skill_completion="completed")
    decision = plan(program, zero).proposed[0]
    record = confirm_random_stats(program, zero, decision, allocation())
    assert not record.distribution.values and record.choice_count_consumed == 0


@pytest.mark.parametrize("completion", [None, "interrupted"])
def test_incomplete_skill_cannot_award_or_reset(completion):
    program = candidate(GOOD, category="magic")
    result = plan(program, use_with({"choice_uses_since_skill_use": 4},
                                   skill_completion=completion))
    assert not result.proposed


@pytest.mark.parametrize("values", [
    [{"field": "hp", "layers": 10}],
    [{"field": "speed", "layers": 1.0}],
    [{"field": "speed", "layers": True}],
    [{"field": "speed", "layers": 0}],
    [{"field": "speed", "layers": -1}],
    [{"field": "speed", "layers": 5}, {"field": "speed", "layers": 5}],
])
def test_reject_unknown_duplicate_and_noninteger_allocations(values):
    with pytest.raises(ValidationError):
        StatDistribution(values=values)


def test_exact_sum_and_frozen_action_identity():
    program = candidate(MIXED, category="status")
    use = use_with(skill_completion="completed")
    decision = plan(program, use).proposed[0]
    for total in (0, 9, 11, 12):
        with pytest.raises(ValueError, match="总层数"):
            confirm_random_stats(program, use, decision,
                                 allocation(speed=total) if total else allocation())
    # 不把额外层数混入随机基础分配，营养液泡须走正式普通增益消费者。
    record = confirm_random_stats(program, use, decision,
                                  allocation(speed=4, magic_attack=6))
    assert sum(v.layers for v in record.distribution.values) == 10
    for changed in (use.model_copy(update={"actor_id": "other"}),
                    use.model_copy(update={"battle_id": "other"}),
                    use.model_copy(update={"action_id": "other"}),
                    use.model_copy(update={"use_index": 2}),
                    use.model_copy(update={"opponent_id": "other"})):
        with pytest.raises(ValueError, match="当前行动"):
            confirm_random_stats(program, changed, decision, allocation(speed=10))
    with pytest.raises(ValueError):
        confirm_random_stats(program, use, replace(decision, target="self"), allocation(speed=10))


@pytest.mark.parametrize("trait,target,listen", [
    (True, "actor", "actor"), (False, "opponent", "used_slot"),
    (False, "actor", "carried_slot"),
])
def test_compiler_rejects_wrong_source_and_target(trait, target, listen):
    payload = candidate(GOOD, category="magic").rules.payload()
    row = payload["definitions"][0]
    if trait:
        row.update(kind="trait", elf_ids=["form"])
        row["provenance"]["basis"] = None
    row["branches"][0].update(target=target, listen=listen)
    with pytest.raises(ValueError, match="随机属性"):
        compile_rules(encode(payload))


def test_seasonal_layer_tuning_preserves_confirmation_validation():
    from app.services.rule_tuning_service import _parameters

    program = candidate(MIXED, category="status")
    definition = program.rules.definitions[0]
    params = _parameters(definition, {})
    assert any(p.branch == "random_stat_allocation_1" and p.field == "layers" for p in params)
    payload = program.rules.payload()
    payload["definitions"][0]["branches"][0]["params"]["layers"] = 12
    tuned = compile_rules(encode(payload))
    use = use_with(skill_completion="completed")
    decision = plan(tuned, use).proposed[0]
    assert decision.change.value == 12
    assert confirm_random_stats(tuned, use, decision, allocation(speed=12)).distribution.values
    with pytest.raises(ValueError, match="总层数"):
        confirm_random_stats(tuned, use, decision, allocation(speed=10))
