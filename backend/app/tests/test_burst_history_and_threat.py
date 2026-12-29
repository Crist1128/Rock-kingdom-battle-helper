"""共享迸发与威胁判断的冻结来源、去重、未知边界和人工激活确认。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.battle_engine.attack import preview_attack
from app.battle_engine.burst_history import (
    bind_recorded_inheritance,
    capture_burst,
    freeze_burst_history,
)
from app.battle_engine.compiler import compile_rules
from app.battle_engine.conditions import MissingFact
from app.battle_engine.cost import preview_cost
from app.battle_engine.planner import plan
from app.battle_engine.replay import record_preview
from app.battle_engine.schema import Use
from app.battle_engine.threat import confirm_sentry_activation
from app.services.data_packages.archive import encode
from app.tests.test_season_rules import _context
from app.tests.test_supplement_rules import candidate, use_with

THUNDER = "造成魔伤，迸发：本技能获得所有生效过的迸发，每获得1种，本技能能耗+1，威力+10。"
WARNING = "若敌方技能足够击败自己，回合开始时自己获得速度+50。"
SEER = "若敌方技能足够击败自己，回合开始时自己获得速度+50，双攻+50%。"
SENTRY = "回合开始时若敌方技能足够击败自己，自己获得速度+50，行动后脱离。"


def burst_program():
    data = candidate(THUNDER).rules.payload()
    rows = data["definitions"]
    for key, text, trait in (
        ("pulse", "造成魔伤，迸发：本技能使用次数+1。", False),
        ("arc", "造成魔伤，迸发：本次技能威力+40。", False),
        ("cost", "造成魔伤，迸发：本技能能耗-2。", False),
        ("overload", "攻击技能获得迸发：敌方获得全技能能耗+1。", True),
        ("bio", "携带的电系技能获得迸发：能耗-2。", True),
    ):
        row = candidate(text, trait=trait, category="magic").rules.payload()["definitions"][0]
        row["id"] = key
        if trait:
            row["elf_ids"] = [key + "_form"]
        rows.append(row)
    return compile_rules(encode(data))


def burst_use(skill="attack", *, turn=2, **kwargs):
    data = dict(
        history=dict(battle_id="battle", turn=turn, complete=[], facts=[]),
        action_id=skill + str(turn), element="electric", skill_completion="completed",
        conditions=dict(burst_active=True, attack_skill=True, external_cost_delta=0),
    )
    data.update(kwargs)
    use = use_with(**data)
    return use.model_copy(update={"slots": (use.slots[0].model_copy(update={"skill_id": skill}),)})


def history_effects(program):
    rows = []
    for skill in ("pulse", "arc", "cost"):
        rows.extend(capture_burst(program, burst_use(skill, turn=1), skill + "-event"))
    rows.extend(capture_burst(program, burst_use("pulse", turn=1, actor_id="ally"), "repeat"))
    rows.extend(capture_burst(program, burst_use(
        "pulse", turn=1, form_id="overload_form", actor_id="overload_ally",
    ), "overload-event"))
    return tuple(rows)


def test_thunder_deduplicates_shared_history_and_inherits_all_four_outputs():
    program = burst_program()
    facts = history_effects(program)
    use = freeze_burst_history(program, burst_use(), facts + facts, complete=True)
    result = plan(program, use)
    assert [(d.change.field, d.change.value, d.change.unit) for d in result.proposed] == [
        ("power", 80, "current_add"), ("energy", 2, "current_cost_add"),
        ("use_count", 1, "current_add"), ("energy", 1, "ordinary_flat_add"),
    ]
    assert preview_cost(program, use).cost == 7
    damage = preview_attack(program, use, _context())
    assert damage.explanation["display_power"] == "110"
    assert capture_burst(program, use, "thunder-result") == ()
    assert len(facts) == 6  # 五次实际使用共六项直接迸发，最终按来源效果去重。
    _, saved = record_preview(program, use)
    assert saved.before.burst_history == use.burst_history


def test_incomplete_return_record_is_not_an_empty_selection():
    with pytest.raises(ValueError, match="踏雷继承缺少"):
        bind_recorded_inheritance(burst_program(), burst_use(), {"step": {"mode": "manual"}})
    with pytest.raises(ValueError, match="来源键"):
        bind_recorded_inheritance(burst_program(), burst_use(), {"thunder_effect_keys": None})


def test_step_and_thunder_share_effects_without_double_rewards():
    """整组踏雷与雷暴重叠只给一次。普通攻击只拿选中的一种，不享受按种奖励。"""
    program = burst_program()
    facts = history_effects(program)
    thunder = freeze_burst_history(program, burst_use(), facts, complete=True)
    step = dict(entry_id="return", skill_id="attack", mode="all", history=thunder.burst_history)
    both = Use.model_validate({**thunder.model_dump(), "step_inheritance": step})
    assert plan(program, both).proposed == plan(program, thunder).proposed
    assert record_preview(program, both)[1].decision_digest != record_preview(
        program, thunder,
    )[1].decision_digest
    assert preview_cost(program, both).cost == preview_cost(program, thunder).cost

    ordinary = burst_use("arc")
    chosen = freeze_burst_history(program, ordinary, (facts[2],), complete=True)
    step.update(skill_id="arc", mode="manual", choice_event_id="choice",
                history=chosen.burst_history)
    selected = Use.model_validate({**ordinary.model_dump(), "step_inheritance": step})
    assert preview_cost(program, selected).cost == 3
    assert [d.change.value for d in plan(program, selected).proposed] == [-2, 40]
    with pytest.raises(ValueError, match="局内确认"):
        Use.model_validate({**ordinary.model_dump(), "step_inheritance": {
            **step, "choice_event_id": None,
        }})
    step.update(history=freeze_burst_history(program, ordinary, (), complete=False).burst_history)
    unknown = Use.model_validate({**ordinary.model_dump(), "step_inheritance": step})
    assert preview_cost(program, unknown).cost is None
    assert preview_attack(program, unknown, _context()).missing_parts == ["burst_history"]


@pytest.mark.parametrize("complete", [True, False])
def test_empty_known_history_is_zero_and_incomplete_is_never_zero(complete):
    program = burst_program()
    use = freeze_burst_history(program, burst_use(), (), complete=complete)
    if complete:
        assert preview_cost(program, use).cost == 5
        assert [d.change.value for d in plan(program, use).proposed] == [0, 0, 0]
    else:
        assert preview_cost(program, use).cost is None
        assert preview_attack(program, use, _context()).missing_parts == ["burst_history"]


@pytest.mark.parametrize("active", [False, None])
def test_burst_timing_is_separate_from_team_history(active):
    program = burst_program()
    use = burst_use(conditions=dict(burst_active=active, external_cost_delta=0))
    assert not plan(program, use).proposed
    assert (preview_cost(program, use).cost == 5) if active is False else (
        preview_cost(program, use).cost is None
    )
    if active is False:
        assert capture_burst(program, use, "event") == ()
    else:
        with pytest.raises(MissingFact):
            capture_burst(program, use, "event")


@pytest.mark.parametrize("update", [
    {"battle_id": "other"}, {"side": "enemy"}, {"turn": 3},
    {"action_id": "attack2"}, {"source_id": "attack"},
    {"value": 9}, {"definition_digest": "0" * 64}, {"branch": "inherit_use_count"},
])
def test_rejects_foreign_future_recursive_or_modified_sources(update):
    program = burst_program()
    fact = history_effects(program)[0].model_copy(update=update)
    with pytest.raises(ValueError):
        freeze_burst_history(program, burst_use(), (fact,), complete=True)


def test_direct_trait_effect_is_not_reapplied_but_still_counts_as_one_kind():
    program = burst_program()
    use = burst_use("pulse", turn=1, form_id="bio_form")
    fact = next(f for f in capture_burst(program, use, "bio-event") if f.source_kind == "trait")
    current = freeze_burst_history(program, burst_use(form_id="bio_form"), (fact,), complete=True)
    proposed = plan(program, current).proposed
    assert [(d.branch, d.change.value) for d in proposed if d.definition_id == "attack"] == [
        ("inherit_power", 10), ("inherit_energy", 1), ("inherit_use_count", 0),
    ]
    assert preview_cost(program, current).cost == 4  # 基础5 + 种类1 - 直接生物电2。
    changed = burst_use(form_id="unrelated_form")
    changed = freeze_burst_history(program, changed, (fact,), complete=True)
    assert preview_cost(program, changed).cost == 4  # 无直接生物电，继承 -2。


def test_inherited_opponent_cost_requires_successful_completion_and_deduplication():
    program = burst_program()
    use = freeze_burst_history(program, burst_use(form_id="overload_form"),
                               history_effects(program), complete=True)
    assert not [
        d for d in plan(program, use).proposed if d.branch == "inherit_opponent_energy_cost"
    ]
    plain = freeze_burst_history(program, burst_use(skill_completion=None),
                                 history_effects(program), complete=True)
    decision = next(d for d in plan(program, plain).decisions
                    if d.branch == "inherit_opponent_energy_cost")
    assert decision.status == "unknown"
    assert not any(d.phase == "after_use" for d in plan(
        program, plain.model_copy(update={"skill_completion": "interrupted"}),
    ).proposed)


def test_repeat_use_may_see_previous_use_but_never_itself_or_later_use():
    program = burst_program()
    source = burst_use("pulse", turn=1, action_id="same")
    facts = capture_burst(program, source, "event1")
    later = burst_use(turn=1, action_id="same", use_index=2)
    assert freeze_burst_history(program, later, facts, complete=True).burst_history.effects
    with pytest.raises(ValueError):
        freeze_burst_history(program, later, (facts[0].model_copy(update={"use_index": 2}),),
                             complete=True)
    with pytest.raises(MissingFact):
        capture_burst(program, source.model_copy(update={"skill_completion": "interrupted"}), "x")


def threat_use(**kwargs):
    data = dict(trigger="turn_start", used_slot=None,
                history=dict(battle_id="battle", turn=2, complete=[], facts=[]),
                conditions=dict(entry=dict(entry_event_id="entry", entry_turn=1,
                                           elapsed_turns=1, entry_reason="switch")),
                threat_assessment=dict(battle_id="battle", owner_id="self", trait_id="attack",
                                       entry_event_id="entry", turn=2, lethal_threat=True,
                                       activated_this_entry=False))
    data.update(kwargs)
    return use_with(**data)


@pytest.mark.parametrize("text,count", [(WARNING, 1), (SEER, 2)])
def test_warning_and_seer_award_once_per_turn_and_stack_on_later_turns(text, count):
    program, use = candidate(text, trait=True), threat_use()
    result = plan(program, use)
    assert len(result.proposed) == count
    assert result.proposed[0].change.unit == "protected_flat_add"
    accepted = frozenset(d.key for d in result.proposed)
    retry = use.model_copy(update={"action_id": "retry", "use_index": 9})
    assert all(d.status == "duplicate" for d in plan(program, retry, accepted).decisions)
    data = use.model_dump()
    data["history"]["turn"] = 3
    data["threat_assessment"]["turn"] = 3
    data["conditions"]["entry"]["elapsed_turns"] = 2
    assert len(plan(program, Use.model_validate(data), accepted).proposed) == count
    data["threat_assessment"]["lethal_threat"] = False
    assert not plan(program, Use.model_validate(data)).proposed


@pytest.mark.parametrize("text", [WARNING, SEER, SENTRY])
@pytest.mark.parametrize("missing", ["threat_assessment", "lethal_threat"])
def test_threat_unknown_never_assumes_known_enemy_skill_or_damage(text, missing):
    program, data = candidate(text, trait=True), threat_use().model_dump()
    if missing == "threat_assessment":
        data[missing] = None
    else:
        data["threat_assessment"][missing] = None
    result = plan(program, Use.model_validate(data))
    assert not result.proposed and any(d.status == "unknown" for d in result.decisions)


def test_sentry_latches_until_exit_and_uses_whole_action_event_not_each_use():
    program, use = candidate(SENTRY, trait=True), threat_use()
    decision = plan(program, use).proposed[0]
    activated = confirm_sentry_activation(program, use, decision)
    assert not plan(program, activated).proposed
    with pytest.raises(ValueError):
        confirm_sentry_activation(program, use, replace(decision, key="forged"))
    with pytest.raises(ValueError):
        confirm_sentry_activation(program, use, decision, applied=frozenset([decision.key]))
    event = dict(event_id="finished", owner_id="self", subject="actor", subject_id="self",
                 kind="action_finished")
    reaction = activated.model_dump()
    reaction.update(trigger="reaction", reaction=event)
    reaction["conditions"]["actor_alive_after_use"] = True
    result = plan(program, Use.model_validate(reaction))
    assert result.proposed[0].change.unit == "request_leave"
    accepted = frozenset([result.proposed[0].key])
    reaction.update(action_id="retry", use_index=2)
    assert plan(program, Use.model_validate(reaction), accepted).decisions[0].status == "duplicate"
    # 被困住不会撤销激活，下一回合不再增加速度，行动结束仍可尝试离场。
    reaction["history"]["turn"] = reaction["threat_assessment"]["turn"] = 3
    reaction["conditions"]["entry"]["elapsed_turns"] = 2
    reaction["reaction"]["event_id"] = "next-finished"
    assert plan(program, Use.model_validate(reaction), accepted).proposed
    reaction.update(trigger="turn_start", reaction=None)
    assert not plan(program, Use.model_validate(reaction)).proposed
    reaction["threat_assessment"]["activated_this_entry"] = False
    reaction["threat_assessment"]["entry_event_id"] = "new-entry"
    reaction["conditions"]["entry"].update(
        entry_event_id="new-entry", entry_turn=3, elapsed_turns=0
    )
    assert plan(program, Use.model_validate(reaction)).proposed


@pytest.mark.parametrize("field,value", [("turn", 1), ("entry_event_id", "old"),
                                        ("owner_id", "other"), ("trait_id", "other")])
def test_rejects_stale_or_foreign_threat_context(field, value):
    data = threat_use().model_dump()
    data["threat_assessment"][field] = value
    with pytest.raises(ValueError):
        plan(candidate(WARNING, trait=True), Use.model_validate(data))


def test_compiler_rejects_partial_inheritance_and_partial_sentry():
    for program in (candidate(THUNDER), candidate(SENTRY, trait=True)):
        data = program.rules.payload()
        data["definitions"][0]["branches"].pop()
        with pytest.raises(ValueError):
            compile_rules(encode(data))


def test_burst_totals_match_existing_formal_inheritance(monkeypatch):
    from app.services.battle_service import BattleService

    program = burst_program()
    facts = history_effects(program)
    use = freeze_burst_history(program, burst_use(), facts, complete=True)
    effects = []
    for f in facts:
        name = {
            "power": "burst_power", "energy": "burst_energy",
            "use_count": "burst_use_count",
            "opponent_energy_cost": "burst_opponent_energy_cost",
        }[f.field]
        effects.append(dict(effect_key=f"{f.source_kind}:{f.source_id}:{f.field}:{f.value}",
                            modifier_type=name, field=f.field, value=f.value,
                            power_add=f.value if f.field == "power" else 0,
                            energy_cost_delta=f.value if f.field == "energy" else 0,
                            use_count_delta=f.value if f.field == "use_count" else 0))
    service = BattleService(None)
    monkeypatch.setattr(service, "_collect_triggered_burst_effects", lambda **kwargs: effects)
    # 正式查询入口已去重，这里模拟该契约后进行双向数值对照。
    monkeypatch.setattr(service, "_collect_triggered_burst_effects",
                        lambda **kwargs: service._dedupe_burst_effects(effects))
    formal = service._burst_inheritance(
        "battle", "self", "self", SimpleNamespace(
            skill_id="rocom_skill_a6bfdb6f16", damage_rule_json="{}"), True, 2, [],
    )
    outputs = {d.branch: d.change.value for d in plan(program, use).proposed}
    assert (formal["power_add"], formal["energy_cost_delta"], formal["use_count_delta"]) == (
        outputs["inherit_power"], outputs["inherit_energy"], outputs["inherit_use_count"],
    )
