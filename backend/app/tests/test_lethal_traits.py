"""化茧与不死鸟的独立候选口径，候选提案不冒充正式结算成功。"""

import pytest
from pydantic import ValidationError

from app.battle_engine.catalog import version_file
from app.battle_engine.compiler import compile_rules
from app.battle_engine.planner import plan
from app.battle_engine.replay import record_preview, replay_preview
from app.battle_engine.rule_facts import LethalDamageFact
from app.data_pipeline.rocom.season_rules import infer
from app.services.data_packages.archive import encode
from app.tests.test_supplement_rules import candidate, use_with

COCOON = "受到致命伤害时，获得1层萌化，并免疫此次伤害。（最多触发2次）"
PHOENIX = "每场战斗1次，受到致命伤害时保留1血，且敌方获得15层灼烧。"


def incoming(**facts):
    data = dict(event_id="hit1", owner_id="self", source="direct_skill",
                hp_before=100, damage=100, uses=0, blood_guard_active=False)
    data.update(facts)
    return use_with(trigger="incoming_attack", used_slot=None, lethal_damage=data)


def test_cocoon_requests_cute_then_waits_for_actual_gain():
    program = candidate(COCOON, trait=True)
    use = incoming(cute_capacity=1)
    first = plan(program, use)
    assert len(first.proposed) == 1
    assert first.proposed[0].change.unit == "requested_lethal_cute"
    assert any(d.status == "unknown" for d in first.decisions)
    actual = use.lethal_damage.model_copy(update={"cute_added": 1, "cute_source_event_id": "hit1"})
    result = plan(program, use.model_copy(update={"lethal_damage": actual}))
    assert len(result.proposed) == 1
    assert result.proposed[0].change.unit == "immune_damage_consume_trait_use"
    assert result.proposed[0].change.value == 100
    assert use.lethal_damage.cute_added is None and use.lethal_damage.uses == 0


@pytest.mark.parametrize("facts", [dict(cute_capacity=0, cute_added=0),
                                  dict(cute_capacity=2, cute_added=0), dict(uses=2)])
def test_cocoon_failed_cute_or_limit_never_protects(facts):
    assert not plan(candidate(COCOON, trait=True), incoming(**facts)).proposed


def test_cocoon_second_trigger_and_indirect_damage_are_supported():
    use = incoming(source="indirect", uses=1, cute_added=1, cute_source_event_id="hit1")
    result = plan(candidate(COCOON, trait=True), use)
    assert result.proposed[0].change.unit == "immune_damage_consume_trait_use"


@pytest.mark.parametrize("source,uses,expected", [
    ("direct_skill", 0, 2), ("direct_skill", 1, 0), ("indirect", 0, 0), ("unknown", 0, 0),
])
def test_phoenix_only_once_against_direct_skill_damage(source, uses, expected):
    result = plan(candidate(PHOENIX, trait=True), incoming(source=source, uses=uses))
    assert len(result.proposed) == expected
    if expected:
        assert [(d.target, d.change.value) for d in result.proposed] == [("self", 1), ("enemy", 15)]
    if source == "unknown":
        assert all(d.status == "unknown" for d in result.decisions)


@pytest.mark.parametrize("text", [COCOON, PHOENIX])
def test_nonlethal_and_missing_history_do_not_create_protection(text):
    program = candidate(text, trait=True)
    assert not plan(program, incoming(damage=99)).proposed
    result = plan(program, incoming(uses=None))
    assert all(d.status == "unknown" for d in result.decisions)
    result = plan(program, use_with(trigger="incoming_attack", used_slot=None))
    assert all(d.status == "unknown" for d in result.decisions)


def test_each_actual_damage_event_is_independent_and_retries_do_not_repeat(tmp_path):
    program = candidate(PHOENIX, trait=True)
    use = incoming()
    result = plan(program, use)
    applied = frozenset(d.key for d in result.proposed)
    wrapped = use.model_copy(update={"action_id": "another-wrapper", "use_index": 7})
    assert all(d.status == "duplicate" for d in plan(program, wrapped, applied).decisions)
    later = wrapped.model_copy(update={"lethal_damage": use.lethal_damage.model_copy(
        update={"event_id": "hit2", "uses": 1},
    )})
    assert not plan(program, later, applied).proposed
    _, record = record_preview(program, use)
    version_file(tmp_path, record.season, record.version).write_bytes(
        encode(program.rules.payload()),
    )
    assert replay_preview(tmp_path, record).decisions == result.decisions
    with pytest.raises(ValueError, match="不一致"):
        replay_preview(tmp_path, record.model_copy(update={"before": incoming(source="indirect")}))


def test_lethal_fact_rejects_wrong_owner_and_unrelated_cute_confirmation():
    with pytest.raises(ValidationError, match="当前受击者"):
        incoming(owner_id="enemy")
    with pytest.raises(ValidationError, match="当前致命伤害"):
        incoming(cute_added=1, cute_source_event_id="another-hit")
    with pytest.raises(ValidationError, match="矛盾"):
        incoming(cute_capacity=0, cute_added=1, cute_source_event_id="hit1")
    with pytest.raises(ValidationError):
        LethalDamageFact(event_id="hit", owner_id="self", source="indirect",
                        hp_before=True, damage=10)


def test_lethal_branch_rejects_wrong_recipient():
    raw = candidate(PHOENIX, trait=True).rules.payload()
    raw["definitions"][0]["branches"][1]["target"] = "actor"
    with pytest.raises(ValueError, match="灼烧目标"):
        compile_rules(encode(raw))


def test_cocoon_known_zero_capacity_skips_both_parts_without_guessing():
    result = plan(candidate(COCOON, trait=True), incoming(cute_capacity=0))
    assert all(d.status == "skipped" for d in result.decisions)


def test_season_parameters_change_limits_and_burn_without_changing_handlers():
    program = candidate(PHOENIX.replace("战斗1次", "战斗2次").replace("15层", "12层"), trait=True)
    result = plan(program, incoming(uses=1))
    assert [d.change.value for d in result.proposed] == [1, 12]
    assert not plan(program, incoming(uses=2)).proposed
    program = candidate(COCOON.replace("2次", "3次"), trait=True)
    result = plan(program, incoming(uses=2, cute_added=1, cute_source_event_id="hit1"))
    assert result.proposed[0].change.unit == "immune_damage_consume_trait_use"


@pytest.mark.parametrize("change", ["missing", "different_limit", "mixed_kind", "duplicate_part"])
def test_lethal_parts_are_paired_and_share_one_use_limit(change):
    raw = candidate(PHOENIX, trait=True).rules.payload()
    branches = raw["definitions"][0]["branches"]
    if change == "missing":
        branches.pop()
    elif change == "different_limit":
        branches[1]["params"]["max_uses"] = 2
    else:
        branches[1]["params"].update(
            part="cocoon_gain" if change == "mixed_kind" else "phoenix_protect",
        )
    with pytest.raises(ValueError, match="成对"):
        compile_rules(encode(raw))


def test_wrong_burn_parameter_and_future_description_are_not_silently_accepted():
    raw = candidate(PHOENIX, trait=True).rules.payload()
    raw["definitions"][0]["branches"][1]["params"].pop("burn_layers")
    with pytest.raises(ValueError, match="灼烧层数"):
        compile_rules(encode(raw))
    # 新增语义必须留待审核，不能只识别已知前半句并声称完整。
    assert infer(PHOENIX + "另有未确认效果。", "trait", {}, None)[1]
