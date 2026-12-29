"""正式子包、逐次释放和关闭分组的历史兼容。"""

import pytest

from app.api.v1.endpoints.rule_preview import live_choices
from app.api.v1.endpoints.skills import get_skill
from app.core.config import settings
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.schemas.battle import EndTurnInput, SkillPreviewInput
from app.schemas.event import BattleEventVoidInput, DamageEventCreate
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.services.live_rule_service import groups
from app.tests.test_legacy_rule_overlap import (
    UNRESOLVED_SEMANTIC_CASES,
    _active,
    _cast,
    _setup,
    session_factory,
)
from app.utils.json import dumps_json, loads_json

__all__ = ["session_factory"]


def _case(name):
    definition = next(d for _, _, d in groups(settings.battle_rule_groups).values()
                      if d.name == name)
    return dict(candidate=definition.model_dump(), legacy_operations=[],
                legacy_description=definition.provenance.description)


@pytest.mark.parametrize("rollback", [False, True])
def test_dragon_bite_double_use_and_rollback(session_factory, monkeypatch, rollback):
    with session_factory() as db:
        case, = UNRESOLVED_SEMANTIC_CASES
        battle, service = _setup(db, case)
        monkeypatch.setattr("app.services.battle_service.return_bonuses", lambda *a, **kw: {
            "self": {"elf_id": "elf_self", "next_use_count": 1},
        })
        if rollback:
            monkeypatch.setattr(settings, "battle_rule_groups", ())
        event = _cast(service, battle, case)
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        assert ("live_rule" in runtime) != rollback
        assert runtime["unit_energy_cost"] == 3 and runtime["effective_energy_cost"] == 6
        expected = [("effect_dragon_bite_mark", "self", 2, None),
                    ("effect_dual_attack_up_layered", "self", 3, None)]
        assert _active(db) == expected
        monkeypatch.setattr(settings, "battle_rule_groups", ("support",) if rollback else ())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == expected
        service.void_event(battle.battle_id, event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event(battle.battle_id, event.event_id)
        assert _active(db) == []


@pytest.mark.parametrize("index", [0, 1, 2, 3, None])
def test_mechanical_slot_never_uses_discovery_order(session_factory, index):
    with session_factory() as db:
        case = _case("啮合传递")
        battle, service = _setup(db, case)
        if index is not None:
            db.add(BattleSkillSlot(slot_id="gear", battle_id=battle.battle_id,
                                   slot_index=index, side="self", elf_id="elf_self",
                                   skill_id=case["candidate"]["id"], manual_override=True))
            db.commit()
        event = _cast(service, battle, case)
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        assert bool(runtime["live_rule"]["unknown"]) == (index is None)
        expected = [("effect_speed_up_layered", "self", 3, None)]
        if index in (0, 2):
            expected.append(("effect_physical_attack_up_layered", "self", 8, None))
        assert _active(db) == sorted(expected)


def test_choice_from_bundled_group_and_independent_damage(session_factory, monkeypatch):
    with session_factory() as db:
        case = _case("冰裂")
        battle, _ = _setup(db, case)
        choice, = live_choices(db)
        assert choice.skill_id == case["candidate"]["id"]
        assert choice.choices[0].options[1].id == "option_2"
        damage = DamageEventService(db)
        fields = dict(attacker_side="self", attacker_elf_id="elf_self",
                      defender_side="enemy", defender_elf_id="elf_enemy", skill_confirmed=True,
                      skill_id=choice.skill_id, damage_display_type="single_damage",
                      damage_value=10, sync_observation=False)
        damage.create_damage_event(battle.battle_id, DamageEventCreate(
            **fields, choices=[dict(choice_id="choice_1", option_id="option_2")],
        ))
        assert _active(db) == [("effect_speed_down_layered", "enemy", 2, None)]
        monkeypatch.setattr(settings, "battle_rule_groups", ("support",))
        assert not live_choices(db)


def _charge(db, name):
    case = _case(name)
    case["legacy_effect_ids"] = ["effect_charge_ready", "effect_next_charge_free"]
    battle, service = _setup(db, case)
    return case, battle, service, db.get(BattleElfState, "state_review_self_elf_self")


def _preview(service, case):
    return service.preview_skill("review", SkillPreviewInput(
        side="self", elf_id="elf_self", skill_id=case["candidate"]["id"],
    ))


@pytest.mark.parametrize("outcome", ["success", "interrupted", "defeated", "expire"])
def test_charge_single_payment_and_release(session_factory, outcome):
    with session_factory() as db:
        case, battle, service, actor = _charge(db, "咒火")
        _cast(service, battle, case)
        assert actor.energy == 7 and [e[0] for e in _active(db)] == ["effect_charge_ready"]
        with pytest.raises(ValueError, match="下一回合"):
            _cast(service, battle, case)
        db.rollback()
        service.end_turn("review", EndTurnInput())
        assert _preview(service, case)["effective_energy_cost"] == 0
        if outcome == "expire":
            service.end_turn("review", EndTurnInput())
        else:
            _cast(service, battle, case, charge_release_outcome=outcome)
        assert actor.energy == 7
        assert _active(db) == ([("effect_dragon_bite_mark", "self", 2, None)]
                               if outcome == "success" else [])


def test_charge_history_counts_only_preparation(session_factory):
    with session_factory() as db:
        case, battle, service, actor = _charge(db, "画龙点睛")
        for phase in ("prepare", "release", "prepare", "release", "bypass", "bypass"):
            assert _preview(service, case)["charge_preview"]["phase"] == phase
            _cast(service, battle, case)
            service.end_turn("review", EndTurnInput())
        assert _preview(service, case)["charge_preview"]["count"] == 2
        assert actor.energy == 6


def _damage(db, case, **facts):
    return DamageEventService(db).create_damage_event("review", DamageEventCreate(
        attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
        defender_elf_id="elf_enemy", skill_confirmed=True, skill_id=case["candidate"]["id"],
        damage_display_type="single_damage", damage_value=10, **facts,
    ))


@pytest.mark.parametrize("linked", [False, True])
def test_charge_received_power(session_factory, linked):
    with session_factory() as db:
        case, battle, service, actor = _charge(db, "怨力打击")
        prepared = _cast(service, battle, case)
        service.end_turn("review", EndTurnInput())
        facts = dict(charge_received_attack=True, charge_received_attack_power=110)
        if linked:
            event = _cast(service, battle, case, **facts)
            facts = dict(action_event_id=event.event_id)
        result = _damage(db, case, **facts)
        assert loads_json(result.damage_event.formula_context_json, {})["base_power"] == 330
        assert actor.energy == 7 and not _active(db)
        service.void_event("review", prepared.event_id, BattleEventVoidInput())
        assert db.get(BattleEvent, result.battle_event.event_id).is_voided
        if linked:
            assert event.is_voided


@pytest.mark.parametrize("override", [None, 240])
def test_charge_missing_power_and_frozen_override(session_factory, override):
    with session_factory() as db:
        case, battle, service, _ = _charge(db, "怨力打击")
        start = _cast(service, battle, case)
        service.end_turn("review", EndTurnInput())
        slot_id = loads_json(start.payload_json, {})["skill_runtime"]["slot_id"]
        slot = db.get(BattleSkillSlot, slot_id)
        slot.current_power = override
        db.commit()
        event = _cast(service, battle, case)
        slot.current_power = 500
        db.commit()
        result = _damage(db, case, action_event_id=event.event_id)
        context = loads_json(result.damage_event.formula_context_json, {})
        payload = loads_json(result.battle_event.payload_json, {})
        assert context["base_power"] == override
        if override is None:
            assert payload["estimate_skipped_reason"] == "charge_power_unknown"
            assert not payload["sync_observation"]
            assert not result.inference_result["estimate_updated"]
        else:
            assert "estimate_skipped_reason" not in payload


@pytest.mark.parametrize("response", [None, "attack", False])
def test_charge_defense_confirmed_by_later_damage(session_factory, response):
    with session_factory() as db:
        case, battle, service, actor = _charge(db, "龙血")
        db.get(SkillDefinition, case["candidate"]["id"]).damage_rule_json = dumps_json(
            dict(damage_reduction=0.7, response_rule=dict(target="attack")),
        )
        db.commit()
        event = _cast(service, battle, case, response=response)
        assert bool(_active(db)) == (response == "attack")
        result = DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="enemy", attacker_elf_id="elf_enemy", defender_side="self",
            defender_elf_id="elf_self", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type="single_damage", damage_value=10, sync_observation=False,
        ))
        payload = loads_json(result.battle_event.payload_json, {})
        assert payload["defense_response_event_id"] == event.event_id
        changes = payload.get("post_damage_effect_operation_results", [])
        assert len([r for r in changes if r.get("effect_id") == "effect_next_charge_free"]) == (
            1 if response is None else 0
        )
        assert actor.energy == 8 and bool(_active(db)) == (response is not False)


def test_charge_missing_source_records_only_damage(session_factory):
    with session_factory() as db:
        case, _, service, actor = _charge(db, "龙之爪牙")
        assert _preview(service, case)["charge_preview"]["hits"] == 5
        result = _damage(db, case)
        payload = loads_json(result.battle_event.payload_json, {})
        assert payload["estimate_skipped_reason"] == "charge_source_unknown"
        assert not payload["sync_observation"] and result.damage_event.damage_value == 10
        assert actor.energy == 10 and not _active(db)


def test_charge_release_after_group_disabled(session_factory, monkeypatch):
    with session_factory() as db:
        case, battle, service, actor = _charge(db, "咒火")
        _cast(service, battle, case)
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        service.end_turn("review", EndTurnInput())
        assert _preview(service, case)["effective_energy_cost"] == 0
        event = _cast(service, battle, case)
        assert loads_json(event.payload_json, {})["skill_runtime"]["live_rule"]["group"] == "charge"
        assert actor.energy == 7 and _active(db) == [("effect_dragon_bite_mark", "self", 2, None)]


@pytest.mark.parametrize("completion", ["completed", "interrupted"])
def test_charge_change_and_consume_waiver_on_next_action(session_factory, completion):
    with session_factory() as db:
        case, battle, service, actor = _charge(db, "咒火")
        blood = _case("龙血")
        definition = blood["candidate"]
        db.add(SkillDefinition(
            skill_id=definition["id"], skill_name="龙血", skill_category="defense",
            raw_description=blood["legacy_description"], element_type="dragon",
            base_energy_cost=2, priority_modifier=0,
        ))
        ordinary = dict(candidate=dict(id="skill_attack"))
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        db.commit()
        _cast(service, battle, case)
        service.end_turn("review", EndTurnInput())
        assert _preview(service, ordinary)["charge_preview"]["phase"] == "locked"
        assert _preview(service, blood)["charge_preview"]["phase"] == "cancel"
        with pytest.raises(ValueError, match="蓄力中只能"):
            _cast(service, battle, ordinary)
        db.rollback()
        _cast(service, battle, blood, response="attack")
        assert actor.energy == 5 and [e[0] for e in _active(db)] == ["effect_next_charge_free"]
        service.end_turn("review", EndTurnInput())
        assert _preview(service, case)["charge_preview"]["phase"] == "bypass"
        _cast(service, battle, ordinary, completion=completion)
        assert not _active(db)


def test_choice_separated_segments_use_first_selection(session_factory, monkeypatch):
    with session_factory() as db:
        case = _case("冰裂")
        battle, service = _setup(db, case)
        _cast(service, battle, case, completion=None, hit_index=1, hit_count=2,
              choices=[dict(choice_id="choice_1", option_id="option_1")])
        assert not _active(db)
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        _cast(service, battle, case, hit_index=2, hit_count=2)
        assert _active(db) == [("effect_physical_defense_down_layered", "enemy", 3, None)]


@pytest.mark.parametrize("name,cost", [("水炮", 4), ("水刃", 1), ("天洪", 1), ("重击", 3)])
def test_cost_growth_once_after_success_and_replay(session_factory, monkeypatch, name, cost):
    with session_factory() as db:
        case = _case(name)
        battle, service = _setup(db, case)
        event = _cast(service, battle, case, response="status")
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        assert runtime["unit_energy_cost"] == case["candidate"]["provenance"]["basis"]["energy"]
        slot = db.get(BattleSkillSlot, runtime["slot_id"])
        assert slot.current_energy_cost == cost
        _damage(db, case, action_event_id=event.event_id)
        assert slot.current_energy_cost == cost
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        replay = EventReplayService(db)
        replay.replay_from_event("review", event.event_id)
        assert slot.current_energy_cost == cost
        service.void_event("review", event.event_id, BattleEventVoidInput())
        replay.replay_from_event("review", event.event_id)
        assert slot.current_energy_cost is None


def test_growth_double_use_and_floor(session_factory, monkeypatch):
    with session_factory() as db:
        case = _case("水炮")
        battle, service = _setup(db, case)
        monkeypatch.setattr("app.services.battle_service.return_bonuses", lambda *a, **kw: {
            "self": {"elf_id": "elf_self", "next_use_count": 1},
        })
        event = _cast(service, battle, case)
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        assert runtime["effective_energy_cost"] == 10
        slot = db.get(BattleSkillSlot, runtime["slot_id"])
        assert slot.current_energy_cost == 3
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.energy = 10
        db.commit()
        for cost in [1, 0, 0]:
            _cast(service, battle, case)
            assert slot.current_energy_cost == cost


@pytest.mark.parametrize("name,starfall,poison,expected", [
    ("心灵洞悉", 0, 0, 0), ("心灵洞悉", 2, 3, 7),
    ("量子涨落", 0, 3, 3), ("量子涨落", 2, 3, 2),
])
def test_marks_use_frozen_side_layers(session_factory, name, starfall, poison, expected):
    from app.tests.test_group_skills import _apply, _layers

    with session_factory() as db:
        case = _case(name)
        key = "effect_starfall_mark"
        case["legacy_effect_ids"] = [key, "effect_poison_mark", "effect_poison"]
        battle, service = _setup(db, case)
        _apply(db, service, "enemy", "effect_poison", 1)
        if starfall:
            _apply(db, service, "enemy", key, starfall)
        if poison:
            _apply(db, service, "enemy", "effect_poison_mark", poison)
        _cast(service, battle, case)
        assert _layers(db, "enemy", key) == expected


@pytest.mark.parametrize("hp,expected", [(50, 0), (51, 5)])
def test_hp_above_threshold_on_damage_input(session_factory, hp, expected):
    with session_factory() as db:
        case = _case("极限撕裂")
        _setup(db, case)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value, actor.current_hp_percent = hp * 5, hp
        db.commit()
        _damage(db, case, skill_completion="completed")
        assert _active(db) == ([("effect_dual_attack_down_layered", "self", expected, None)]
                               if expected else [])


def test_refill_uses_single_cost(session_factory):
    from app.tests.test_group_skills import _apply, _layers

    with session_factory() as db:
        case = _case("续杯")
        case["legacy_effect_ids"] = ["effect_energy_cost_down_layered"]
        battle, service = _setup(db, case)
        _apply(db, service, "self", "effect_energy_cost_down_layered", 1)
        event = _cast(service, battle, case)
        assert loads_json(event.payload_json, {})["skill_runtime"]["unit_energy_cost"] == 1
        assert _layers(db, "self", "effect_dual_attack_up_layered") == 10


@pytest.mark.parametrize("name,choice,bonus,hits", [
    ("迫近攻击", None, 45, 0), ("吹火", None, 20, 0),
    ("试飞", "option_1", 10, 0), ("试飞", "option_2", 0, 1),
    ("乘胜追击", None, 0, 1),
    ("孢子爆散", None, 0, 2),
])
def test_growth_bound_to_successful_use(session_factory, monkeypatch, name, choice, bonus, hits):
    with session_factory() as db:
        case = _case(name)
        key = "effect_skill_slot_hit_count_up_persistent"
        case["legacy_effect_ids"] = [key]
        battle, service = _setup(db, case)
        choices = [dict(choice_id="choice_1", option_id=choice)] if choice else []
        _cast(service, battle, case, completion="interrupted", choices=choices)
        event = _cast(service, battle, case, choices=choices)
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        slot = db.get(BattleSkillSlot, runtime["slot_id"])
        assert runtime["current_power"] is None
        base = case["candidate"]["provenance"]["basis"]["power"]
        expected = base + bonus if bonus else None
        assert slot.current_power == expected
        assert _active(db) == ([(key, "self", hits, None)] if hits else [])
        if bonus:
            damage = _damage(db, case, action_event_id=event.event_id)
            assert loads_json(damage.damage_event.formula_context_json, {})["base_power"] == base
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        replay = EventReplayService(db)
        replay.replay_from_event("review", event.event_id)
        assert slot.current_power == expected
        assert _active(db) == ([(key, "self", hits, None)] if hits else [])
        service.void_event("review", event.event_id, BattleEventVoidInput())
        replay.replay_from_event("review", event.event_id)
        assert slot.current_power is None and not _active(db)


def test_spore_burst_legacy_base_and_growth(session_factory, monkeypatch):
    with session_factory() as db:
        case = _case("孢子爆散")
        case["legacy_effect_ids"] = ["effect_skill_slot_hit_count_up_persistent"]
        case["legacy_description"] = "造成物伤，1连击，每次使用后，本技能连击数永久+2。"
        battle, service = _setup(db, case)
        skill_id = case["candidate"]["id"]
        db.get(SkillDefinition, skill_id).hit_rule_json = dumps_json({"hit_count": 1})
        db.commit()
        assert loads_json(get_skill(skill_id, db).hit_rule_json, {})["hit_count"] == 2
        preview = service.preview_skill("review", SkillPreviewInput(
            side="self", elf_id="elf_self", skill_id=skill_id,
        ))
        assert "2连击" in preview["skill_description"]
        assert preview["damage_preview"]["current_target"]["hit_count"] == 2
        for hits in (2, 4):
            event = _cast(service, battle, case)
            runtime = loads_json(event.payload_json, {})["skill_runtime"]
            assert runtime["effective_hit_count"] == hits
            with monkeypatch.context() as patch:
                if hits == 4:
                    patch.setattr(settings, "battle_rule_groups", ())
                damage = _damage(db, case, action_event_id=event.event_id)
            assert loads_json(damage.damage_event.formula_context_json, {})["hit_count"] == hits
            slots = service.get_state(battle).skill_slots
            slot = next(s for s in slots if s["skill_id"] == skill_id)
            assert slot["damage_preview"]["current_target"]["hit_count"] == hits + 2
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        assert loads_json(get_skill(skill_id, db).hit_rule_json, {})["hit_count"] == 1


@pytest.mark.parametrize("name,turn,energy,leave", [
    ("勾魂", 1, 8, False), ("离魂术", 1, 5, False), ("离魂术", 2, 5, True),
])
def test_steal_energy_and_entry_protection(session_factory, name, turn, energy, leave):
    with session_factory() as db:
        case = _case(name)
        battle, service = _setup(db, case)
        if turn == 2:
            service.end_turn("review", EndTurnInput())
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        actor.energy, target.energy = 6, 1
        db.commit()
        data = loads_json(_cast(service, battle, case).payload_json, {})
        assert (actor.energy, target.energy) == (energy, 0)
        assert bool(data.get("self_leave_battlefield")) == leave
        if name == "离魂术" and not leave:
            assert data["live_rule_results"][-1]["reason"] == "cannot_force_leave_on_entry_turn"
