"""杠杆置换正式换位、连击去重与撤销重放的集成回归。"""

import pytest
from sqlalchemy import delete, select

from app.battle_engine.schema import TransmissionSlot, TransmissionSnapshot
from app.battle_engine.transmission import preview_transmission
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent, ResourceChangeEvent
from app.models.static import SkillDefinition
from app.schemas.battle import EndTurnInput
from app.schemas.event import BattleEventCreate, BattleEventVoidInput, DamageEventCreate
from app.services import slot_order_service
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.tests import test_core_default_skill as core
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory
LEVER = "自己回复2能量，交换两侧技能位置。"


def _setup(db, center=0, side="self"):
    battle, service, _, _ = core._review_battle(db, "")
    db.execute(delete(BattleSkillSlot).where(
        BattleSkillSlot.battle_id == battle.battle_id,
        BattleSkillSlot.side == side,
        BattleSkillSlot.elf_id == f"elf_{side}",
    ))
    for index in range(4):
        skill_id = f"order_skill_{index}"
        db.add(SkillDefinition(
            skill_id=skill_id, skill_name=f"测试技能{index}", element_type="mechanical",
            skill_category="status", base_energy_cost=0, priority_modifier=0,
            raw_description=LEVER if index == center else "",
            effect_operations_json=dumps_json([
                dict(op_type="resource_change", resource_type="energy", change_type="gain",
                     value=2, target="actor_side", timing="on_skill_use"),
            ] if index == center else []),
            damage_rule_json=dumps_json(dict(manual_review=dict(future_hooks=[
                dict(hook_type="swap_skill_slot_positions", status="reserved"),
            ]))) if index == center else None,
        ))
    db.flush()
    for index in range(4):
        skill_id = f"order_skill_{index}"
        db.add(BattleSkillSlot(
            slot_id=f"order_slot_{index}", battle_id=battle.battle_id,
            side=side, elf_id=f"elf_{side}", skill_id=skill_id, slot_index=index,
            current_power=31 + index, current_energy_cost=0,
        ))
    db.flush()
    actor = db.scalar(select(BattleElfState).where(BattleElfState.side == side))
    actor.energy = 3
    db.commit()
    return battle, service, actor


def _order(db):
    return [row.slot_id for row in db.scalars(select(BattleSkillSlot).where(
        BattleSkillSlot.slot_id.like("order_slot_%"),
        BattleSkillSlot.deleted_at.is_(None),
    ).order_by(BattleSkillSlot.slot_index))]


def _cast(service, battle, index=0, side="self", **facts):
    return service.create_event(battle.battle_id, BattleEventCreate(
        event_type="skill_use", turn_number=battle.turn_number,
        actor_side=side, actor_elf_id=f"elf_{side}",
        skill_id=f"order_skill_{index}", skill_confirmed=True, payload_json=dumps_json(facts),
    ))


def _swapped(order, source):
    result = list(order)
    center = result.index(source)
    left, right = (center - 1) % 4, (center + 1) % 4
    result[left], result[right] = result[right], result[left]
    return result


@pytest.mark.parametrize("center", range(4))
@pytest.mark.parametrize("side", ["self", "enemy"])
def test_ring_swap_and_energy_execute_once(session_factory, center, side):
    with session_factory() as db:
        battle, service, actor = _setup(db, center, side)
        before = _order(db)
        event = _cast(service, battle, center, side)
        db.expire_all()
        expected = _swapped(before, f"order_slot_{center}")
        assert actor.energy == 5
        report, = loads_json(event.payload_json)["slot_order_changes"]
        assert report["source_slot_id"] == f"order_slot_{center}" and report["status"] == "applied"
        assert _order(db) == expected
        assert report["initial_order"] == before and report["final_order"] == expected
        assert report["source_slot_id"] == f"order_slot_{center}"
        for index in range(4):
            assert db.get(BattleSkillSlot, f"order_slot_{index}").current_power == 31 + index
        assert len(list(db.scalars(select(ResourceChangeEvent).where(
            ResourceChangeEvent.battle_event_id == event.event_id,
            ResourceChangeEvent.resource_type == "energy",
        )))) == 1
        # 重放不重新执行资源操作，也不把换位再次翻转。
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _order(db) == expected


@pytest.mark.parametrize("completion", ["unknown", "interrupted"])
def test_incomplete_use_cannot_forge_swap(session_factory, completion):
    with session_factory() as db:
        battle, service, _ = _setup(db)
        before = _order(db)
        event = _cast(service, battle, skill_completion=completion,
                      slot_order_changes=[dict(status="applied", final_order=before[::-1])])
        assert not loads_json(event.payload_json).get("slot_order_changes")
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _order(db) == before


def test_dead_actor_and_incomplete_enemy_slots_do_not_guess(session_factory):
    with session_factory() as db:
        battle, service, actor = _setup(db)
        before = _order(db)
        actor.is_defeated, actor.current_hp_percent = True, 0
        event = _cast(service, battle)
        assert "slot_order_changes" not in loads_json(event.payload_json)
        assert _order(db) == before
        actor.is_defeated, actor.current_hp_percent = False, 100
        db.get(BattleSkillSlot, "order_slot_3").deleted_at = event.created_at
        event = _cast(service, battle)
        assert loads_json(event.payload_json)["slot_order_changes"][0]["status"] == "unknown"
        assert _order(db) == before[:3]


def test_multiple_swaps_void_either_source_and_repeat_replay(session_factory):
    with session_factory() as db:
        battle, service, _ = _setup(db)
        db.get(SkillDefinition, "order_skill_1").raw_description = LEVER
        db.commit()
        baseline = _order(db)
        first = _cast(service, battle)
        second = _cast(service, battle, 1)
        assert _order(db) == _swapped(_swapped(baseline, "order_slot_0"), "order_slot_1")
        service.void_event(battle.battle_id, first.event_id, BattleEventVoidInput())
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
            assert _order(db) == _swapped(baseline, "order_slot_1")
        service.void_event(battle.battle_id, second.event_id, BattleEventVoidInput())
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, second.event_id)
            assert _order(db) == baseline


def test_extra_uses_swap_independently_and_replay_stays_stable(session_factory):
    with session_factory() as db:
        battle, _, actor = _setup(db)
        baseline = _order(db)
        event = BattleEvent(event_id="double_swap", battle_id=battle.battle_id,
                            event_type="skill_use", actor_side="self", actor_elf_id="elf_self",
                            turn_number=battle.turn_number, skill_id="order_skill_0")
        payload = {}
        slot_order_service.swap_after_use(
            db, event, actor, db.get(SkillDefinition, "order_skill_0"),
            dict(effective_use_count=2, slot_id="order_slot_0"), payload,
        )
        event.payload_json = dumps_json(payload)
        db.add(event)
        db.commit()
        assert len(payload["slot_order_changes"]) == 2 and _order(db) == baseline
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
            assert _order(db) == baseline


def test_void_swap_does_not_return_via_later_transmission(session_factory):
    with session_factory() as db:
        battle, service, _ = _setup(db)
        db.get(SkillDefinition, "order_skill_1").raw_description = "传动1。"
        db.commit()
        baseline = _order(db)
        first = _cast(service, battle)
        service.end_turn(battle.battle_id, EndTurnInput())
        expected = preview_transmission(TransmissionSnapshot(slots=tuple(
            TransmissionSlot(slot_id=key, skill_id=key.replace("slot", "skill"),
                             layers=1 if key == "order_slot_1" else 0)
            for key in baseline
        )))
        service.void_event(battle.battle_id, first.event_id, BattleEventVoidInput())
        for _ in range(2):
            EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
            assert _order(db) == [slot.slot_id for slot in expected.final_slots]


def test_linked_damage_never_swaps_twice(session_factory):
    with session_factory() as db:
        battle, service, _ = _setup(db)
        event = _cast(service, battle)
        after = _order(db)
        DamageEventService(db).create_damage_event(battle.battle_id, DamageEventCreate(
            turn_number=battle.turn_number, attacker_side="self", attacker_elf_id="elf_self",
            defender_side="enemy", defender_elf_id="elf_enemy", skill_id="order_skill_0",
            skill_confirmed=True, damage_display_type="single_damage", damage_value=0,
            action_event_id=event.event_id, sync_observation=False,
        ))
        assert _order(db) == after


def test_independent_damage_segments_swap_at_completion_once(session_factory):
    with session_factory() as db:
        battle, _, _ = _setup(db)
        before = _order(db)
        for index in (1, 2):
            DamageEventService(db).create_damage_event(battle.battle_id, DamageEventCreate(
                turn_number=battle.turn_number, attacker_side="self", attacker_elf_id="elf_self",
                defender_side="enemy", defender_elf_id="elf_enemy", skill_id="order_skill_0",
                skill_confirmed=True, damage_display_type="single_damage", damage_value=0,
                hit_count=2, hit_index=index, hit_result="connected", sync_observation=False,
                skill_completion="completed" if index == 2 else None,
            ))
            assert _order(db) == (before if index == 1 else _swapped(before, "order_slot_0"))
