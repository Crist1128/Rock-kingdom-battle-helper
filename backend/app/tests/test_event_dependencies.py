"""关联作废只沿显式来源传播，重放和估计兼容旧库未级联的记录。"""

import pytest
from sqlalchemy import func, select

from app.models.battle import BattleElfState
from app.models.event import BattleEvent
from app.schemas.event import BattleEventCorrectInput, BattleEventVoidInput
from app.services.event_dependency_service import EventDependencies
from app.services.event_replay_service import EventReplayService
from app.tests import test_defeat_growth as growth
from app.utils.json import dumps_json, loads_json

session_factory = growth.session_factory


def _event(key, kind="damage", battle="review", **payload):
    return BattleEvent(event_id=key, battle_id=battle, turn_number=1, event_type=kind,
                       is_voided=False, payload_json=dumps_json(payload))


def test_dependency_graph_handles_long_chains_cycles_and_missing_sources():
    rows = [_event("root"), _event("cycle_a", action_event_id="cycle_b"),
            _event("cycle_b", action_event_id="cycle_a"),
            _event("orphan", action_event_id="missing")]
    for i in range(1200):
        rows.append(_event(f"child_{i}", action_event_id=f"child_{i-1}" if i else "root"))
    graph = EventDependencies(rows)
    assert graph.invalid_ids() == {"missing", "orphan"}
    rows[0].is_voided = True
    assert len(graph.invalid_ids()) == 1203
    assert graph.descendants(("cycle_a",)) == {"cycle_a", "cycle_b"}


@pytest.mark.parametrize("legacy", [False, True])
def test_void_origin_removes_damage_hp_growth_and_estimate_evidence(session_factory, legacy):
    with session_factory() as db:
        _, service, cast = growth._setup(db)
        enemy = db.scalar(select(BattleElfState).where(BattleElfState.side == "enemy"))
        cast()
        root = growth._action(db)
        result = growth._damage(db, root.event_id, hp_percent_after=0,
                                post_damage_defeat_condition=True)
        linked = db.get(BattleEvent, result.battle_event.event_id)
        independent = _event("independent", "effect_trigger", trigger_type="manual")
        db.add(independent)
        db.commit()
        assert enemy.is_defeated and growth._power(db) == 150
        if legacy:
            root.is_voided = True
            db.commit()
        else:
            service.void_event("review", root.event_id, BattleEventVoidInput(reason="原出招有误"))
            assert linked.is_voided
            audit = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "event_voided"))
            assert linked.event_id in loads_json(audit.payload_json)["dependent_event_ids"]
        report = EventReplayService(db).replay_from_event("review", root.event_id)
        assert enemy.current_hp_percent == 100 and not enemy.is_defeated
        assert growth._power(db) == 75
        assert not independent.is_voided
        assert report["replayed_observation_count"] == 0
        assert not any(row.event.event_id == linked.event_id
                       for turn in service.get_timeline("review") for row in turn.events)


def test_void_cascades_returns_settlements_and_burst_but_keeps_corrections(session_factory):
    with session_factory() as db:
        _, service, cast = growth._setup(db)
        cast()
        root = growth._action(db)
        end = _event("end", "turn_end")
        switch = _event("return", "switch_elf", turn_end_event_id="end",
                        return_sources=[root.event_id],
                        switch_in_settlement_events=[{"battle_event_id": "entry_damage"}])
        burst = _event("burst", "effect_trigger", trigger_type="burst", source_event_id="return")
        rows = [end, switch, burst, _event("entry_damage"),
                _event("followup", trigger_battle_event_id="entry_damage"),
                _event("correction", "effect_trigger")]
        rows[-1].corrected_event_id = root.event_id
        db.add_all(rows)
        db.commit()
        service.void_event("review", root.event_id, BattleEventVoidInput())
        assert all(row.is_voided for row in rows[1:-1])
        assert not end.is_voided and not rows[-1].is_voided
        # 已作废的根也可补齐旧库漏掉的级联，重试不重复审计。
        burst.is_voided = False
        db.commit()
        service.void_event("review", root.event_id, BattleEventVoidInput())
        assert burst.is_voided
        count = select(func.count()).select_from(BattleEvent).where(
            BattleEvent.event_type == "event_voided")
        before = db.scalar(count)
        service.void_event("review", root.event_id, BattleEventVoidInput())
        assert db.scalar(count) == before


def test_correct_original_cascades_without_invalidating_replacement(session_factory):
    with session_factory() as db:
        _, service, cast = growth._setup(db)
        cast()
        root = growth._action(db)
        linked = growth._damage(db, root.event_id)
        replacement = service.correct_event("review", root.event_id, BattleEventCorrectInput(
            replacement_event={"event_type": "effect_trigger", "turn_number": 1},
            reason="重新录入",
        ))
        assert root.is_voided and db.get(BattleEvent, linked.battle_event.event_id).is_voided
        assert replacement.corrected_event_id == root.event_id and not replacement.is_voided
