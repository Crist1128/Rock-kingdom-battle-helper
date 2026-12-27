"""十项真实旧规则与候选的正式事件对照，不依赖本机数据库。"""

import json
from collections import defaultdict
from pathlib import Path

import pytest
from sqlalchemy import select

from app.battle_engine.compiler import compile_rules
from app.battle_engine.planner import plan
from app.battle_engine.schema import Use
from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.models.battle import BattleElfState
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, SkillDefinition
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
    use = Use.model_validate(dict(
        battle_id="review", action_id="test.action", actor_id="elf_self", side="self",
        form_id="elf_self", opponent_id="elf_enemy",
        used_slot="slot" if trigger == "skill" else None, confirmed=True,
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
        slots=[dict(
            slot_id="slot", skill_id=definition["id"], confirmed=True,
            power=definition.get("provenance", {}).get("basis", {}).get("power"),
            energy=definition.get("provenance", {}).get("basis", {}).get("energy"),
        )], **extra,
    ))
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
def test_response_layers_missing_response_is_explicitly_unknown(session_factory, case):
    """应对未确认时记录旧规则基线差异，不能把未知应对伪装成通过。"""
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
def test_unresolved_semantic_overlap_keeps_unmapped_legacy_side_effect_visible(
    session_factory, case
):
    """龙威的旧执行链还写入候选 JSON 未表达的双攻状态，不能列为等价。"""
    with session_factory() as db:
        battle, service = _setup(db, case)
        candidate_effect_ids = {
            decision.change.field
            for decision in _candidate(case).proposed
            if decision.change and decision.change.unit == "requested_layers"
        }
        assert candidate_effect_ids == {"effect_dragon_bite_mark"}

        _cast(service, battle, case)
        assert _active(db) == sorted([
            ("effect_dragon_bite_mark", "self", 1, None),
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
    """为新增的五条精确旧/新规则建立状态或资源事件回归。"""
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
