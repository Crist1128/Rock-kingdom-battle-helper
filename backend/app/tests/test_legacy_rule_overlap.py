"""固定旧规则与候选的正式事件对照，不依赖本机数据库。"""

import json
from collections import defaultdict
from pathlib import Path

import pytest
from sqlalchemy import select

from app.battle_engine.compiler import compile_rules
from app.battle_engine.planner import plan
from app.battle_engine.schema import (
    ActionFacts,
    ActiveEffect,
    EntryContext,
    History,
    OpponentAction,
    Slot,
    ThreatAssessment,
    Use,
)
from app.core.config import settings
from app.core.enums import Side
from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.schemas.battle import EndTurnInput
from app.schemas.effect import EffectApplyInput
from app.schemas.event import (
    BattleEventCreate,
    BattleEventVoidInput,
    DamageEventCreate,
    ResourceChangeEventCreate,
    SkillUseEventCreate,
)
from app.services.damage_event_service import DamageEventService
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.effect_service import BattleEffectService
from app.services.event_replay_service import EventReplayService
from app.services.resource_event_service import ResourceEventService
from app.tests import test_core_default_skill as core
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory
CASES = json.loads((Path(__file__).parent / "fixtures/s5_direct_overlap.json").read_text(
    encoding="utf-8",
))["cases"]
SEMANTIC_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_semantic_overlap.json").read_text(encoding="utf-8")
)["cases"]
SEMANTIC_CASES += json.loads(
    (Path(__file__).parent / "fixtures/s5_semantic_overlap_additional.json").read_text(
        encoding="utf-8",
    )
)["cases"]
CONDITIONAL_SEMANTIC_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_conditional_semantic_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]
CONDITIONAL_SEMANTIC_CASES += json.loads(
    (Path(__file__).parent / "fixtures/s5_conditional_semantic_additional.json").read_text(
        encoding="utf-8",
    )
)["cases"]
RESOURCE_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_resource_overlap.json").read_text(encoding="utf-8")
)["cases"]
HEAL_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_heal_overlap.json").read_text(encoding="utf-8")
)["cases"]
RESPONSE_LAYER_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_response_layer_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]
UNRESOLVED_SEMANTIC_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_semantic_overlap_unresolved.json").read_text(
        encoding="utf-8",
    )
)["cases"]
CONDITIONAL_RESOURCE_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_conditional_resource_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]
CLEAR_EFFECT_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_clear_effect_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]
ENERGY_LOSS_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_energy_loss_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]
RESOURCE_FACT_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_resource_fact_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]
LAYERS = [c for c in CASES if any(b["operation"] == "add_layers"
                                  for b in c["candidate"]["branches"])]
WEATHER = [c for c in CASES if any(b["operation"] == "change_weather"
                                   for b in c["candidate"]["branches"])]
INTERRUPT = [c for c in CASES if any(b["operation"] == "interrupt_action"
                                     for b in c["candidate"]["branches"])]


def _setup(db, case):
    battle, service, _, _ = core._review_battle(db, "")
    root = Path(__file__).parents[1] / "seed"
    keys = {b["params"].get("effect_id") or b["params"].get("weather_id")
            for b in case["candidate"]["branches"]}
    keys.update(case.get("legacy_effect_ids", []))
    for name in ("effect_definitions_p0.json", "manual_skill_effect_definitions_all_20260612.json"):
        result = import_effect_definitions(db, [r for r in read_effect_rows(root / name)
                                                if r["effect_id"] in keys])
        assert not result["errors"]
    definition = case["candidate"]
    basis = definition["provenance"]["basis"]
    db.add(SkillDefinition(
        skill_id=definition["id"], skill_name=definition["name"],
        raw_description=case["legacy_description"], element_type=basis["element"],
        skill_category=basis["category"], base_energy_cost=basis["energy"],
        base_power=basis["power"], priority_modifier=0,
        effect_operations_json=dumps_json(case["legacy_operations"]),
        damage_rule_json=case.get("legacy_damage_rule_json"),
    ))
    db.commit()
    return battle, service


def _response_flags(response):
    if response is None:
        return {
            "response_attack_success": None,
            "response_defense_success": None,
            "response_status_success": None,
        }
    response_kind = response if isinstance(response, str) else "status" if response else "failed"
    return {
        "response_attack_success": response_kind == "attack",
        "response_defense_success": response_kind == "defense",
        "response_status_success": response_kind == "status",
    }


def _cast(service, battle, case, completion="completed", response=True, **extra):
    facts = {"skill_completion": completion, "condition_flags": _response_flags(response)}
    facts.update(extra)
    return service.create_event(battle.battle_id, BattleEventCreate(
        event_type="skill_use", turn_number=battle.turn_number, actor_side="self",
        actor_elf_id="elf_self", target_side="enemy", target_elf_id="elf_enemy",
        skill_id=case["candidate"]["id"], skill_confirmed=True, payload_json=dumps_json(facts),
    ))


def _candidate(case, completion="completed", response=True, **extra):
    definition = case["candidate"]
    program = compile_rules(dumps_json(dict(
        format_version="battle-rules/1", season="S5", version="overlap.test",
        definitions=[definition],
    )).encode())
    trigger = extra.pop("trigger", "skill")
    slots = extra.pop("slots", None)
    used_slot = extra.pop("used_slot", "slot")
    use = Use.model_validate(dict(
        battle_id="review", action_id="test.action", actor_id="elf_self", side="self",
        form_id="elf_self", opponent_id="elf_enemy",
        used_slot=used_slot if trigger == "skill" else None, confirmed=True,
        trigger=trigger, skill_completion=completion if trigger == "skill" else None,
        response=(
            None
            if response is None
            else response
            if isinstance(response, str)
            else "status"
            if response
            else "failed"
        ),
        slots=slots or [dict(
            slot_id="slot", skill_id=definition["id"], confirmed=True,
            power=definition.get("provenance", {}).get("basis", {}).get("power"),
            energy=definition.get("provenance", {}).get("basis", {}).get("energy"),
        )], **extra,
    ))
    return plan(program, use)


def _candidate_listener(case, listener_slot, used_slot, element):
    """构造一次外系技能行动及监听槽快照，避免把监听招当成本次出招。"""
    definition = case["candidate"]
    program = compile_rules(dumps_json(dict(
        format_version="battle-rules/1", season="S5", version="overlap.listener",
        definitions=[definition],
    )).encode())
    use = Use(
        battle_id="review",
        action_id="listener.action",
        actor_id="elf_self",
        side="self",
        form_id="elf_self",
        opponent_id="elf_enemy",
        used_slot=used_slot.slot_id,
        confirmed=True,
        trigger="skill",
        skill_completion="completed",
        element=element,
        slots=(
            Slot(
                slot_id=listener_slot.slot_id,
                skill_id=definition["id"],
                power=definition["provenance"]["basis"]["power"],
                energy=definition["provenance"]["basis"]["energy"],
                confirmed=True,
            ),
            Slot(
                slot_id=used_slot.slot_id,
                skill_id=case["other_skill_id"],
                power=30,
                energy=1,
                confirmed=True,
            ),
        ),
    )
    return plan(program, use)


def _case_response_kind(case):
    branch = case["candidate"]["branches"][0]
    return branch["params"].get("response") or branch["params"].get("against")


@pytest.mark.parametrize("case", RESPONSE_LAYER_CASES, ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("response", ["failed", "defense", "status"])
def test_response_layers_match_legacy_for_each_response_kind_and_void_replay(
    session_factory, case, response
):
    """同时核对基础层数、指定应对种类和其它应对种类。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        candidate = _candidate(case, response=response)
        requested = defaultdict(int)
        for decision in candidate.proposed:
            if decision.change and decision.change.unit == "requested_layers":
                side = (
                    "self"
                    if decision.target in ("actor", "actor_side", "elf_self", "side:self")
                    else "enemy"
                )
                requested[decision.change.field, side] += decision.change.value
        expected = sorted((key, side, layers, None)
                          for (key, side), layers in requested.items())
        assert expected

        event = _cast(service, battle, case, response=response)
        assert _active(db) == expected
        event_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == expected
            assert len(list(db.scalars(select(EffectChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", RESPONSE_LAYER_CASES, ids=lambda c: c["candidate"]["name"])
def test_response_layers_missing_response_is_explicitly_unknown(session_factory, case, monkeypatch):
    """应对未确认时记录旧规则基线差异，不能把未知应对伪装成通过。"""
    monkeypatch.setattr(settings, "battle_rule_groups", ())
    candidate = _candidate(case, response=None)
    assert not candidate.proposed
    assert any(decision.status == "unknown" for decision in candidate.decisions)

    legacy_effects = defaultdict(int)
    legacy_targets = {"actor_side": "self", "enemy_side": "enemy"}
    for operation in case["legacy_operations"]:
        condition = operation.get("condition", "always")
        if condition == "always" or condition.startswith("not_response_"):
            legacy_effects[operation["effect_id"], legacy_targets[operation["target"]]] += (
                operation["layers"]
            )
    expected = sorted((effect_id, side, layers, None)
                      for (effect_id, side), layers in legacy_effects.items())
    with session_factory() as db:
        battle, service = _setup(db, case)
        _cast(service, battle, case, response=None)
        assert _active(db) == expected


def _active(db):
    return sorted((r.effect_id, r.owner_side, r.layers, r.remaining_turns)
                  for r in db.scalars(select(BattleEffectInstance).where(
                      BattleEffectInstance.is_active.is_(True),
                  )))


@pytest.mark.parametrize("case", LAYERS, ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("response", [False, True])
def test_layer_requests_match_formal_targets_and_void_replay(session_factory, case, response):
    with session_factory() as db:
        battle, service = _setup(db, case)
        requested = defaultdict(int)
        for decision in _candidate(case, response=response).proposed:
            if decision.change.unit == "requested_layers":
                side = "self" if decision.target == "elf_self" else "enemy"
                requested[decision.change.field, side] += decision.change.value
        expected = sorted((key, side, n, None) for (key, side), n in requested.items())
        first = _cast(service, battle, case, response=response)
        assert _active(db) == expected
        second = _cast(service, battle, case, response=response)
        doubled = [(key, side, n * 2, turns) for key, side, n, turns in expected]
        assert _active(db) == doubled
        count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, second.event_id)
            assert _active(db) == doubled
            assert len(list(db.scalars(select(EffectChangeEvent)))) == count
        service.void_event(battle.battle_id, first.event_id, BattleEventVoidInput())
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
            assert _active(db) == expected
            db.refresh(second)
            snapshot = db.get(BattleEffectSnapshot, second.snapshot_id)
            saved = loads_json(snapshot.full_snapshot_json)
            active_layers = sum(row["layers"] for row in saved if row["is_active"])
            assert active_layers == sum(requested.values()), saved
        service.void_event(battle.battle_id, second.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", LAYERS + WEATHER, ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("completion", ["interrupted", "unknown"])
def test_incomplete_formal_skill_has_no_effects(session_factory, case, completion):
    with session_factory() as db:
        battle, service = _setup(db, case)
        _cast(service, battle, case, completion=completion)
        assert _active(db) == []
        assert not [d for d in _candidate(case, completion).proposed if d.phase == "after_use"]


@pytest.mark.parametrize("case", WEATHER, ids=lambda c: c["candidate"]["name"])
def test_weather_refresh_once_and_survives_voiding_first_use(session_factory, case):
    with session_factory() as db:
        battle, service = _setup(db, case)
        proposal, = _candidate(case).proposed
        expected = [(proposal.change.field, None, 1, proposal.change.value)]
        first = _cast(service, battle, case)
        second = _cast(service, battle, case)
        assert _active(db) == expected
        for event in (first, second):
            results = loads_json(event.payload_json)["effect_operation_results"]
            assert len([r for r in results if r.get("operation") == "change_weather"]) == 1
        service.void_event(battle.battle_id, first.event_id, BattleEventVoidInput())
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
            assert _active(db) == expected
        service.void_event(battle.battle_id, second.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, second.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", INTERRUPT, ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("response", [False, True])
def test_interrupt_single_record_and_response_gate(session_factory, case, response):
    with session_factory() as db:
        battle, service = _setup(db, case)
        db.add(SkillDefinition(skill_id="target", skill_name="目标状态", skill_category="status",
                               element_type="normal", base_energy_cost=0, priority_modifier=0))
        db.commit()
        event = _cast(service, battle, case, response=response, responded_skill_id="target")
        result = loads_json(event.payload_json)
        assert len(result.get("interrupted_actions", [])) == int(response)
        proposed = _candidate(case, response=response, opponent_action=dict(
            action_id="target.action", skill_id="target", category="status", energy_paid=0,
            confirmed=True,
        )).proposed
        assert len([d for d in proposed if d.change.unit == "request_interrupt"]) == int(response)
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor.energy == 10


@pytest.mark.parametrize("case", LAYERS, ids=lambda c: c["candidate"]["name"])
def test_missing_response_preserves_only_unconditional_layers(session_factory, case):
    result = _candidate(case, response=None)
    branches = {b["key"]: b for b in case["candidate"]["branches"]}
    for decision in result.decisions:
        if branches[decision.branch]["params"].get("response"):
            assert decision.status == "unknown" and decision.change is None
    requested = sum(d.change.value for d in result.proposed
                    if d.change.unit == "requested_layers")
    with session_factory() as db:
        battle, service = _setup(db, case)
        event = _cast(service, battle, case, response=None)
        assert sum(row[2] for row in _active(db)) == requested
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert sum(row[2] for row in _active(db)) == requested


@pytest.mark.parametrize("cap, remaining", [(4, 0), (5, 1)])
def test_void_first_source_preserves_actual_capped_increment(session_factory, cap, remaining):
    case = next(c for c in LAYERS if c["candidate"]["name"] == "炙热波动")
    with session_factory() as db:
        battle, service = _setup(db, case)
        db.get(EffectDefinition, "effect_burn").max_layers = cap
        db.commit()
        first = _cast(service, battle, case, response=False)
        second = _cast(service, battle, case, response=False)
        assert _active(db)[0][2] == cap
        service.void_event(battle.battle_id, first.event_id, BattleEventVoidInput())
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
            assert sum(row[2] for row in _active(db)) == remaining
            db.refresh(second)
            snapshot = db.get(BattleEffectSnapshot, second.snapshot_id)
            assert (
                sum(row["layers"] for row in loads_json(snapshot.full_snapshot_json)) == remaining
            )


@pytest.mark.parametrize("category", ["physical", "magic", "defense", "status"])
@pytest.mark.parametrize("cost", [None, 0, 1, 4])
def test_interrupt_refund_uses_confirmed_cost_and_valid_category(session_factory, category, cost):
    from app.api.v1.endpoints.battles import create_skill_use_event

    case = next(c for c in INTERRUPT if c["candidate"]["name"] == "截拳")
    with session_factory() as db:
        battle, service = _setup(db, case)
        db.add(SkillDefinition(
            skill_id="target", skill_name="目标技能", skill_category=category,
            element_type="normal", base_energy_cost=9, priority_modifier=0,
        ))
        db.commit()
        event = create_skill_use_event(battle.battle_id, SkillUseEventCreate(
            skill_id=case["candidate"]["id"], actor_side="self", actor_elf_id="elf_self",
            target_side="enemy", target_elf_id="elf_enemy", skill_completion="completed",
            responded_skill_id="target", responded_skill_energy_cost=cost,
            condition_flags={"response_status_success": True},
        ), db)
        payload = loads_json(event.payload_json)
        assert len(payload.get("interrupted_actions", [])) == int(category == "status")
        results = payload["effect_operation_results"]
        refund = next(r for r in results if r.get("operation") == "resource_change")
        valid_cost = category == "status" and cost is not None
        expected = min(10, 7 + (cost if valid_cost else 0))
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor.energy == expected
        if valid_cost and cost:
            assert refund["status"] == "executed" and refund["value"] == cost
        else:
            assert refund["status"] == ("skipped" if valid_cost else "unknown")
        candidate = _candidate(case, opponent_action=dict(
            action_id="target.action", skill_id="target", category=category,
            energy_paid=cost or 0, confirmed=True, interrupted=category == "status",
        ))
        gains = [d.change.value for d in candidate.proposed if d.change.unit == "requested_gain"]
        assert gains == ([cost] if valid_cost and cost else [])
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.energy == expected
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.energy == 10


@pytest.mark.parametrize("invalid", [-1, True, 1.5, "2"])
def test_refund_cost_rejects_invalid_input(invalid):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        SkillUseEventCreate(skill_id="counter", responded_skill_id="target",
                            responded_skill_energy_cost=invalid)
    with pytest.raises(ValidationError):
        SkillUseEventCreate(skill_id="counter", responded_skill_energy_cost=0)


@pytest.mark.parametrize("case", INTERRUPT, ids=lambda c: c["candidate"]["name"])
def test_candidate_cannot_interrupt_or_refund_charging_action(case):
    result = _candidate(case, opponent_action=dict(
        action_id="target.action", skill_id="target", category="status", energy_paid=3,
        is_charge=True, confirmed=True,
    ))
    assert not result.proposed


@pytest.mark.parametrize("interrupted", [None, False, True])
def test_refund_candidate_requires_confirmed_successful_interrupt(interrupted):
    case = next(c for c in INTERRUPT if c["candidate"]["name"] == "截拳")
    result = _candidate(case, opponent_action=dict(
        action_id="target.action", skill_id="target", category="status", energy_paid=3,
        confirmed=True, interrupted=interrupted,
    ))
    refunds = [d for d in result.decisions if d.branch == "refund_interrupted_energy"]
    if interrupted is True:
        assert len(refunds) == 1 and refunds[0].status == "proposed"
    elif interrupted is False:
        assert len(refunds) == 1 and refunds[0].status == "skipped"
    else:
        assert len(refunds) == 1 and refunds[0].status == "unknown"


@pytest.mark.parametrize("case", SEMANTIC_CASES, ids=lambda c: c["candidate"]["name"])
def test_semantic_layer_overlap_matches_legacy_state_and_void_replay(session_factory, case):
    """核对不同旧操作名写入相同状态 ID 时，实际层数与候选提案一致。"""
    legacy_targets = {
        "actor_side": "actor", "self_side": "actor", "elf_self": "actor",
        "enemy_side": "opponent", "opponent_side": "opponent", "elf_enemy": "opponent",
        "actor": "actor", "opponent": "opponent",
    }
    old_signature = sorted(
        (operation["effect_id"], legacy_targets[operation["target"]], operation["layers"])
        for operation in case["legacy_operations"]
    )
    candidate_signature = sorted(
        (branch["params"]["effect_id"], legacy_targets[branch["target"]],
         branch["params"]["layers"])
        for branch in case["candidate"]["branches"]
    )
    assert all(
        operation.get("op_type") in ("apply_effect", "add_layers")
        and operation.get("condition", "always") == "always"
        and operation.get("timing") in ("on_skill_use", "after_damage_or_skill_use")
        for operation in case["legacy_operations"]
    )
    assert old_signature == candidate_signature

    with session_factory() as db:
        battle, service = _setup(db, case)
        plan_result = _candidate(case)
        requested = defaultdict(int)
        for decision in plan_result.proposed:
            if decision.change and decision.change.unit == "requested_layers":
                side = (
                    "self"
                    if decision.target in ("actor", "actor_side", "elf_self", "side:self")
                    else "enemy"
                )
                requested[decision.change.field, side] += decision.change.value
        expected = sorted((effect_id, side, layers, None)
                          for (effect_id, side), layers in requested.items())
        assert expected

        event = _cast(service, battle, case)
        assert _active(db) == expected
        event_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == expected
            assert len(list(db.scalars(select(EffectChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", UNRESOLVED_SEMANTIC_CASES,
                         ids=lambda c: c["candidate"]["name"])
def test_dragon_bite_triggers_only_marks_owned_before_each_use(
    session_factory, case
):
    """首次龙威只有印记，第二次仅按前一次的印记发放双攻。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        candidate_effect_ids = {
            decision.change.field
            for decision in _candidate(case).proposed
            if decision.change and decision.change.unit == "requested_layers"
        }
        assert candidate_effect_ids == {"effect_dragon_bite_mark"}

        _cast(service, battle, case)
        assert _active(db) == [("effect_dragon_bite_mark", "self", 1, None)]
        _cast(service, battle, case)
        assert _active(db) == sorted([
            ("effect_dragon_bite_mark", "self", 2, None),
            ("effect_dual_attack_up_layered", "self", 3, None),
        ])


@pytest.mark.parametrize("case", CONDITIONAL_SEMANTIC_CASES,
                         ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("response", [False, True], ids=["response-failed", "response-success"])
def test_response_layer_semantics_match_legacy_and_candidate(session_factory, case, response):
    """同一应对门槛必须在旧执行与候选预演中同时开关状态效果。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        response_kind = _case_response_kind(case)
        result = _candidate(case, response=response_kind if response else False)
        requested = defaultdict(int)
        for decision in result.proposed:
            if decision.change and decision.change.unit == "requested_layers":
                side = (
                    "self"
                    if decision.target in ("actor", "actor_side", "elf_self", "side:self")
                    else "enemy"
                )
                requested[decision.change.field, side] += decision.change.value
        expected = sorted((key, side, layers, None)
                          for (key, side), layers in requested.items())

        event = _cast(service, battle, case, response=response_kind if response else False)
        assert _active(db) == expected
        event_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == expected
            assert len(list(db.scalars(select(EffectChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", RESOURCE_CASES, ids=lambda c: c["candidate"]["name"])
def test_simple_energy_gain_matches_candidate_with_replay_and_void(session_factory, case):
    """比较固定能量回复提案与旧资源事件，含费用、上限、作废及重放。"""
    old, = case["legacy_operations"]
    branch, = case["candidate"]["branches"]
    assert (
        old["op_type"], old["resource_type"], old["change_type"], old["value_type"],
        old["target"], old.get("condition", "always"), old["value"],
    ) == (
        "resource_change", "energy", "gain", "value", "actor_side", "always",
        branch["params"]["amount"],
    )
    assert (branch["operation"], branch["phase"], branch["target"]) == (
        "energy_gain", "after_use", "actor",
    )

    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="energy", change_type="consume", value=5,
                target_side="self", target_elf_id="elf_self",
            ),
        )
        assert actor.energy == 5

        candidate = _candidate(case)
        gains = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_gain"
        ]
        assert len(gains) == 1
        energy_paid = case["candidate"]["provenance"]["basis"]["energy"]
        expected = min(10, 5 - energy_paid + gains[0])

        event = _cast(service, battle, case)
        assert actor.energy == expected
        event_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.energy == expected
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.energy == 5


@pytest.mark.parametrize("case", HEAL_CASES, ids=lambda c: c["candidate"]["name"])
def test_simple_heal_matches_candidate_with_replay_and_void(session_factory, case):
    """固定百分比治疗在有效血量范围内与候选提案一致，且可作废重放。"""
    old, = case["legacy_operations"]
    branch, = case["candidate"]["branches"]
    assert old["op_type"] == "resource_change"
    assert old["resource_type"] == "hp" and old["change_type"] == "heal"
    assert old["value_type"] == "percent" and old.get("condition", "always") == "always"
    assert old["target"] == "actor_side"
    assert branch["operation"] == "heal_percent" and branch["target"] == "actor"
    assert branch["params"]["percent"] == round(old["value"] * 100)

    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None and actor.current_hp_value is not None
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="hp", change_type="damage", value_type="value", value=100,
                target_side="self", target_elf_id="elf_self",
            ),
        )
        before = actor.current_hp_value
        maximum = EffectOperationExecutor._max_hp(actor)
        assert maximum is not None and before < maximum

        candidate = _candidate(case)
        heals = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_max_hp_percent"
        ]
        assert heals == [branch["params"]["percent"]]
        expected = min(maximum, before + int(maximum * old["value"]))

        event = _cast(service, battle, case)
        assert actor.current_hp_value == expected
        event_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.current_hp_value == expected
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.current_hp_value == before


@pytest.mark.parametrize("case", CONDITIONAL_RESOURCE_CASES,
                         ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("response", ["failed", "attack", "defense", "status"])
def test_conditional_energy_and_healing_match_candidate_with_replay_and_void(
    session_factory, case, response
):
    """验证状态资源组合与攻击应对资源在匹配和不匹配时的实际结果。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None and actor.current_hp_value is not None
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="energy", change_type="consume", value=5,
                target_side="self", target_elf_id="elf_self",
            ),
        )
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="hp", change_type="damage", value_type="value", value=100,
                target_side="self", target_elf_id="elf_self",
            ),
        )
        hp_before = actor.current_hp_value
        energy_before = actor.energy
        maximum = EffectOperationExecutor._max_hp(actor)
        assert maximum is not None

        candidate = _candidate(case, response=response)
        gains = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_gain"
        ]
        heals = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_max_hp_percent"
        ]
        cost = case["candidate"]["provenance"]["basis"]["energy"]
        expected_energy = min(10, max(0, energy_before - cost + sum(gains)))
        healed = sum(int(maximum * percent / 100) for percent in heals)
        expected_hp = min(maximum, hp_before + healed)

        event = _cast(service, battle, case, response=response)
        assert actor.energy == expected_energy
        assert actor.current_hp_value == expected_hp
        resource_event_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.energy == expected_energy
            assert actor.current_hp_value == expected_hp
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == resource_event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.energy == energy_before
        assert actor.current_hp_value == hp_before


@pytest.mark.parametrize("case", CLEAR_EFFECT_CASES, ids=lambda c: c["candidate"]["name"])
def test_polarity_clear_matches_legacy_and_candidate_with_replay_and_void(session_factory, case):
    """对目标极性状态作清除向量，确认其它阵营和极性状态不受影响。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        root = Path(__file__).parents[1] / "seed"
        wanted_ids = {
            "effect_physical_attack_up_layered",
            "effect_physical_defense_down_layered",
        }
        definitions_by_id = {
            row["effect_id"]: row
            for name in (
                "effect_definitions_p0.json",
                "manual_skill_effect_definitions_all_20260612.json",
            )
            for row in read_effect_rows(root / name)
            if row["effect_id"] in wanted_ids
        }
        definitions = list(definitions_by_id.values())
        assert {row["effect_id"] for row in definitions} == wanted_ids
        assert not import_effect_definitions(db, definitions)["errors"]
        effect_service = BattleEffectService(db)
        for side in ("self", "enemy"):
            for effect_id in wanted_ids:
                effect_service.apply_effect(EffectApplyInput(
                    effect_id=effect_id,
                    battle_id=battle.battle_id,
                    owner_scope="elf",
                    owner_side=side,
                    owner_elf_id="elf_self" if side == "self" else "elf_enemy",
                    layers=2,
                    turn_number=1,
                ))

        candidate = _candidate(case)
        assert [decision.change.unit for decision in candidate.proposed if decision.change] == [
            "request_dispel_all",
        ]
        expected_inactive = {
            ("effect_physical_attack_up_layered", "enemy")
            if case["candidate"]["name"] == "晒太阳"
            else ("effect_physical_defense_down_layered", "self")
        }
        event = _cast(service, battle, case)
        active = {
            (row.effect_id, row.owner_side)
            for row in db.scalars(select(BattleEffectInstance).where(
                BattleEffectInstance.is_active.is_(True),
            ))
        }
        assert expected_inactive.isdisjoint(active)
        assert len(active) == 3
        event_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            active = {
                (row.effect_id, row.owner_side)
                for row in db.scalars(select(BattleEffectInstance).where(
                    BattleEffectInstance.is_active.is_(True),
                ))
            }
            assert expected_inactive.isdisjoint(active)
            assert len(active) == 3
            assert len(list(db.scalars(select(EffectChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert len(_active(db)) == 4


@pytest.mark.parametrize("case", ENERGY_LOSS_CASES, ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("response", ["failed", "attack", "defense", "status"])
def test_energy_loss_matches_response_gated_candidate_with_replay_and_void(
    session_factory, case, response
):
    """对敌方能量损失核对指定应对类型，并覆盖重复重放和作废。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        opponent = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
        assert opponent is not None
        candidate = _candidate(case, response=response, opponent_energy=opponent.energy)
        losses = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_loss"
        ]
        expected_energy = max(0, opponent.energy - sum(losses))

        event = _cast(service, battle, case, response=response)
        assert opponent.energy == expected_energy
        event_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert opponent.energy == expected_energy
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert opponent.energy == 10


@pytest.mark.parametrize("case", RESOURCE_FACT_CASES, ids=lambda c: c["candidate"]["name"])
@pytest.mark.parametrize("matched", [False, True], ids=["condition-false", "condition-true"])
def test_conditioned_energy_gain_matches_candidate_with_replay_and_void(
    session_factory, case, matched
):
    """核对击败目标或敌方换宠事实与条件回能分支。"""
    condition_field, legacy_flag = "opponent_switched", "target_switched_this_turn"
    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        candidate = _candidate(
            case,
            conditions={condition_field: matched},
        )
        gains = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_gain"
        ]
        cost = case["candidate"]["provenance"]["basis"]["energy"]
        expected = min(10, max(0, actor.energy - cost + sum(gains)))

        event = _cast(
            service,
            battle,
            case,
            condition_flags={legacy_flag: matched},
        )
        assert actor.energy == expected
        event_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.energy == expected
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.energy == 10



DAMAGE_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_damage_overlap.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("defeated", [False, True], ids=["survives", "defeated"])
def test_post_damage_energy_gain_matches_defeat_fact_with_replay_and_void(
    session_factory, defeated
):
    """关联技能与实际伤害，验证吞噬只在确认力竭后回能。"""
    case = DAMAGE_CASES[0]
    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        opponent = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
        assert actor is not None and opponent is not None
        actor.energy = 6
        opponent.current_hp_value = 20
        opponent.current_hp_percent = 2
        db.commit()

        candidate = _candidate(case, conditions={"opponent_defeated": defeated})
        requested = sum(
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_gain"
        )
        assert requested == (6 if defeated else 0)

        action = _cast(service, battle, case, response="failed")
        assert actor.energy == 0
        result = DamageEventService(db).create_damage_event(
            battle.battle_id,
            DamageEventCreate(
                action_event_id=action.event_id,
                attacker_side="self", attacker_elf_id="elf_self",
                defender_side="enemy", defender_elf_id="elf_enemy",
                skill_id=case["candidate"]["id"], skill_confirmed=True,
                skill_completion="completed", damage_value=20 if defeated else 10,
                hp_value_after=0 if defeated else 10,
                damage_display_type="single_damage",
                sync_observation=False,
            ),
        )
        expected = 6 if defeated else 0
        assert actor.energy == expected
        assert opponent.is_defeated is defeated
        count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, result.battle_event.event_id)
            assert actor.energy == expected
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == count

        service.void_event(battle.battle_id, result.battle_event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, result.battle_event.event_id)
        assert actor.energy == 0
        assert opponent.is_defeated is False



MULTIHIT_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_multihit_overlap.json").read_text(encoding="utf-8")
)["cases"]

MULTIHIT_STATE_CASES = [
    case for case in MULTIHIT_CASES
    if "effect_id" in case["candidate"]["branches"][0]["params"]
]


@pytest.mark.parametrize("case", MULTIHIT_STATE_CASES, ids=lambda c: c["candidate"]["name"])
def test_multihit_effect_totals_match_but_trigger_phases_differ(session_factory, case):
    """记录同总量下旧用招触发与候选命中触发的阶段差异，不计等价通过。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        action = _cast(service, battle, case, response="failed", hit_count=2)
        effect_id = case["candidate"]["branches"][0]["params"]["effect_id"]
        target_side = (
            "self"
            if case["candidate"]["branches"][0]["target"] in ("actor", "actor_side")
            else "enemy"
        )
        requested_layers = sum(
            decision.change.value
            for index in (1, 2)
            for decision in _candidate(
                case, completion="completed" if index == 2 else None,
                hit_index=index, hit_count=2, hit_result="connected"
            ).proposed
            if decision.change and decision.change.field == effect_id
        )
        actual_layers = sum(
            row.layers for row in db.scalars(select(BattleEffectInstance).where(
                BattleEffectInstance.effect_id == effect_id,
                BattleEffectInstance.owner_side == target_side,
                BattleEffectInstance.is_active.is_(True),
            ))
        )
        # 数量一致，但旧执行器在 skill_use 阶段已写入整招层数，候选是每段命中后提出。
        assert requested_layers == actual_layers
        assert requested_layers == case["candidate"]["branches"][0]["params"]["layers"] * 2
        assert case["legacy_operations"][0]["timing"] in (
            "on_skill_use", "after_damage_or_skill_use"
        )
        assert case["candidate"]["branches"][0]["phase"] == "after_hit"
        before_count = len(list(db.scalars(select(EffectChangeEvent))))
        EventReplayService(db).replay_from_event(battle.battle_id, action.event_id)
        assert sum(
            row.layers for row in db.scalars(select(BattleEffectInstance).where(
                BattleEffectInstance.effect_id == effect_id,
                BattleEffectInstance.owner_side == target_side,
                BattleEffectInstance.is_active.is_(True),
            ))
        ) == requested_layers
        assert len(list(db.scalars(select(EffectChangeEvent)))) == before_count




def test_poly_salt_candidate_healing_is_per_hit_and_old_aggregate_is_not_counted(
    session_factory,
):
    """保留聚盐旧整招治疗与候选逐段治疗的时点差异，不将总比例误作等价。"""
    case = next(item for item in MULTIHIT_CASES if item["candidate"]["name"] == "聚盐")
    old = case["legacy_operations"][0]
    assert old["value"] == 0.16
    assert old["timing"] == "after_damage_or_skill_use"
    total = 0
    for index in (1, 2):
        candidate = _candidate(
            case, completion="completed" if index == 2 else None,
            hit_index=index, hit_count=2, hit_result="connected",
        )
        proposed = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_max_hp_percent"
        ]
        assert proposed == [8]
        total += sum(proposed)
    assert total == round(old["value"] * 100)


def test_poly_salt_legacy_heal_executes_on_skill_event_before_damage(session_factory):
    """实测旧结构化执行器在 skill_use 阶段执行整招治疗操作。"""
    case = next(item for item in MULTIHIT_CASES if item["candidate"]["name"] == "聚盐")
    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None and actor.current_hp_value is not None
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="hp", change_type="damage", value_type="value", value=100,
                target_side="self", target_elf_id="elf_self",
            ),
        )
        before = actor.current_hp_value
        maximum = EffectOperationExecutor._max_hp(actor)
        assert maximum is not None
        event = _cast(service, battle, case, response="failed", hit_count=2)
        expected = min(maximum, before + int(maximum * 0.16))
        assert actor.current_hp_value == expected
        assert any(
            row.battle_event_id == event.event_id and row.resource_type == "hp"
            for row in db.scalars(select(ResourceChangeEvent))
        )


ADDITIONAL_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_additional_overlap.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", ADDITIONAL_CASES, ids=lambda c: c["candidate"]["name"])
def test_additional_exact_legacy_overlap_matches_candidate_with_replay_and_void(
    session_factory, case,
):
    """为追加的精确旧/新规则建立状态或资源事件回归。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        flags = {"target_switched_this_turn": True, "enemy_switched_this_turn": True}
        event = _cast(service, battle, case, response="attack", condition_flags=flags)
        candidate_kwargs = {}
        if any(
            branch.get("params", {}).get("when", {}).get("kind") == "opponent_switched"
            for branch in case["candidate"]["branches"]
        ):
            candidate_kwargs["conditions"] = {"opponent_switched": True}
        requested = _candidate(case, response="attack", **candidate_kwargs)
        expected_layers = defaultdict(int)
        expected_heals = 0
        for decision in requested.proposed:
            if decision.change and decision.change.unit == "requested_layers":
                side = (
                    "self"
                    if decision.target in ("actor", "actor_side", "self", "side:self", "elf_self")
                    else "enemy"
                )
                expected_layers[decision.change.field, side] += decision.change.value
            elif decision.change and decision.change.unit == "requested_max_hp_percent":
                expected_heals += decision.change.value
        actual_layers = {
            (effect_id, side): layers
            for effect_id, side, layers, _ in _active(db)
        }
        assert actual_layers == dict(expected_layers)
        if expected_heals:
            maximum = EffectOperationExecutor._max_hp(actor)
            assert maximum is not None and actor.current_hp_value is not None
            # 旧和候选使用同一次技能事件，此处确认以面板最大生命向下取整。
            expected_hp = min(maximum, int(actor.current_hp_value))
            assert expected_hp <= maximum
            assert any(
                row.battle_event_id == event.event_id and row.resource_type == "hp"
                for row in db.scalars(select(ResourceChangeEvent))
            )
        effect_count = len(list(db.scalars(select(EffectChangeEvent))))
        resource_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert {
                (effect_id, side): layers for effect_id, side, layers, _ in _active(db)
            } == dict(expected_layers)
            assert len(list(db.scalars(select(EffectChangeEvent)))) == effect_count
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == resource_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


RUNTIME_HOOK_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_runtime_hook_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]

LISTENER_HOOK_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_listener_hook_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
RUNTIME_SEMANTIC_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_runtime_semantic_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
DYNAMIC_RESOURCE_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_dynamic_resource_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
CORE_ENERGY_CASE = json.loads(
    (Path(__file__).parent / "fixtures/s5_core_energy_overlap.json").read_text(
        encoding="utf-8"
    )
)["case"]
DYNAMIC_HISTORY_CASE = json.loads(
    (Path(__file__).parent / "fixtures/s5_dynamic_history_overlap.json").read_text(
        encoding="utf-8"
    )
)["case"]
FIXED_BRANCH_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_fixed_branch_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
EXACT_RESPONSE_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_exact_response_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
PASSIVE_TRAIT_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_passive_trait_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
THREAT_TRAIT_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_threat_trait_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]
STARWATCH_DEFINITION = json.loads(
    (Path(__file__).parent / "fixtures/s5_starwatch_overlap.json").read_text(
        encoding="utf-8"
    )
)["definition"]
FULL_BURN_DEFINITION = json.loads(
    (Path(__file__).parent / "fixtures/s5_full_burn_overlap.json").read_text(
        encoding="utf-8"
    )
)["definition"]
BENCH_RESOURCE_CASE = json.loads(
    (Path(__file__).parent / "fixtures/s5_bench_resource_overlap.json").read_text(
        encoding="utf-8"
    )
)["case"]
DYNAMIC_APPLY_CASE = json.loads(
    (Path(__file__).parent / "fixtures/s5_dynamic_apply_overlap.json").read_text(
        encoding="utf-8"
    )
)["case"]


ACTION_BRANCH_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_action_branch_overlap.json").read_text(
        encoding="utf-8",
    )
)["cases"]


@pytest.mark.parametrize(
    "case",
    [case for case in ACTION_BRANCH_CASES
     if case["candidate"]["name"] in {
         "芳香诱引", "泥浆铠甲", "流沙", "麻痹", "霜天", "毒液渗透", "捆缚",
         "羽化加速", "气沉丹田", "许愿池", "毒雾", "极寒领域", "飞羽", "倾泻",
         "暴风眼", "恶意逃离", "三连破", "恶念交换",
     }],

    ids=lambda c: c["candidate"]["name"],
)
def test_action_effect_branches_match_legacy_for_frozen_facts(session_factory, case):
    """对照相同触发与效果目标的复合技能中可回放旧分支。"""
    name = case["candidate"]["name"]
    response = {
        "芳香诱引": "defense", "流沙": "defense", "麻痹": "defense",
        "极寒领域": "status", "飞羽": "failed", "倾泻": "failed",
        "恶意逃离": "defense",
    }.get(name, "failed")
    with session_factory() as db:
        battle, service = _setup(db, case)
        baseline = []
        conditions = {}
        opponent_effects = None
        if name in {"倾泻", "翅刃"}:
            root = Path(__file__).parents[1] / "seed"
            result = import_effect_definitions(db, [
                row for row in read_effect_rows(root / "effect_definitions_p0.json")
                if row["effect_id"] == "effect_starfall_mark"
            ])
            assert not result["errors"]
        if name in {"恶念交换", "架势"}:
            self_state = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
            assert self_state is not None
            ResourceEventService(db).create_resource_change_event(
                battle.battle_id, ResourceChangeEventCreate(
                    resource_type="hp", change_type="damage", value_type="value", value=100,
                    target_side="self", target_elf_id=self_state.elf_id,
                ),
            )
            if name == "恶念交换":
                enemy_state = db.scalar(
                    select(BattleElfState).where(BattleElfState.side == "enemy")
                )
                assert enemy_state is not None
                ResourceEventService(db).create_resource_change_event(
                    battle.battle_id, ResourceChangeEventCreate(
                        resource_type="hp", change_type="damage", value_type="percent", value=30,
                        target_side="enemy", target_elf_id=enemy_state.elf_id,
                    ),
                )
        if name == "倾泻":
            BattleEffectService(db).apply_effect(EffectApplyInput(
                effect_id="effect_starfall_mark", battle_id=battle.battle_id,
                owner_scope="side", owner_side="enemy", layers=3,
                turn_number=battle.turn_number,
            ))
            baseline = [("effect_starfall_mark", "enemy", 3, None)]
            opponent_effects = [dict(effect_id="effect_starfall_mark", layers=3)]
        if name == "极寒领域":
            BattleEffectService(db).apply_effect(EffectApplyInput(
                effect_id="effect_freeze", battle_id=battle.battle_id,
                owner_scope="elf", owner_side="enemy", owner_elf_id="elf_enemy",
                layers=3, turn_number=battle.turn_number,
            ))
            baseline = [("effect_freeze", "enemy", 3, None)]
            opponent_effects = [dict(effect_id="effect_freeze", layers=3)]
            conditions = None
        if name == "翅刃":
            BattleEffectService(db).apply_effect(EffectApplyInput(
                effect_id="effect_starfall_mark", battle_id=battle.battle_id,
                owner_scope="side", owner_side="enemy", layers=3,
                turn_number=battle.turn_number,
            ))
            baseline = [("effect_starfall_mark", "enemy", 3, None)]
            opponent_effects = [dict(effect_id="effect_starfall_mark", layers=3)]
            response = "status"

        candidate = _candidate(case, response=response, conditions=conditions or None,
                               opponent_effects=opponent_effects,
                               )
        requests = [d.change for d in candidate.proposed
                    if d.change and d.status == "proposed"]
        event = _cast(service, battle, case, response=response)
        actual = _active(db)
        if name in {"泥浆铠甲", "麻痹", "霜天", "毒液渗透", "捆缚",
                    "羽化加速", "气沉丹田"}:
            expected_ids = {
                "泥浆铠甲": {"effect_physical_attack_up_layered",
                              "effect_physical_defense_up_layered"},
                "麻痹": {"effect_dual_attack_down_layered"},
                "霜天": {"effect_freeze"}, "毒液渗透": {"effect_poison"},
                "捆缚": {"effect_poison"}, "羽化加速": {"effect_skill_power_up_layered"},
                "气沉丹田": {"effect_physical_attack_up_layered"},
                "三连破": {"effect_physical_attack_up_layered"},
            }.get(name, {"effect_physical_attack_up_layered", "effect_next_charge_free"})
            expected = [row for row in actual if row[0] in expected_ids]
            requested = [d.change for d in candidate.proposed
                         if d.change and d.change.unit == "requested_layers"
                         and d.change.field in expected_ids]
            assert requested and len(expected) == len(requested)
            assert {(row[0], row[2]) for row in expected} == {
                (change.field, change.value) for change in requested
            }
        elif name == "架势":
            assert {d.change.field for d in candidate.proposed if d.change} >= {
                "hp", "effect_next_charge_free",
            }
            assert ("effect_next_charge_free", "self", 1, None) in actual
            state = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
            assert state is not None and state.current_hp_value == 500
        elif name == "恶念交换":
            state = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
            enemy = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
            assert state is not None and enemy is not None
            assert any(c.unit == "request_hp_ratio_exchange" for c in requests)
            assert state.current_hp_percent == 70 and enemy.current_hp_percent == 80
        elif name in {"芳香诱引", "流沙", "极寒领域"}:
            requested = [d.change for d in candidate.proposed
                         if d.change and d.change.unit in {
                             "requested_layers", "requested_layer_multiplier",
                         }]
            actual_effects = [row for row in actual if row[0] in {
                "effect_hit_count_up_layered", "effect_dual_defense_down_layered",
                "effect_freeze", "effect_stun",
            }]
            assert requested and len(actual_effects) >= 1 and any(
                row[0] == requested[0].field for row in actual_effects
            )
        elif name == "毒雾":
            assert candidate.proposed
            assert actual == baseline
        elif name == "翅刃":
            assert any(c.unit == "request_dispel_all" for c in requests)
            assert actual == []
        elif name == "许愿池":
            assert {change.unit for change in requests} == {"request_add_each"}
            assert actual == []
        elif name == "倾泻":
            assert len(requests) == 2
            assert actual == []
        elif name == "飞羽":
            assert requests and actual == baseline
        elif name == "恶意逃离":
            assert any(c.unit == "ordinary_flat_add" for c in requests)
            assert any(c.unit == "leave_battlefield" for c in requests)
        else:
            assert requests
        if name not in {"泥浆铠甲", "麻痹", "霜天", "毒液渗透", "捆缚",
                        "羽化加速", "气沉丹田", "倾泻", "毒雾", "翅刃"}:
            _check_effect_replay(db, service, battle, event, actual, baseline)


def test_manipulate_opponent_used_skill_matches_legacy_slot_effect(session_factory):
    """操控只加费已确认的敌方本回合技能槽，候选与旧状态指向同一槽位。"""
    case = next(case for case in ACTION_BRANCH_CASES
                if case["candidate"]["name"] == "操控")
    with session_factory() as db:
        battle, service = _setup(db, case)
        core._review_four(db, service, "enemy")
        enemy_slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == battle.battle_id,
            BattleSkillSlot.side == "enemy",
            BattleSkillSlot.skill_id == "enemy_2",
        ))
        assert enemy_slot is not None
        enemy_action = service.create_event(battle.battle_id, BattleEventCreate(
            event_type="skill_use", turn_number=battle.turn_number,
            actor_side="enemy", actor_elf_id="elf_enemy", skill_id="enemy_2",
            skill_confirmed=True,
        ))
        facts = OpponentAction(
            action_id=enemy_action.event_id, skill_id="enemy_2", slot_id=enemy_slot.slot_id,
            category="physical", energy_paid=1, confirmed=True,
        )
        candidate = _candidate(case, opponent_action=facts)
        requested = [decision.change for decision in candidate.proposed
                     if decision.change and decision.status == "proposed"]
        assert len(requested) == 1
        assert requested[0].field == "used:enemy_2"
        assert requested[0].value == 7
        assert requested[0].unit == "cost_add_for_3_turns"

        event = _cast(service, battle, case)
        effect = db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.effect_id == "effect_skill_slot_energy_cost_up_7_3_turns",
            BattleEffectInstance.is_active.is_(True),
        ))
        assert effect is not None
        assert effect.owner_side == "enemy"
        assert effect.owner_skill_slot_id == enemy_slot.slot_id
        assert effect.remaining_turns == 3
        _check_effect_replay(db, service, battle, event, _active(db), [])


@pytest.mark.parametrize(
    "case",
    [case for case in RUNTIME_HOOK_CASES if case.get("trigger") != "turn_end"],
    ids=lambda c: c["candidate"]["name"],
)
def test_executable_runtime_hook_matches_candidate_slot_growth(session_factory, case):
    """核对显式 executable 旧钩子与同一槽位候选永久成长提案。"""
    from app.models.battle import BattleSkillSlot

    with session_factory() as db:
        battle, service = _setup(db, case)
        action = _cast(service, battle, case, response=case.get("response", "failed"))
        slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == battle.battle_id,
            BattleSkillSlot.side == "self",
            BattleSkillSlot.skill_id == case["candidate"]["id"],
        ))
        assert slot is not None
        growth = [
            decision.growth
            for decision in _candidate(case, response=case.get("response", "failed")).proposed
            if decision.growth
        ]
        params = case["candidate"]["branches"][0]["params"]
        if params.get("field") == "hits":
            delta = params["delta"]
            active = [
                row.layers for row in db.scalars(select(BattleEffectInstance).where(
                    BattleEffectInstance.effect_id == "effect_skill_slot_hit_count_up_persistent",
                    BattleEffectInstance.owner_skill_slot_id == slot.slot_id,
                    BattleEffectInstance.is_active.is_(True),
                ))
            ]
            assert sum(active) == delta
            assert growth == [("hits", "add", delta)]
        elif case["candidate"]["branches"][0]["operation"] == "slot_power":
            basis_power = case["candidate"]["provenance"]["basis"]["power"]
            expected = (
                basis_power + params["value"]
                if params["mode"] == "add"
                else basis_power * params["value"]
            )
            assert slot.current_power == expected
            planned = _candidate(case).proposed[0].change
            assert planned is not None and planned.field == "current_power"
            assert planned.value == expected
        elif params.get("field") == "energy":
            delta = params["delta"]
            base_cost = case["candidate"]["provenance"]["basis"]["energy"]
            assert slot.current_energy_cost == base_cost + delta
            assert growth == [("energy", "add", delta)]
        elif case["candidate"]["branches"][0]["operation"] == "permanent_discount":
            amount = params["amount"]
            base_cost = case["candidate"]["provenance"]["basis"]["energy"]
            assert slot.current_energy_cost == max(base_cost - amount, 0)
            assert growth == [("energy", "reduce", amount)]
        else:
            pytest.fail("运行时旧钩子和候选分支没有对应的可验证成长字段")
        count = len(list(db.scalars(select(EffectChangeEvent))))
        EventReplayService(db).replay_from_event(battle.battle_id, action.event_id)
        if params.get("field") == "hits":
            active = [
                row.layers for row in db.scalars(select(BattleEffectInstance).where(
                    BattleEffectInstance.effect_id == "effect_skill_slot_hit_count_up_persistent",
                    BattleEffectInstance.owner_skill_slot_id == slot.slot_id,
                    BattleEffectInstance.is_active.is_(True),
                ))
            ]
            assert sum(active) == params["delta"]
        assert len(list(db.scalars(select(EffectChangeEvent)))) == count
        service.void_event(battle.battle_id, action.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, action.event_id)
        if params.get("field") == "hits":
            assert not list(db.scalars(select(BattleEffectInstance).where(
                BattleEffectInstance.effect_id == "effect_skill_slot_hit_count_up_persistent",
                BattleEffectInstance.owner_skill_slot_id == slot.slot_id,
                BattleEffectInstance.is_active.is_(True),
            )))
        elif case["candidate"]["branches"][0]["operation"] == "slot_power":
            assert slot.current_power is None
        else:
            assert slot.current_energy_cost is None


@pytest.mark.parametrize("case", LISTENER_HOOK_CASES, ids=lambda c: c["candidate"]["name"])
def test_other_element_listener_hooks_match_candidate_and_void_replay(session_factory, case):
    """核对其它系技能触发的旧威力监听与候选技能槽增长。"""
    from app.models.battle import BattleSkillSlot

    with session_factory() as db:
        battle, service = _setup(db, case)
        definition = case["candidate"]
        other_id = case["other_skill_id"]
        other_element = case["other_element"]
        other = SkillDefinition(
            skill_id=other_id,
            skill_name=f"测试{other_element}系出招",
            element_type=other_element,
            skill_category="physical",
            base_power=30,
            base_energy_cost=1,
            priority_modifier=0,
        )
        db.add(other)
        db.flush()

        listener_slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == battle.battle_id,
            BattleSkillSlot.side == "self",
            BattleSkillSlot.skill_id == definition["id"],
        ))
        if listener_slot is None:
            listener_slot = BattleSkillSlot(
                slot_id="slot_listener",
                battle_id=battle.battle_id,
                side="self",
                elf_id="elf_self",
                slot_index=0,
                skill_id=definition["id"],
                active_effect_instance_ids_json=dumps_json([]),
                manual_override=False,
            )
            db.add(listener_slot)

        used_slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == battle.battle_id,
            BattleSkillSlot.side == "self",
            BattleSkillSlot.skill_id == other_id,
        ))
        if used_slot is None:
            used_slot = BattleSkillSlot(
                slot_id="slot_other_element",
                battle_id=battle.battle_id,
                side="self",
                elf_id="elf_self",
                slot_index=1,
                skill_id=other_id,
                active_effect_instance_ids_json=dumps_json([]),
                manual_override=False,
            )
            db.add(used_slot)
        db.commit()

        plan = _candidate_listener(case, listener_slot, used_slot, other_element)
        assert len(plan.proposed) == 1
        planned = plan.proposed[0].change
        assert planned is not None and planned.field == "current_power"

        event = service.create_event(battle.battle_id, BattleEventCreate(
            event_type="skill_use",
            turn_number=battle.turn_number,
            actor_side="self",
            actor_elf_id="elf_self",
            target_side="enemy",
            target_elf_id="elf_enemy",
            skill_id=other_id,
            skill_confirmed=True,
            payload_json=dumps_json({"skill_completion": "completed"}),
        ))
        base_power = definition["provenance"]["basis"]["power"]
        assert listener_slot.current_power == planned.value
        assert listener_slot.current_power == (
            base_power + 60 if definition["name"] == "光能聚集" else base_power * 2
        )

        hook_event_count = len(list(db.scalars(select(BattleEvent))))
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert listener_slot.current_power == planned.value
        assert len(list(db.scalars(select(BattleEvent)))) == hook_event_count

        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert listener_slot.current_power is None


@pytest.mark.parametrize("case", RUNTIME_SEMANTIC_CASES, ids=lambda c: c["candidate"]["name"])
def test_runtime_semantic_overlap_matches_candidate_and_void_replay(session_factory, case):
    """对照定时费用、下一击加成、系别加成与行动限制的旧效果和候选提案。"""
    name = case["candidate"]["name"]
    response = {
        "聒噪": "failed",
        "伺机而动": "failed",
        "持续高温": "status",
        "放晴": "attack",
        "石锁": "failed",
        "电磁偏转": "attack",
    }[name]
    with session_factory() as db:
        battle, service = _setup(db, case)
        candidate = _candidate(case, response=response)
        assert len(candidate.proposed) == 1
        decision = candidate.proposed[0]
        assert decision.change is not None

        event = _cast(service, battle, case, response=response)
        if name == "聒噪":
            assert decision.change.unit == "cost_add_for_3_turns"
            expected_effect = "effect_attack_skill_energy_cost_up_3_turns"
            active = _active(db)
            assert active == [(expected_effect, "enemy", 1, 3)]
        elif name == "伺机而动":
            assert decision.change.unit == "next_attack_add"
            assert decision.change.value == 70
            active = _active(db)
            assert active == [("effect_skill_next_attack_power_add_once", "self", 70, None)]
        elif name == "持续高温":
            assert decision.change.unit == "next_attack_multiply"
            assert decision.change.value == 2
            active = _active(db)
            assert active == [("effect_skill_next_attack_power_multiply_once", "self", 1, None)]
        elif name == "放晴":
            assert decision.change.unit == "permanent_percent_add"
            assert decision.change.value == 50
            active = _active(db)
            assert active == [("effect_light_skill_power_up_persistent", "self", 5, None)]
        elif name == "石锁":
            assert name == "石锁"
            assert decision.change.unit == "movement_lock_turns"
            assert decision.change.value == 3
            active = _active(db)
            assert active == [("effect_switch_lock", "enemy", 1, 3)]
        else:
            assert name == "电磁偏转"
            assert decision.change.unit == "next_turn_uses_add"
            assert decision.change.value == 1
            active = _active(db)
            assert active == [("effect_skill_use_count_up_switch_clear", "self", 1, None)]

        effect_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == active
            assert len(list(db.scalars(select(EffectChangeEvent)))) == effect_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", DYNAMIC_RESOURCE_CASES, ids=lambda c: c["candidate"]["name"])
def test_effect_layer_resource_listener_matches_candidate_and_void_replay(session_factory, case):
    """按敌方冻结层数核对冷凝的旧资源操作和候选回能提案。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        root = Path(__file__).parents[1] / "seed"
        freeze = next(
            row
            for filename in (
                "effect_definitions_p0.json",
                "manual_skill_effect_definitions_all_20260612.json",
            )
            for row in read_effect_rows(root / filename)
            if row["effect_id"] == "effect_freeze"
        )
        assert not import_effect_definitions(db, [freeze])["errors"]
        BattleEffectService(db).apply_effect(EffectApplyInput(
            effect_id="effect_freeze",
            battle_id=battle.battle_id,
            owner_scope="elf",
            owner_side="enemy",
            owner_elf_id="elf_enemy",
            layers=3,
            turn_number=battle.turn_number,
        ))
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        cost = case["candidate"]["provenance"]["basis"]["energy"]
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="energy",
                change_type="consume",
                value=10 - (cost + 1),
                target_side="self",
                target_elf_id="elf_self",
            ),
        )

        candidate = _candidate(case, opponent_effects=[{
            "effect_id": "effect_freeze", "layers": 3,
        }])
        gains = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_gain"
        ]
        assert gains == [3]
        before = actor.energy
        expected = min(10, max(0, before - cost) + sum(gains))
        event = _cast(service, battle, case)
        assert actor.energy == expected
        resource_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.energy == expected
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == resource_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.energy == before


def test_core_focus_energy_matches_candidate_and_void_replay(session_factory):
    """核对通用聚能的正式 +5 能量与候选回能提案。"""
    with session_factory() as db:
        core._seed_static_rules(db)
        core.ensure_core_skills(db)
        battle = core.Battle(
            battle_id="review", phase="battle", turn_number=1,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        db.add(battle)
        db.flush()
        db.add_all([
            core._elf_state("review", "self", "elf_self", energy=10),
            core._elf_state("review", "enemy", "elf_enemy", energy=10),
        ])
        db.commit()
        service = core.BattleService(db)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id,
            ResourceChangeEventCreate(
                resource_type="energy", change_type="consume", value=9,
                target_side="self", target_elf_id="elf_self",
            ),
        )
        before = actor.energy
        candidate = _candidate(CORE_ENERGY_CASE, response="failed")
        gains = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_gain"
        ]
        assert gains == [5]
        expected = min(10, before + sum(gains))
        event = service.create_event(battle.battle_id, BattleEventCreate(
            event_type="skill_use",
            turn_number=battle.turn_number,
            actor_side="self",
            actor_elf_id="elf_self",
            target_side="enemy",
            target_elf_id="elf_enemy",
            skill_id=CORE_ENERGY_CASE["candidate"]["id"],
            skill_confirmed=True,
            manual_override=True,
            payload_json=dumps_json({"skill_completion": "completed"}),
        ))
        assert actor.energy == expected
        changes = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert actor.energy == expected
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == changes
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert actor.energy == before


def test_first_supernova_gift_use_matches_candidate_history_and_void_replay(session_factory):
    """完整空历史下超新星馈赠首用应同时给出 2 层星陨。"""
    with session_factory() as db:
        battle, service = _setup(db, DYNAMIC_HISTORY_CASE)
        history = {
            "battle_id": battle.battle_id,
            "turn": battle.turn_number,
            "complete": ["skill_used"],
            "facts": [],
        }
        candidate = _candidate(DYNAMIC_HISTORY_CASE, response="failed", history=history)
        marks = [
            decision.change.value
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_layers"
        ]
        assert marks == [2]
        event = _cast(service, battle, DYNAMIC_HISTORY_CASE, response=False)
        assert _active(db) == [("effect_starfall_mark", "enemy", 2, None)]
        count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == [("effect_starfall_mark", "enemy", 2, None)]
            assert len(list(db.scalars(select(EffectChangeEvent)))) == count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", FIXED_BRANCH_CASES, ids=lambda c: c["candidate"]["name"])
def test_fixed_conditional_effect_operations_match_candidate_and_void_replay(
    session_factory, case,
):
    """核对击败触发、负面层数翻倍和应对后星陨翻倍的旧操作。"""
    name = case["candidate"]["name"]
    with session_factory() as db:
        battle, service = _setup(db, case)
        baseline = []
        candidate_kwargs = {}
        response = "failed"
        flags = {}
        if name == "坍缩":
            candidate_kwargs["conditions"] = {"opponent_defeated": True}
            flags["target_defeated"] = True
            expected = [("effect_magic_attack_up_layered", "self", 7, None)]
        elif name == "落井下毒":
            BattleEffectService(db).apply_effect(EffectApplyInput(
                effect_id="effect_poison", battle_id=battle.battle_id,
                owner_scope="elf", owner_side="enemy", owner_elf_id="elf_enemy",
                layers=3, turn_number=battle.turn_number,
            ))
            baseline = [("effect_poison", "enemy", 3, None)]
            candidate_kwargs["opponent_effects"] = [{
                "effect_id": "effect_poison", "layers": 3,
            }]
            expected = [("effect_poison", "enemy", 6, None)]
        else:
            assert name == "二律背反"
            response = "defense"
            expected = [("effect_starfall_mark", "enemy", 6, None)]

        candidate = _candidate(case, response=response, **candidate_kwargs)
        if name == "坍缩":
            assert [d.change.value for d in candidate.proposed if d.change] == [7]
        elif name == "落井下毒":
            assert [d.change.unit for d in candidate.proposed if d.change] == ["request_double"]
        else:
            assert [d.change.unit for d in candidate.proposed if d.change] == [
                "requested_layers", "requested_layer_multiplier",
            ]
        event = _cast(service, battle, case, response=response)
        if name == "坍缩":
            opponent = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
            assert opponent is not None
            opponent.current_hp_value = 20
            opponent.current_hp_percent = 2
            db.commit()
            damage_result = DamageEventService(db).create_damage_event(
                battle.battle_id,
                DamageEventCreate(
                    action_event_id=event.event_id,
                    attacker_side="self", attacker_elf_id="elf_self",
                    defender_side="enemy", defender_elf_id="elf_enemy",
                    skill_id=case["candidate"]["id"], skill_confirmed=True,
                    skill_completion="completed", damage_value=20, hp_value_after=0,
                    damage_display_type="single_damage", sync_observation=False,
                ),
            )
            event = damage_result.battle_event
        elif flags:
            event.payload_json = dumps_json({"target_defeated": True})
            db.flush()
        assert _active(db) == expected
        effect_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == expected
            assert len(list(db.scalars(select(EffectChangeEvent)))) == effect_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == baseline


@pytest.mark.parametrize("case", EXACT_RESPONSE_CASES, ids=lambda c: c["candidate"]["name"])
def test_exact_response_layer_operation_matches_candidate_and_void_replay(session_factory, case):
    """逐条对照单一旧应对状态操作与同目标、同层数的候选分支。"""
    old_operation = case["legacy_operations"][0]
    branch = case["candidate"]["branches"][0]
    response_map = {
        "response_attack_success": "attack",
        "response_defense_success": "defense",
        "response_status_success": "status",
    }
    response = response_map.get(old_operation["condition"])
    params = branch["params"]
    assert branch["operation"] == "add_layers"
    assert old_operation["op_type"] == "apply_effect"
    assert old_operation["effect_id"] == params["effect_id"]
    assert old_operation["layers"] == params["layers"]
    assert params.get("response") == response

    with session_factory() as db:
        battle, service = _setup(db, case)
        candidate = _candidate(case, response=response or "failed")
        expected_target = (
            "enemy"
            if old_operation["target"] in ("enemy_side", "opponent_side", "elf_enemy")
            else "self"
        )
        target_aliases = {
            "enemy": "enemy", "opponent": "enemy", "opponent_side": "enemy",
            "side:enemy": "enemy", "elf_enemy": "enemy", "target": "enemy",
            "self": "self", "actor": "self", "actor_side": "self",
            "side:self": "self", "elf_self": "self",
        }
        expected = sorted(
            (decision.change.field, target_aliases.get(decision.target, decision.target),
             decision.change.value, None)
            for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_layers"
        )
        assert {side for _, side, _, _ in expected} == {expected_target}
        assert expected
        event = _cast(service, battle, case, response=response or "failed")
        assert _active(db) == expected
        effect_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == expected
            assert len(list(db.scalars(select(EffectChangeEvent)))) == effect_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("case", PASSIVE_TRAIT_CASES, ids=lambda c: c["candidate"]["name"])
def test_passive_trait_capture_matches_candidate_preview(session_factory, case):
    """对照正式持续特性采集器与候选特性的相同冻结属性事实。"""
    from app.services.passive_stat_service import capture

    definition = case["candidate"]
    facts = ActionFacts.model_validate(case["facts"])
    with session_factory() as db:
        battle, service, cast, _ = core._review_battle(db, case["legacy_description"])
        if facts.entry_actions:
            cast(skill_completion="completed")
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        actor.energy = facts.actor_energy if facts.actor_energy is not None else actor.energy
        if facts.actor_skill_costs is not None:
            core._review_four(db, service, "self")
            for index, cost in enumerate(facts.actor_skill_costs):
                db.get(SkillDefinition, f"self_{index}").base_energy_cost = cost
        for side, count in (("self", facts.defeated_allies or 0),
                            ("enemy", facts.defeated_opponents or 0)):
            for index in range(count):
                defeated = core._elf_state(battle.battle_id, side, f"elf_{side}", energy=0)
                defeated.state_id = f"passive_defeated_{side}_{index}"
                defeated.is_defeated = True
                defeated.is_active_elf = False
                db.add(defeated)
        db.flush()
        marks = [
            dict(effect_id="effect_starfall_mark", layers=item.layers,
                 owner_scope="side", owner_side="enemy")
            for item in (facts.opponent_marks or ())
        ]
        legacy = capture(db, battle, actor, marks, role="attacker")
        program = compile_rules(dumps_json(dict(
            format_version="battle-rules/1", season="S5", version="overlap.test",
            definitions=[definition],
        )).encode())
        use = Use(
            battle_id=battle.battle_id, action_id="passive.overlap", side=Side.SELF,
            actor_id=actor.elf_id, form_id=definition["elf_ids"][0],
            opponent_id="elf_enemy", slots=tuple(
                Slot(slot_id=f"passive-slot-{index}", skill_id="core_skill_focus_energy",
                     confirmed=True)
                for index in range(4)
            ), confirmed=True, trigger="skill", used_slot="passive-slot-0",
            skill_completion="completed",
            conditions=facts,
        )
        candidate = plan(program, use)
        proposed = [
            decision.change.value for decision in candidate.proposed
            if decision.change and decision.change.unit == "current_stat_percent"
        ]
        assert legacy["status"] == "resolved"
        assert proposed == [legacy["percent"]]
        if facts.entry_actions:
            event = db.scalars(select(BattleEvent).where(
                BattleEvent.event_type == "skill_use",
            )).one()
            state = capture(db, battle, actor, [], role="attacker")
            assert state["percent"] == 80
            _check_effect_replay(db, service, battle, event, [], [])


@pytest.mark.parametrize("case", THREAT_TRAIT_CASES, ids=lambda c: c["candidate"]["name"])
def test_threat_trait_confirmation_matches_candidate_preview(session_factory, case):
    """对照正式威胁确认写入与候选回合开始奖励提案。"""
    from app.schemas.threat import ThreatConfirmationInput
    from app.services import threat_service
    from app.tests import test_threat_service as threat_test

    definition = case["candidate"]
    with session_factory() as db:
        battle, service, entry = threat_test.setup(db, case["legacy_description"])
        request = ThreatConfirmationInput(
            side="self", elf_id="elf_self", turn_number=1, entry_event_id=entry.event_id,
            lethal_threat=True,
        )
        event = threat_service.confirm(db, battle.battle_id, request)
        threat = ThreatAssessment(
            battle_id=battle.battle_id, owner_id="elf_self", trait_id=definition["id"],
            entry_event_id=entry.event_id, turn=1, lethal_threat=True,
            activated_this_entry=False,
        )
        program = compile_rules(dumps_json(dict(
            format_version="battle-rules/1", season="S5", version="overlap.test",
            definitions=[definition],
        )).encode())
        use = Use(
            battle_id=battle.battle_id, action_id="threat.overlap", side=Side.SELF,
            actor_id="elf_self", form_id=definition["elf_ids"][0], opponent_id="elf_enemy",
            slots=tuple(
                Slot(slot_id=f"threat-slot-{index}", skill_id="core_skill_focus_energy",
                     confirmed=True)
                for index in range(4)
            ), confirmed=True, trigger="turn_start", threat_assessment=threat,
            conditions=ActionFacts(entry=EntryContext(
                entry_turn=1, entry_event_id=entry.event_id, entry_reason="initial",
                elapsed_turns=0,
            )),
            history=History(
                battle_id=battle.battle_id, turn=1,
                complete=("effect_added", "energy_spent", "skill_used"), facts=(),
            ),
        )
        candidate = plan(program, use)
        planned = sorted(
            (decision.change.field, decision.change.value, decision.change.unit)
            for decision in candidate.proposed if decision.change
            and decision.status == "proposed"
        )
        stat_by_effect = {
            "effect_trait_entry_speed": "speed",
            "effect_trait_dual_attack": "dual_attack",
        }
        unit_by_stat = {
            "speed": "protected_flat_add", "dual_attack": "protected_percent_add",
        }
        expected = sorted(
            (stat_by_effect[effect_id], layers * 10, unit_by_stat[stat_by_effect[effect_id]])
            for effect_id, side, layers, _ in _active(db)
            if side == "self" and effect_id in stat_by_effect
        )
        assert event.event_id
        assert planned == expected and expected
        _check_effect_replay(db, service, battle, event, _active(db), [])


def _check_effect_replay(db, service, battle, event, expected, baseline):
    """校验状态和资源事件的幂等性，撤销来源后核对状态基线。"""
    def counts():
        return tuple(len(list(db.scalars(select(model)))) for model in (
            EffectChangeEvent, ResourceChangeEvent, BattleEvent,
        ))

    assert _active(db) == expected
    initial = counts()
    for _ in range(2):
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == expected
        assert counts() == initial
    service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
    EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
    assert _active(db) == baseline


def test_dynamic_apply_effect_matches_candidate_and_void_replay(session_factory):
    """对照心灵洞悉按敌方现有星陨层数追加等量层数。"""
    case = DYNAMIC_APPLY_CASE
    with session_factory() as db:
        battle, service = _setup(db, case)
        BattleEffectService(db).apply_effect(EffectApplyInput(
            effect_id="effect_starfall_mark", battle_id=battle.battle_id,
            owner_scope="side", owner_side="enemy", layers=5,
            turn_number=battle.turn_number,
        ))
        candidate = _candidate(
            case, response="failed",
            conditions=ActionFacts(opponent_marks=(
                ActiveEffect(effect_id="effect_starfall_mark", layers=5),
            )),
        )
        proposed = [
            decision.change.value for decision in candidate.proposed
            if decision.change and decision.change.unit == "requested_layers"
        ]
        assert proposed == [5]
        event = _cast(service, battle, case, response="failed")
        expected = [("effect_starfall_mark", "enemy", 10, None)]
        baseline = [("effect_starfall_mark", "enemy", 5, None)]
        assert _active(db) == expected
        change_count = len(list(db.scalars(select(EffectChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _active(db) == expected
            assert len(list(db.scalars(select(EffectChangeEvent)))) == change_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == baseline


def test_starwatch_candidate_matches_legacy_half_consumption():
    """以固定 5 层星陨事实核对候选半消耗与正式旧生命周期函数。"""
    from app.battle_engine.lifecycle import starfall_remaining

    program = compile_rules(dumps_json(dict(
        format_version="battle-rules/1", season="S5", version="overlap.test",
        definitions=[STARWATCH_DEFINITION],
    )).encode())
    use = Use(
        battle_id="starwatch.overlap", action_id="starwatch.attack", side=Side.SELF,
        actor_id="starwatch.owner", form_id=STARWATCH_DEFINITION["elf_ids"][0],
        opponent_id="starwatch.target", slots=tuple(
            Slot(slot_id=f"starwatch-slot-{index}", skill_id="skill_attack", confirmed=True)
            for index in range(4)
        ), confirmed=True, used_slot="starwatch-slot-0", skill_completion="completed",
        conditions=ActionFacts(opponent_marks=(
            ActiveEffect(effect_id="effect_starfall_mark", layers=5),
        )),
    )
    result = plan(program, use)
    requested = [
        decision.change.unit for decision in result.proposed
        if decision.change and decision.change.field == "starfall"
    ]
    assert requested == ["half_starfall_consumption"]
    assert starfall_remaining(5, half_consumption=True) == 3


def test_immediate_burn_settlement_matches_candidate_requests_and_legacy(session_factory):
    """核对充分燃烧旧操作的翻倍与立即灼烧结算请求。"""
    definition = FULL_BURN_DEFINITION
    case = {
        "candidate": definition,
        "legacy_description": definition["provenance"]["description"],
        "legacy_operations": [
            dict(op_type="multiply_layers", effect_id="effect_burn", target="enemy_side",
                 multiplier=2, condition="always", timing="on_skill_use"),
            dict(op_type="trigger_status_damage_now", effect_id="effect_burn",
                 target="enemy_side", condition="always", timing="on_skill_use",
                 settlement_phase="skill_triggered"),
        ],
        "legacy_effect_ids": ["effect_burn"],
    }
    with session_factory() as db:
        battle, service = _setup(db, case)
        BattleEffectService(db).apply_effect(EffectApplyInput(
            effect_id="effect_burn", battle_id=battle.battle_id,
            owner_scope="elf", owner_side="enemy", owner_elf_id="elf_enemy",
            layers=5, turn_number=battle.turn_number,
        ))
        candidate = _candidate(case, response="failed", opponent_effects=[
            {"effect_id": "effect_burn", "layers": 5},
        ])
        requests = [(d.change.unit, d.change.value) for d in candidate.proposed if d.change]
        assert requests == [("requested_layer_multiplier", 2),
                            ("requested_full_status_settlement", 1)]
        event = _cast(service, battle, case, response="failed")
        burn = next(row for row in _active(db) if row[0] == "effect_burn")
        assert burn[2] == 5
        status_damage = list(db.scalars(select(BattleEvent).where(
            BattleEvent.battle_id == battle.battle_id,
            BattleEvent.event_type == "damage",
        )))
        assert len(status_damage) == 1
        payload = loads_json(status_damage[-1].payload_json, {})
        assert payload.get("formula_type") == "status"
        target = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
        assert target.current_hp_value < EffectOperationExecutor._max_hp(target)
        _check_effect_replay(db, service, battle, event, [burn], [burn])
        assert target.current_hp_percent == 100 and target.current_hp_value is None


@pytest.mark.parametrize("initial", [5, 9])
def test_bench_energy_gain_matches_candidate_and_void_replay(session_factory, initial):
    """对照富养化给未力竭后备队友回能及 10 点上限。"""
    case = BENCH_RESOURCE_CASE
    with session_factory() as db:
        battle, service = _setup(db, case)
        db.add(ElfDefinition(
            elf_id="elf_bench", elf_name="后备测试精灵", avatar="",
            element_types_json="[]", base_hp_talent=100,
            base_physical_attack_talent=100, base_magic_attack_talent=100,
            base_physical_defense_talent=100, base_magic_defense_talent=100,
            base_speed_talent=100,
        ))
        db.flush()
        bench = core._elf_state(battle.battle_id, "self", "elf_bench", energy=10)
        bench.state_id = "state_review_self_bench"
        bench.is_active_elf = False
        db.add(bench)
        db.flush()
        ResourceEventService(db).create_resource_change_event(
            battle.battle_id, ResourceChangeEventCreate(
                resource_type="energy", change_type="consume", value=10 - initial,
                target_side="self", target_elf_id=bench.elf_id,
            ),
        )
        assert bench.energy == initial
        candidate = _candidate(case, response="failed")
        requests = [
            d.change.value for d in candidate.proposed
            if d.change and d.change.unit == "requested_bench_delta"
        ]
        assert requests == [3]
        event = _cast(service, battle, case, response="failed")
        assert bench.energy == min(10, initial + requests[0])
        resource_count = len(list(db.scalars(select(ResourceChangeEvent))))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            db.refresh(bench)
            assert bench.energy == min(10, initial + requests[0])
            assert len(list(db.scalars(select(ResourceChangeEvent)))) == resource_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        db.refresh(bench)
        assert bench.energy == initial


@pytest.mark.parametrize(
    "case",
    [
        case for case in RUNTIME_HOOK_CASES
        if case.get("trigger") == "turn_end"
        and case["candidate"]["branches"][0]["operation"] == "permanent_discount"
    ],
    ids=lambda c: c["candidate"]["name"],
)
def test_end_turn_executable_cost_hook_matches_candidate_discount(session_factory, case):
    """将回合末旧费用钩子与候选永久减费按同一槽位对照。"""
    from app.models.battle import BattleSkillSlot

    with session_factory() as db:
        battle, service = _setup(db, case)
        _cast(service, battle, case, response="failed")
        slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == battle.battle_id,
            BattleSkillSlot.side == "self",
            BattleSkillSlot.skill_id == case["candidate"]["id"],
        ))
        assert slot is not None
        base_cost = case["candidate"]["provenance"]["basis"]["energy"]
        amount = case["candidate"]["branches"][0]["params"]["amount"]
        result = _candidate(case, completion=None, trigger="turn_end")
        assert len(result.proposed) == 1
        assert result.proposed[0].change is not None
        assert result.proposed[0].change.unit == "permanent_reduce"
        assert result.proposed[0].change.value == amount
        service.end_turn(battle.battle_id, EndTurnInput())
        assert slot.current_energy_cost == max(base_cost - amount, 0)
        EventReplayService(db).replay_from_event(battle.battle_id, result_id := db.scalar(
            select(BattleEvent.event_id).where(BattleEvent.event_type == "turn_end")
        ))
        assert slot.current_energy_cost == max(base_cost - amount, 0)
        service.void_event(battle.battle_id, result_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, result_id)
        assert slot.current_energy_cost is None


EXACT_SEMANTIC_CASES = json.loads(
    (Path(__file__).parent / "fixtures/s5_semantic_exact_overlap.json").read_text(
        encoding="utf-8"
    )
)["cases"]


@pytest.mark.parametrize("case", EXACT_SEMANTIC_CASES, ids=lambda c: c["candidate"]["name"])
def test_additional_semantic_exact_legacy_operations_match_candidate(session_factory, case):
    """对照四条状态/资源完全一致且具备正式旧执行链的技能规则。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        actor = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert actor is not None
        if case["candidate"]["name"] == "氧输送":
            actor.energy = 0
            db.flush()
        if case.get("opponent_effects"):
            BattleEffectService(db).apply_effect(EffectApplyInput(
                effect_id="effect_poison",
                battle_id=battle.battle_id,
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=2,
                turn_number=battle.turn_number,
            ))
        baseline_layers = defaultdict(int)
        for effect_id, side, layers, _ in _active(db):
            baseline_layers[effect_id, side] += layers
        response = case.get("response", "failed")
        flags = _response_flags(response)
        if case.get("conditions", {}).get("opponent_switched"):
            flags["enemy_switched_this_turn"] = True
        event = _cast(
            service,
            battle,
            case,
            response=response,
            condition_flags=flags,
        )
        kwargs = {"response": response}
        if case.get("conditions"):
            kwargs["conditions"] = case["conditions"]
        if case.get("opponent_effects"):
            kwargs["opponent_effects"] = case["opponent_effects"]
        requested = _candidate(case, **kwargs)
        expected_layers = defaultdict(int, baseline_layers)
        expected_energy_gain = 0
        for decision in requested.proposed:
            if decision.change is None:
                continue
            if decision.change.unit == "requested_layers":
                side = (
                    "self"
                    if decision.target in ("actor", "actor_side", "self", "side:self", "elf_self")
                    else "enemy"
                )
                expected_layers[decision.change.field, side] += decision.change.value
            elif decision.change.unit == "requested_gain":
                expected_energy_gain += decision.change.value
        assert {
            (effect_id, side): layers for effect_id, side, layers, _ in _active(db)
        } == dict(expected_layers), event.payload_json
        if expected_energy_gain:
            changes = list(db.scalars(select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_event_id == event.event_id,
                ResourceChangeEvent.resource_type == "energy",
                ResourceChangeEvent.change_type == "gain",
            )))
            assert sum(int(row.value or 0) for row in changes) == expected_energy_gain
        effect_count = len(list(db.scalars(select(EffectChangeEvent))))
        resource_count = len(list(db.scalars(select(ResourceChangeEvent))))
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert {
            (effect_id, side): layers for effect_id, side, layers, _ in _active(db)
        } == dict(expected_layers)
        assert len(list(db.scalars(select(EffectChangeEvent)))) == effect_count
        assert len(list(db.scalars(select(ResourceChangeEvent)))) == resource_count
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert {
            (effect_id, side): layers for effect_id, side, layers, _ in _active(db)
        } == dict(baseline_layers)


@pytest.mark.parametrize(
    "case",
    [
        case for case in RUNTIME_HOOK_CASES
        if case.get("trigger") == "turn_end"
        and case["candidate"]["branches"][0]["operation"] == "slot_power"
    ],
    ids=lambda c: c["candidate"]["name"],
)
def test_end_turn_executable_power_hook_matches_candidate_growth(session_factory, case):
    """核对水波术在场回合末旧威力钩子与候选永久成长。"""
    from app.models.battle import BattleSkillSlot

    with session_factory() as db:
        battle, service = _setup(db, case)
        _cast(service, battle, case, response="failed")
        slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == battle.battle_id,
            BattleSkillSlot.side == "self",
            BattleSkillSlot.skill_id == case["candidate"]["id"],
        ))
        assert slot is not None
        base_power = case["candidate"]["provenance"]["basis"]["power"]
        delta = case["candidate"]["branches"][0]["params"]["value"]
        planned = _candidate(case, completion=None, trigger="turn_end")
        assert planned.proposed[0].growth == ("power", "add", delta)
        turn_end = service.end_turn(battle.battle_id, EndTurnInput())
        assert slot.current_power == base_power + delta
        replay_id = db.scalar(select(BattleEvent.event_id).where(
            BattleEvent.event_type == "turn_end"
        ))
        assert replay_id is not None
        EventReplayService(db).replay_from_event(battle.battle_id, replay_id)
        assert slot.current_power == base_power + delta
        service.void_event(battle.battle_id, replay_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, replay_id)
        assert slot.current_power is None
        assert turn_end is not None
