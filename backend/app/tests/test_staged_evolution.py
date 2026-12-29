"""伤害前实际状态、非入场应对变身与整局进度的独立回归。"""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from app.battle_engine.attack import preview_attack
from app.battle_engine.compiler import compile_rules
from app.battle_engine.growth import accepted_growth
from app.battle_engine.planner import plan
from app.battle_engine.replay import _summary, record_preview
from app.battle_engine.response_evolution import accept_response_evolution
from app.battle_engine.schema import ActionFacts, History, ResponseProgress, Use
from app.battle_engine.staged_effects import confirm_pre_damage_effect
from app.battle_engine.successor import queue_successor_benefit, receive_successor_benefit
from app.services.data_packages.archive import digest, encode
from app.services.rule_tuning_service import _parameters
from app.tests.test_season_rules import _context
from app.tests.test_supplement_rules import candidate, use_with

CANDY = "造成物伤，自己获得萌化：本次技能威力+60。"


def candy_use():
    return use_with(history=History(battle_id="battle", turn=2, complete=(), facts=()))


def resolve_candy(program, use, layers):
    request = next(d for d in plan(program, use).proposed
                   if d.change.unit == "request_before_damage_layers")
    return confirm_pre_damage_effect(program, use, request, event_id="attempt", added_layers=layers)


@pytest.mark.parametrize("added,power", [(0, 30), (1, 90)])
def test_candy_waits_for_actual_result_and_only_changes_current_power(added, power):
    program, use = candidate(CANDY), candy_use()
    original = use.model_dump()
    assert preview_attack(program, use, _context()).missing_parts == ["pre_damage_effect_result"]
    resolved = resolve_candy(program, use, added)
    result = plan(program, resolved)
    assert result.decisions[0].status == "skipped"
    assert result.decisions[1].status == ("proposed" if added else "skipped")
    attack = preview_attack(program, resolved, _context())
    assert attack.explanation["rule_resolution_details"]["season_rules"]["power"] == power
    assert use.model_dump() == original
    assert not accepted_growth(result, frozenset(d.key for d in result.proposed))
    # 下一次使用必须重新确认，之前的萌化不算本次新增。
    next_use = Use.model_validate({**use.model_dump(), "use_index": 2,
                                  "conditions": {"actor_cute_layers": 2}})
    assert preview_attack(program, next_use, _context()).missing_parts


@pytest.mark.parametrize("layers", [-1, 2, True, 1.0])
def test_candy_rejects_invalid_actual_layers(layers):
    with pytest.raises(ValidationError):
        resolve_candy(candidate(CANDY), candy_use(), layers)


@pytest.mark.parametrize("field,value", [
    ("battle_id", "other"), ("action_id", "other"), ("use_index", 2),
    ("turn", 1), ("actor_id", "other"), ("target_id", "enemy"),
    ("slot_id", "other"), ("skill_id", "other"),
])
def test_staged_result_cannot_move_to_another_use(field, value):
    program = candidate(CANDY)
    data = resolve_candy(program, candy_use(), 1).model_dump()
    data["pre_damage_effects"][0][field] = value
    with pytest.raises(ValidationError, match="来源或目标"):
        Use.model_validate(data)


def test_staged_result_versions_duplicates_and_history_are_checked():
    program, use = candidate(CANDY), candy_use()
    resolved = resolve_candy(program, use, 1)
    data = resolved.model_dump()
    data["pre_damage_effects"] = (*data["pre_damage_effects"], data["pre_damage_effects"][0])
    with pytest.raises(ValidationError, match="重复"):
        Use.model_validate(data)
    data = resolved.model_dump()
    data["pre_damage_effects"][0]["version"] = "other"
    with pytest.raises(ValueError, match="规则版本"):
        plan(program, Use.model_validate(data))
    data = resolved.model_dump()
    data["history"]["facts"] = [dict(event_id="attempt", turn=2, actor_id="self",
                                    kind="skill_used", subject="attack", amount=1)]
    with pytest.raises(ValidationError, match="行动前历史"):
        Use.model_validate(data)
    request = plan(program, use).proposed[0]
    with pytest.raises(ValueError, match="尚未确认"):
        confirm_pre_damage_effect(program, resolved, request, event_id="again", added_layers=1)
    with pytest.raises(ValueError, match="尚未确认"):
        confirm_pre_damage_effect(program, use, request, event_id="again", added_layers=1,
                                  applied=frozenset([request.key]))
    with pytest.raises(ValueError, match="尚未确认"):
        confirm_pre_damage_effect(program, use, replace(request, target="enemy"),
                                  event_id="again", added_layers=1)


def test_staged_result_failed_and_positive_evidence_cannot_conflict():
    program = candidate(CANDY)
    data = resolve_candy(program, candy_use(), 0).model_dump()
    data["confirmed_effects"] = [dict(event_id="attempt", turn=2, actor_id="self",
                                      target_id="self", kind="effect_added",
                                      subject="effect_cute_regression", amount=1)]
    with pytest.raises(ValidationError, match="矛盾"):
        Use.model_validate(data)


def test_candy_has_no_after_use_application_and_preserves_manual_final_power():
    program, use = candidate(CANDY), candy_use()
    assert all(b.branch.phase == "on_use" for b in program.branches)
    interrupted = use.model_copy(update={"skill_completion": "interrupted"})
    assert not plan(program, interrupted).proposed
    assert preview_attack(program, interrupted, _context()).missing_parts == ["skill_interrupted"]
    resolved = resolve_candy(program, use, 1)
    attack = preview_attack(program, resolved, _context().model_copy(update={"display_power": 123}))
    assert attack.explanation["display_power"] == "123"
    # 仅暴露独立威力参数，成对层数不开放单边编辑。
    assert [(p.field, p.value) for p in _parameters(program.rules.definitions[0], {})
            if p.branch] == [("power", 60)]


@pytest.mark.parametrize("mutation", ["missing", "target", "layers", "trait"])
def test_staged_pair_is_strictly_compiled(mutation):
    data = candidate(CANDY).rules.payload()
    definition = data["definitions"][0]
    if mutation == "missing":
        definition["branches"].pop()
    elif mutation == "target":
        definition["branches"][0]["target"] = "opponent"
    elif mutation == "layers":
        definition["branches"][0]["params"]["layers"] = 2
    else:
        definition.update(kind="trait", elf_ids=["form"])
        definition["provenance"]["basis"] = None
        for b in definition["branches"]:
            b["listen"] = "actor"
    with pytest.raises(ValueError, match="成对绑定|不支持此目标|特性没有来源技能槽"):
        compile_rules(encode(data))


def evolution(category="防御", threshold=2):
    data = candidate(f"{category}技能应对{threshold}次后，回满能量和生命，变为棋绮后。",
                     trait=True).rules.payload()
    data["definitions"][0]["branches"][0]["params"]["target_forms"] = {"form": "queen"}
    return compile_rules(encode(data))


def evolution_use(program, *, count=0, category="defense", **updates):
    return use_with(
        history=History(battle_id="battle", turn=2, complete=(), facts=()),
        response_progress=ResponseProgress(battle_id="battle", owner_id="self",
                                          trait_id=program.rules.definitions[0].id,
                                          count=count, transformed=False),
        conditions=ActionFacts(skill_category=category, actor_alive_after_use=True),
        response="attack", skill_completion="completed", **updates,
    )


def test_defense_response_count_survives_switch_and_evolution_is_not_entry():
    program = evolution()
    use = evolution_use(program)
    first = plan(program, use).proposed[0]
    assert first.change.value == 1 and first.change.unit == "persistent_response_progress"
    record = accept_response_evolution(program, use, first)
    assert not record.restore_hp and not record.restore_energy and not record.reenter
    # 离场后仍使用同一个原精灵整局计数，入场编号变化不重置。
    returned = Use.model_validate({**use.model_dump(), "action_id": "returned",
                                  "response_progress": record.after})
    second = plan(program, returned).proposed[0]
    final = accept_response_evolution(program, returned, second)
    assert final.after.count == 2 and final.after.transformed
    assert final.target_form == "queen"
    assert final.restore_hp and final.restore_energy and not final.reenter
    assert use.response_progress.count == 0
    repeated = returned.model_copy(update={"response_progress": final.after})
    assert not plan(program, repeated).proposed
    assert plan(program, use, frozenset([first.key])).decisions[0].status == "duplicate"
    with pytest.raises(ValueError, match="有效应对"):
        accept_response_evolution(program, use, first, applied=frozenset([first.key]))


@pytest.mark.parametrize("label,category", [("攻击", "physical"), ("攻击", "magic"),
                                           ("状态", "status")])
def test_attack_and_status_evolve_on_first_qualified_response(label, category):
    program = evolution(label, 1)
    use = evolution_use(program, category=category)
    assert plan(program, use).proposed[0].change.unit == "request_response_evolution"
    # 应对的敌招类别不是自身技能类别。
    use = use.model_copy(update={"conditions": ActionFacts(skill_category="defense",
                                                          actor_alive_after_use=True)})
    assert not plan(program, use).proposed


@pytest.mark.parametrize("update,status", [
    ({"response": None}, "unknown"), ({"response": "failed"}, "skipped"),
    ({"skill_completion": "unknown"}, "unknown"),
    ({"skill_completion": "interrupted"}, "skipped"),
    ({"conditions": None}, "unknown"), ({"response_progress": None}, "unknown"),
])
def test_evolution_does_not_guess_missing_or_failed_facts(update, status):
    program = evolution("攻击", 1)
    use = evolution_use(program, category="physical").model_copy(update=update)
    assert plan(program, use).decisions[0].status == status


def test_evolution_rejects_foreign_progress_and_unknown_previous_transformation():
    program = evolution()
    use = evolution_use(program, count=2)
    assert plan(program, use).decisions[0].status == "unknown"
    data = use.model_dump()
    data["response_progress"]["owner_id"] = "other"
    with pytest.raises(ValidationError, match="本局当前"):
        Use.model_validate(data)
    data = use.model_dump()
    data["response_progress"]["trait_id"] = "other"
    with pytest.raises(ValueError, match="持有者"):
        plan(program, Use.model_validate(data))


def test_new_optional_facts_do_not_change_old_record_summary():
    program, use = candidate("造成物伤。"), use_with()
    result, record = record_preview(program, use)
    # 直接以原摘要结构构造，缺省的新字段不参与旧记录摘要。
    from dataclasses import asdict

    before = use.model_dump(mode="json")
    for key in ("conditions", "hit_index", "hit_count", "hit_result", "skill_completion",
                "target_poison_immunity", "opponent_action", "choices", "transmission",
                "rule_facts", "reaction", "lethal_damage", "trait_profile",
                "pre_damage_effects", "response_progress", "burst_history", "threat_assessment",
                "step_inheritance", "grant_sources", "morphed_slots", "buff_gain",
                "entry_skill_copy", "used_slot_position"):
        before.pop(key)
    assert record.decision_digest == digest(encode(dict(
        before=before, decisions=[asdict(d) for d in result.decisions], pending=result.pending,
    ))) == _summary(result)


SUCCESSORS = [
    ("离场后，更换入场的精灵回复20%生命且免疫寄生。", 20, None, "effect_leech_seed"),
    ("离场后，更换入场的精灵获得双防+20%且免疫冻结。", 0, "dual_defense", "effect_freeze"),
    ("离场后，更换入场的精灵获得双攻+20%且免疫灼烧。", 0, "dual_attack", "effect_burn"),
]


def entry_use():
    return use_with(
        trigger="entry", used_slot=None, actor_id="ally", form_id="allyform", action_id="entry",
        history=History(battle_id="battle", turn=2, complete=(), facts=()),
        conditions=ActionFacts(entry=dict(entry_turn=2, elapsed_turns=0, entry_reason="switch",
                                          entry_event_id="entry")),
    )


def exit_ticket(text):
    program = candidate(text, trait=True)
    use = use_with(trigger="exit", used_slot=None, action_id="exit",
                   history=History(battle_id="battle", turn=2, complete=(), facts=()))
    decision = plan(program, use).proposed[0]
    return program, use, decision, queue_successor_benefit(program, use, decision)


@pytest.mark.parametrize("text,heal,stat,immunity", SUCCESSORS)
def test_successor_benefit_waits_for_same_side_replacement_and_has_ordinary_stats(
    text, heal, stat, immunity,
):
    program, use, decision, ticket = exit_ticket(text)
    entry = entry_use()
    result = receive_successor_benefit(program, ticket, entry, predecessor_exit_event_id="exit")
    assert result.recipient_id == "ally" and result.entry_event_id == "entry"
    assert result.heal_percent == heal and result.stat == stat and result.immunity == immunity
    assert result.stat_removable and result.stat_stealable and result.stat_transferable
    assert not result.immunity_transferable and result.expires_on_exit
    assert result.stat_percent == (20 if stat else 0)
    assert len(plan(program, use).proposed) == 1
    assert not plan(program, use_with()).proposed
    assert len(_parameters(program.rules.definitions[0], {})) == 1
    # 离场事件的 use_index 没有新的技能使用含义，不允许借此重复生成凭据。
    retry = use.model_copy(update={"use_index": 2})
    assert plan(program, retry, frozenset([decision.key])).decisions[0].status == "duplicate"
    with pytest.raises(ValueError, match="已经接收"):
        receive_successor_benefit(program, ticket, entry, predecessor_exit_event_id="exit",
                                  consumed=frozenset([ticket.decision_key]))
    with pytest.raises(ValueError, match="尚未接受"):
        queue_successor_benefit(program, use, decision, applied=frozenset([decision.key]))


@pytest.mark.parametrize("update", [
    {"side": "enemy"}, {"battle_id": "other", "history": None}, {"actor_id": "self"},
    {"confirmed": False}, {"conditions": None}, {"trigger": "exit"},
    {"conditions": ActionFacts(entry=dict(entry_turn=2, elapsed_turns=0,
                                           entry_reason="return", entry_event_id="return"))},
])
def test_successor_rejects_wrong_side_owner_entry_and_automatic_return(update):
    program, _, _, ticket = exit_ticket(SUCCESSORS[0][0])
    with pytest.raises(ValueError, match="完整确认|相邻事件"):
        receive_successor_benefit(program, ticket, entry_use().model_copy(update=update),
                                  predecessor_exit_event_id="exit")


def test_successor_rejects_unlinked_or_tampered_ticket():
    program, _, _, ticket = exit_ticket(SUCCESSORS[0][0])
    with pytest.raises(ValueError, match="相邻事件"):
        receive_successor_benefit(program, ticket, entry_use(), predecessor_exit_event_id="wrong")
    forged = ticket.model_copy(update={"benefit": ticket.benefit.model_copy(
        update={"heal_percent": 100},
    )})
    with pytest.raises(ValueError, match="原离场快照"):
        receive_successor_benefit(program, forged, entry_use(), predecessor_exit_event_id="exit")
    with pytest.raises(ValueError, match="规则版本"):
        receive_successor_benefit(program, ticket.model_copy(update={"fingerprint": "other"}),
                                  entry_use(), predecessor_exit_event_id="exit")
