"""聒噪与泛音列的正式费用、期限和事件重放集成回归。"""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.models.battle import BattleElfState
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent
from app.models.static import SkillDefinition
from app.schemas.battle import EndTurnInput
from app.schemas.event import BattleEventCreate, BattleEventVoidInput
from app.services.event_replay_service import EventReplayService
from app.tests import test_core_default_skill as core
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory
EFFECT = "effect_attack_skill_energy_cost_up_3_turns"
OVERTONE = "使用状态技能后，敌方获得「聒噪」技能的效果，持续3回合。"


def _setup(db, source="skill", ability=""):
    battle, service, _, _ = core._review_battle(
        db, OVERTONE if source == "trait" else ability,
    )
    path = Path(__file__).parents[1] / "seed/manual_skill_effect_definitions_all_20260612.json"
    result = import_effect_definitions(
        db, [row for row in read_effect_rows(path) if row["effect_id"] == EFFECT],
    )
    assert not result["errors"]
    noise = db.get(SkillDefinition, "skill_attack")
    noise.skill_category = "status"
    noise.raw_description = "敌方获得全攻击技能能耗+2，持续3回合。" if source == "skill" else ""
    noise.effect_operations_json = dumps_json([
        dict(op_type="apply_effect", effect_id=EFFECT, target="enemy_side", layers=1,
             condition="always", timing="after_damage_or_skill_use"),
    ] if source == "skill" else [])
    for category in ("physical", "magic", "defense", "status"):
        db.add(SkillDefinition(
            skill_id=category, skill_name=category, element_type="normal",
            skill_category=category, base_power=50 if category in ("physical", "magic") else None,
            base_energy_cost=1, priority_modifier=0,
        ))
    db.commit()
    return battle, service


def _cast(service, battle, skill="skill_attack", **facts):
    side, target = ("self", "enemy") if skill == "skill_attack" else ("enemy", "self")
    return service.create_event(battle.battle_id, BattleEventCreate(
        event_type="skill_use", turn_number=battle.turn_number,
        actor_side=side, actor_elf_id="elf_" + side,
        target_side=target, target_elf_id="elf_" + target,
        skill_id=skill, skill_confirmed=True, payload_json=dumps_json(facts),
    ))


def _effect(db):
    return db.scalar(select(BattleEffectInstance).where(
        BattleEffectInstance.effect_id == EFFECT,
        BattleEffectInstance.is_active.is_(True),
    ))


def test_cost_preview_payment_duration_and_replay(session_factory):
    """攻击加费与实际扣能相同，三次实际回合末后失效，重放不重复发放。"""
    with session_factory() as db:
        battle, service = _setup(db, "skill")
        applied = _cast(service, battle)
        effect = _effect(db)
        assert effect is not None
        assert (effect.owner_scope, effect.owner_side, effect.owner_elf_id) == (
            "side", "enemy", None,
        )
        assert effect.layers == 1 and effect.remaining_turns == 3
        for category in ("physical", "magic", "defense", "status"):
            enemy = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
            before = enemy.energy
            event = _cast(service, battle, category)
            expected = 3 if category in ("physical", "magic") else 1
            runtime = loads_json(event.payload_json)["skill_runtime"]
            assert runtime["unit_energy_cost"] == expected
            assert enemy.energy == before - expected
            slot = next(row for row in service.get_state(battle).skill_slots
                        if row["skill_id"] == category and row["side"] == "enemy")
            assert slot["effective_energy_cost"] == expected
        assert enemy.energy == 2
        snapshot = db.get(BattleEffectSnapshot, applied.snapshot_id)
        assert any(row["effect_id"] == EFFECT for row in loads_json(snapshot.full_snapshot_json))
        for remaining in (2, 1, 0):
            service.end_turn(battle.battle_id, EndTurnInput())
            db.refresh(effect)
            assert effect.remaining_turns == remaining
            assert effect.is_active is (remaining > 0)
        assert _effect(db) is None
        slot = next(row for row in service.get_state(battle).skill_slots
                    if row["skill_id"] == "physical" and row["side"] == "enemy")
        assert slot["effective_energy_cost"] == 1
        changes = list(db.scalars(select(EffectChangeEvent).where(
            EffectChangeEvent.effect_id == EFFECT,
        )))
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, applied.event_id)
            assert _effect(db) is None
            assert enemy.energy == 2
            assert len(list(db.scalars(select(EffectChangeEvent).where(
                EffectChangeEvent.effect_id == EFFECT,
            )))) == len(changes)


@pytest.mark.parametrize("completion", ["unknown", "interrupted"])
def test_incomplete_use_does_not_apply_cost_status(session_factory, completion):
    with session_factory() as db:
        battle, service = _setup(db, "skill")
        _cast(service, battle, skill_completion=completion)
        assert _effect(db) is None


def test_void_origin_removes_cost_status_after_replay(session_factory):
    with session_factory() as db:
        battle, service = _setup(db, "skill")
        applied = _cast(service, battle)
        assert _effect(db) is not None
        service.void_event(battle.battle_id, applied.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, applied.event_id)
        assert _effect(db) is None
        assert db.get(BattleEvent, applied.event_id).is_voided
