"""威胁确认的正式属性事务、入场生命周期、补录边界与回放。"""

from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.router import api_router
from app.battle_engine.threat import threat_rule
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.modifier_resolver import ModifierResolver
from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.db.base import utc_now
from app.db.session import get_db
from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.schemas.battle import EndTurnInput, SwitchElfInput
from app.schemas.event import BattleEventCreate, DamageEventCreate
from app.schemas.threat import ThreatConfirmationInput
from app.services import threat_service as threats
from app.services.battle_service import BattleService
from app.services.buff_service import protected_buff
from app.services.damage_event_service import DamageEventService
from app.services.event_dependency_service import EventDependencies
from app.services.event_replay_service import EventReplayService
from app.tests import test_core_default_skill as core
from app.tests.test_burst_history_and_threat import SEER, SENTRY, WARNING
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory


def setup(db, text=WARNING, side="self"):
    core._seed_static_rules(db)
    db.flush()
    battle = Battle(battle_id="threat", phase="preparation", turn_number=0,
                    self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy")
    db.add(battle)
    for current in ("self", "enemy"):
        elf = db.get(ElfDefinition, "elf_" + current)
        elf.forms_json = dumps_json({"ability": dict(
            name="威胁测试", description=text if current == side else "",
        )})
        db.add(core._elf_state("threat", current, elf.elf_id, energy=10))
    db.commit()
    service = BattleService(db)
    service.start_battle("threat")
    entry = db.scalars(select(BattleEvent).where(BattleEvent.event_type == "turn_start")).one()
    return battle, service, entry


def state(db, side="self"):
    return db.get(BattleElfState, f"state_threat_{side}_elf_{side}")


def request(entry, *, side="self", turn=1, lethal=True):
    return ThreatConfirmationInput(side=side, elf_id="elf_" + side, turn_number=turn,
                                   entry_event_id=entry.event_id, lethal_threat=lethal)


def effects(db):
    return {row.effect_id: row.layers for row in db.scalars(select(BattleEffectInstance).where(
        BattleEffectInstance.is_active.is_(True), BattleEffectInstance.deleted_at.is_(None),
    ))}


@pytest.mark.parametrize("side", ["self", "enemy"])
def test_state_exposes_read_only_confirmation_and_current_entry(session_factory, side):
    with session_factory() as db:
        battle, service, entry = setup(db, SEER, side)
        before = len(list(db.scalars(select(BattleEvent))))
        for _ in range(2):
            status = service.get_state(battle).threat_confirmations
            assert set(status) == {side}
            fact = status[side]
            assert fact.elf_id == "elf_" + side
            assert fact.entry_event_id == entry.event_id
            assert fact.turn_number == 1
            assert fact.can_confirm
            assert fact.lethal_threat is None
            assert fact.speed_bonus == fact.dual_attack_bonus == 50
        assert len(list(db.scalars(select(BattleEvent)))) == before
        assert not effects(db)
        event = threats.confirm(db, "threat", request(entry, side=side, lethal=False))
        fact = service.get_state(battle).threat_confirmations[side]
        assert not fact.can_confirm
        assert fact.lethal_threat is False
        assert fact.confirmation_event_id == event.event_id
        assert "回放" in fact.reason
        event.is_voided = True
        db.commit()
        EventReplayService(db).replay_from_event("threat", event.event_id)
        fact = service.get_state(battle).threat_confirmations[side]
        assert fact.can_confirm and fact.lethal_threat is None


def test_state_sentry_latch_and_return_eligibility(session_factory):
    with session_factory() as db:
        battle, service, entry = setup(db, SENTRY)
        threats.confirm(db, "threat", request(entry))
        service.end_turn("threat", EndTurnInput())
        fact = service.get_state(battle).threat_confirmations["self"]
        assert fact.activated_this_entry and not fact.can_confirm
        assert fact.lethal_threat is None
        service.switch_elf("threat", SwitchElfInput(side="self", elf_id="elf_self"))
        fact = service.get_state(battle).threat_confirmations["self"]
        assert not fact.activated_this_entry and not fact.can_confirm
        assert "中途换入" in fact.reason
        assert fact.entry_event_id != entry.event_id
        service.end_turn("threat", EndTurnInput())
        assert service.get_state(battle).threat_confirmations["self"].can_confirm


@pytest.mark.parametrize("change", ["action", "invalid_action", "invalid_entry", "finished",
                                   "unsupported", "defeated"])
def test_state_confirmation_eligibility_tracks_valid_facts(session_factory, change):
    with session_factory() as db:
        battle, service, entry = setup(db)
        if change in {"action", "invalid_action"}:
            db.add(BattleEvent(event_id="action", battle_id="threat", turn_number=1,
                               event_type="skill_use", is_voided=change == "invalid_action"))
        elif change == "invalid_entry":
            entry.is_voided = True
        elif change == "finished":
            battle.phase = "finished"
        elif change == "unsupported":
            db.get(ElfDefinition, "elf_self").forms_json = "{}"
        else:
            state(db).is_defeated = True
        db.flush()
        facts = service.get_state(battle).threat_confirmations
        if change in {"unsupported", "defeated"}:
            assert not facts
        elif change == "invalid_action":
            assert facts["self"].can_confirm
        else:
            assert not facts["self"].can_confirm
            assert facts["self"].reason
            if change == "invalid_entry":
                assert facts["self"].entry_event_id is None


@pytest.mark.parametrize("side", ["self", "enemy"])
@pytest.mark.parametrize("text", [WARNING, SEER, SENTRY])
def test_confirmed_threat_is_protected_atomic_and_idempotent(session_factory, side, text):
    with session_factory() as db:
        _, _, entry = setup(db, text, side)
        assert threats.unknown_factors(db, state(db, side), 1, field="speed")
        event = threats.confirm(db, "threat", request(entry, side=side))
        expected = {"effect_trait_entry_speed": 5}
        if text == SEER:
            expected["effect_trait_dual_attack"] = 5
        assert effects(db) == expected
        count = len(list(db.scalars(select(EffectChangeEvent))))
        assert threats.confirm(db, "threat", request(entry, side=side)).event_id == event.event_id
        assert len(list(db.scalars(select(EffectChangeEvent)))) == count
        data = loads_json(event.payload_json)
        assert data["ability"]["description"] == text
        assert len(data["description_digest"]) == 64
        before = db.get(BattleEffectSnapshot, data["before_snapshot_id"])
        after = db.get(BattleEffectSnapshot, event.snapshot_id)
        assert not loads_json(before.full_snapshot_json)
        assert len(loads_json(after.full_snapshot_json)) == len(expected)
        for key in expected:
            assert protected_buff(db.get(EffectDefinition, key))
        assert not threats.unknown_factors(db, state(db, side), 1, field="speed")
        with pytest.raises(ValueError, match="撤销"):
            threats.confirm(db, "threat", request(entry, side=side, lethal=False))
        assert effects(db) == expected
        for _ in range(2):
            EventReplayService(db).replay_from_event("threat", event.event_id)
            assert effects(db) == expected
        event.is_voided = True
        db.commit()
        EventReplayService(db).replay_from_event("threat", event.event_id)
        assert not effects(db)
        assert threats.unknown_factors(db, state(db, side), 1, field="speed")


@pytest.mark.parametrize("text", [WARNING, SEER, SENTRY])
def test_false_is_known_zero_and_no_automatic_threat_guess(session_factory, text):
    with session_factory() as db:
        _, _, entry = setup(db, text)
        event = threats.confirm(db, "threat", request(entry, lethal=False))
        assert not effects(db)
        assert not loads_json(event.payload_json)["activated_this_entry"]
        assert not threats.unknown_factors(db, state(db), 1, field="speed")


@pytest.mark.parametrize("text", [WARNING, SEER, SENTRY])
def test_later_turn_stacking_and_sentry_latch(session_factory, text):
    with session_factory() as db:
        battle, service, entry = setup(db, text)
        threats.confirm(db, "threat", request(entry))
        service.end_turn("threat", EndTurnInput())
        missing = threats.unknown_factors(db, state(db), 2, field="speed")
        assert bool(missing) == (text != SENTRY)
        threats.confirm(db, "threat", request(entry, turn=2))
        assert effects(db)["effect_trait_entry_speed"] == (5 if text == SENTRY else 10)
        if text == SEER:
            assert effects(db)["effect_trait_dual_attack"] == 10
            context = DamageFormulaContext(
                battle_id=battle.battle_id, attacker_side="self", attacker_elf_id="elf_self",
                defender_side="enemy", defender_elf_id="elf_enemy", skill_category="magic",
                snapshot_payload=service._active_effect_snapshot_payload("threat"),
            )
            ModifierResolver(db).resolve_formula_modifiers(context, {})
            assert context.stat_stage_multiplier == Decimal("2")
        service.switch_elf("threat", SwitchElfInput(side="self", elf_id="elf_self"))
        assert not effects(db)
        new_entry = db.scalars(select(BattleEvent).where(
            BattleEvent.event_type == "switch_elf",
        )).one()
        with pytest.raises(ValueError, match="中途换入"):
            threats.confirm(db, "threat", request(new_entry, turn=2))
        assert not threats.unknown_factors(db, state(db), 2, field="speed")
        service.end_turn("threat", EndTurnInput())
        threats.confirm(db, "threat", request(new_entry, turn=3))
        assert effects(db)["effect_trait_entry_speed"] == 5


@pytest.mark.parametrize("change", ["stale_turn", "wrong_elf", "wrong_entry", "finished",
                                   "action", "deleted_entry", "voided_entry", "unsupported"])
def test_rejects_invalid_inputs_without_partial_writes(session_factory, change):
    with session_factory() as db:
        battle, _, entry = setup(db)
        data = request(entry).model_dump()
        if change == "stale_turn":
            data["turn_number"] = 2
        elif change == "wrong_elf":
            data["elf_id"] = "elf_enemy"
        elif change == "wrong_entry":
            data["entry_event_id"] = "other"
        elif change == "finished":
            battle.phase = "finished"
        elif change == "deleted_entry":
            entry.deleted_at = utc_now()
        elif change == "voided_entry":
            entry.is_voided = True
        elif change == "unsupported":
            db.get(ElfDefinition, "elf_self").forms_json = "{}"
        elif change == "action":
            db.add(BattleEvent(event_id="acted", battle_id="threat", turn_number=1,
                               event_type="skill_use", actor_side="enemy"))
        db.commit()
        with pytest.raises(ValueError):
            threats.confirm(db, "threat", ThreatConfirmationInput(**data))
        assert not effects(db)
        assert not list(db.scalars(select(EffectChangeEvent)))


def test_stopped_definition_rolls_back_entire_seer_reward(session_factory):
    with session_factory() as db:
        _, _, entry = setup(db, SEER)
        seed = core.__file__.replace("tests\\test_core_default_skill.py",
                                     "seed\\trait_effect_definitions.json")
        rows = read_effect_rows(seed)
        result = import_effect_definitions(db, [row for row in rows if row["effect_id"] in {
            "effect_trait_entry_speed", "effect_trait_dual_attack",
        }])
        assert not result["errors"]
        db.get(EffectDefinition, "effect_trait_dual_attack").deleted_at = utc_now()
        db.commit()
        with pytest.raises(ValueError, match="停用"):
            threats.confirm(db, "threat", request(entry))
        assert not effects(db)
        assert not list(db.scalars(select(EffectChangeEvent)))
        assert not db.get(EffectDefinition, "effect_trait_entry_speed").deleted_at


@pytest.mark.parametrize("use_damage", [False, True])
def test_sentry_emits_one_manual_departure_request_on_finished_action(session_factory, use_damage):
    with session_factory() as db:
        battle, service, entry = setup(db, SENTRY)
        confirmation = threats.confirm(db, "threat", request(entry))
        # Windows 时钟可能在连续两次写入中返回同一时间。明确构造入场、确认、行动的顺序。
        entry.created_at = utc_now() - timedelta(seconds=2)
        confirmation.created_at = entry.created_at + timedelta(seconds=1)
        db.flush()
        common = dict(turn_number=1, skill_id="skill_attack", skill_confirmed=True)
        if use_damage:
            response = DamageEventService(db).create_damage_event("threat", DamageEventCreate(
                **common, attacker_side="self", attacker_elf_id="elf_self",
                defender_side="enemy", defender_elf_id="elf_enemy", damage_value=10,
                damage_display_type="single_damage", sync_observation=False, new_action=True,
            ))
            event = db.get(BattleEvent, response.battle_event.event_id)
        else:
            event = service.create_event("threat", BattleEventCreate(
                **common, event_type="skill_use", actor_side="self", actor_elf_id="elf_self",
                target_side="enemy", target_elf_id="elf_enemy",
            ))
        marker = loads_json(event.payload_json)["self_leave_battlefield"]
        assert marker["threat_source_event_id"] == confirmation.event_id
        assert marker["status"] == "ready_for_resolution"
        # 首回合离场保护、留场效果和实际替补仍由玩家确认，不能在这里只改上场标志。
        assert battle.self_active_elf_id == "elf_self" and state(db).is_active_elf


def test_seer_unknown_is_visible_in_attack_and_speed_preview(session_factory):
    with session_factory() as db:
        battle, service, entry = setup(db, SEER)
        skill = db.get(SkillDefinition, "skill_attack")
        entry.created_at = utc_now() - timedelta(seconds=2)
        db.flush()
        preview_event = BattleEvent(
            event_id="preview", turn_number=1, created_at=entry.created_at + timedelta(seconds=1),
        )
        first_preview = service.entry_damage_bonus(battle, state(db), skill, preview_event)
        assert first_preview["profile_unknown"]
        preview = service._speed_with_effect_modifiers(
            base_speed=100, side="self", elf_id="elf_self", effects=[], effect_definitions={},
            battle=battle,
        )
        assert preview["unknown_factors"]
        event = threats.confirm(db, "threat", request(entry))
        # 同一时间戳不能证明确认早于预览，避免依赖 Windows 系统时钟的精度。
        preview_event.created_at = event.created_at
        concurrent = service.entry_damage_bonus(battle, state(db), skill, preview_event)
        assert concurrent["profile_unknown"]
        preview_event.created_at = event.created_at + timedelta(microseconds=1)
        assert not service.entry_damage_bonus(battle, state(db), skill, preview_event)[
            "profile_unknown"
        ]
        entry.is_voided = True
        db.commit()
        assert event.event_id in EventDependencies.load(db, "threat").invalid_ids()
        EventReplayService(db).replay_from_event("threat", entry.event_id)
        assert not effects(db)


def test_shared_parser_accepts_season_values_and_keeps_units_exact():
    rule = threat_rule(SEER.replace("50", "60"))
    assert rule.speed == 60 and rule.dual_attack == 60
    assert threat_rule(SEER + "未知附加效果") is None


def test_api_validates_strict_boolean_and_cannot_bypass_confirmation(session_factory):
    with session_factory() as db:
        _, _, entry = setup(db)
        payload = request(entry).model_dump()
    app = FastAPI()
    app.include_router(api_router, prefix="/api")

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        url = "/api/v1/battles/threat/threat-confirmations"
        assert client.post(url, json=dict(payload, lethal_threat="yes")).status_code == 422
        response = client.post(url, json=payload)
        assert response.status_code == 200
        assert client.post(url, json=payload).json()["event_id"] == response.json()["event_id"]
        assert client.post(url.replace("/threat/", "/missing/"), json=payload).status_code == 404
