"""第三批正式技能共享工作台入口，包括分组关闭后的重放和免疫凭据。"""

import pytest

from app.api.v1.endpoints.effects import get_effect
from app.core.config import settings
from app.models.battle import BattleElfState
from app.models.static import EffectDefinition, ElfDefinition
from app.schemas.battle import EndTurnInput, SkillPreviewInput
from app.schemas.event import BattleEventVoidInput, ResourceChangeEventCreate
from app.services.event_replay_service import EventReplayService
from app.services.live_rule_service import groups
from app.services.resource_event_service import ResourceEventService
from app.services.rule_execution_service import RuleExecutionService
from app.tests.test_group_skills import _apply, _layers
from app.tests.test_legacy_rule_overlap import _active, _cast, _setup, session_factory
from app.tests.test_live_rule_groups import _case, _damage
from app.utils.json import dumps_json, loads_json

__all__ = ["session_factory"]


def _prepare(db, name, *extra, types=("normal",), legacy=None):
    case = _case(name)
    case["legacy_effect_ids"] = list(extra)
    if legacy:
        case["legacy_description"] = legacy
    # 如果旧 JSON 也执行，将额外获得双攻。
    case["legacy_operations"] = [dict(op_type="apply_effect", target="actor_side",
                                      effect_id="effect_dual_attack_up_layered", layers=9)]
    battle, service = _setup(db, case)
    db.get(ElfDefinition, "elf_enemy").element_types_json = dumps_json(types)
    db.commit()
    return case, battle, service


def _verify(db, event, expected="verified"):
    _, program, _ = groups(settings.battle_rule_groups)[event.skill_id]
    report = RuleExecutionService(db).preview_saved_skill_event(event, program)
    assert report.status == expected, report.blockers
    assert not report.operations
    return loads_json(event.payload_json, {})


@pytest.mark.parametrize("name,effect,count", [
    ("引燃", "burn", 10), ("烈焰风暴", "burn", 6), ("花火", "burn", 4),
    ("暴风雪", "freeze", 1), ("霜降", "freeze", 4), ("严霜", "freeze", 8),
    ("毒针", "poison", 1), ("腐蚀酸液", "poison", 2), ("毒孢子", "poison", 5),
    ("孢子", "leech_seed", 3), ("通电", "induction", 1),
])
def test_ailment_once_and_replay(session_factory, monkeypatch, name, effect, count):
    with session_factory() as db:
        case, battle, service = _prepare(db, name)
        event = _cast(service, battle, case, hit_result="blocked", hit_index=1, hit_count=1)
        _verify(db, event)
        expected = [("effect_" + effect, "enemy", count, None)]
        assert _active(db) == expected
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        replay = EventReplayService(db)
        replay.replay_from_event("review", event.event_id)
        assert _active(db) == expected
        service.void_event("review", event.event_id, BattleEventVoidInput())
        replay.replay_from_event("review", event.event_id)
        assert not _active(db)


@pytest.mark.parametrize("name,element", [
    ("孢子", "草系"), ("通电", "电"), ("花火", "火"), ("冰点", "ice"), ("毒针", "毒"),
])
def test_dual_type_immunity_is_verified(session_factory, name, element):
    with session_factory() as db:
        case, battle, service = _prepare(db, name, types=("normal", element))
        event = _cast(service, battle, case, response="defense")
        row, = _verify(db, event)["live_rule_results"]
        assert row["status"] == "skipped" and "免疫" in row["reason"]
        assert not _active(db)


@pytest.mark.parametrize("name,against,base,enhanced", [
    ("冰点", "defense", 5, 10), ("剧毒", "defense", 3, 8),
    ("天火", "defense", 10, 30), ("毒囊", "status", 2, 6),
])
@pytest.mark.parametrize("response", [True, False, None])
def test_response_layers(session_factory, name, against, base, enhanced, response):
    with session_factory() as db:
        case, battle, service = _prepare(db, name)
        event = _cast(service, battle, case, condition_flags={
            "response_attack_success": False, f"response_{against}_success": response,
        })
        if response is None:
            assert not _active(db)
            assert _verify(db, event, "blocked")["skill_runtime"]["live_rule"]["unknown"]
        else:
            _verify(db, event)
            assert [row[2] for row in _active(db)] == [enhanced if response else base]


def test_manual_immunity_interruption_unknown_and_extra_use(session_factory, monkeypatch):
    with session_factory() as db:
        case, battle, service = _prepare(db, "毒针", types=())
        _cast(service, battle, case, completion="interrupted", target_poison_immunity=False)
        unknown = _cast(service, battle, case)
        assert _verify(db, unknown, "blocked")["live_rule_results"][0]["status"] == "unknown"
        assert not _active(db)
        monkeypatch.setattr("app.services.battle_service.return_bonuses", lambda *a, **kw: {
            "self": {"elf_id": "elf_self", "next_use_count": 1},
        })
        event = _cast(service, battle, case, target_poison_immunity=False,
                      hit_result="missed", hit_index=1, hit_count=1)
        assert len(_verify(db, event)["live_rule_results"]) == 2
        assert _active(db) == [("effect_poison", "enemy", 2, None)]


@pytest.mark.parametrize("choice,effect,layers", [
    ("option_1", "effect_burn", 7), ("option_2", "effect_physical_defense_down_layered", 9),
])
def test_wildfire_choice(session_factory, choice, effect, layers):
    with session_factory() as db:
        case, battle, service = _prepare(db, "野火")
        event = _cast(service, battle, case, choices=[dict(choice_id="choice_1", option_id=choice)])
        _verify(db, event)
        assert _active(db) == [(effect, "enemy", layers, None)]


@pytest.mark.parametrize("name,key,side", [
    ("以毒攻毒", "effect_magic_attack_up_layered", "self"),
    ("腐化", "effect_dual_attack_down_layered", "enemy"),
])
def test_poison_amount_frozen(session_factory, name, key, side):
    with session_factory() as db:
        case, battle, service = _prepare(db, name, "effect_poison")
        _apply(db, service, "enemy", "effect_poison", 2)
        event = _cast(service, battle, case)
        _apply(db, service, "enemy", "effect_poison", 1)
        _verify(db, event)
        assert _layers(db, side, key) == 6


@pytest.mark.parametrize("damage", [False, True])
def test_condensation_reads_freeze_before_use(session_factory, damage):
    with session_factory() as db:
        case, battle, service = _prepare(db, "冷凝", "effect_freeze")
        _apply(db, service, "enemy", "effect_freeze", 2)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.energy = 6
        db.commit()
        if damage:
            _damage(db, case, skill_completion="completed")
        else:
            _verify(db, _cast(service, battle, case))
        assert actor.energy == 8 - case["candidate"]["provenance"]["basis"]["energy"]


@pytest.mark.parametrize("hp,loss", [(100, 32), (52, 52)])
def test_ailment_preview_before_freeze_matches_turn(session_factory, hp, loss):
    with session_factory() as db:
        _, battle, service = _prepare(
            db, "花火", "effect_poison", "effect_leech_seed", "effect_freeze",
        )
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        enemy.current_hp_value, enemy.current_hp_percent = hp * 5, hp
        for key, count in [("burn", 10), ("poison", 2), ("leech_seed", 3), ("freeze", 4)]:
            _apply(db, service, "enemy", "effect_" + key, count)
        for _ in range(2):
            row = next(e for e in service.get_state(battle).elves if e["side"] == "enemy")
            preview = row["ailment_preview"]
            assert preview["items"][-1]["threshold_percent"] == 20
            assert preview["loss_percent"] == loss, preview
            assert enemy.current_hp_percent == hp
        service.end_turn("review", EndTurnInput())
        assert enemy.current_hp_percent == hp - loss


def test_energy_adjustment_refreshes_ability_damage_and_replays(session_factory):
    with session_factory() as db:
        case, battle, service = _prepare(db, "花火")
        ability = {"name": "囤积", "description": "每有1能量，获得双防+10%。"}
        db.get(ElfDefinition, "elf_enemy").forms_json = dumps_json({"ability": ability})
        db.commit()
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        for energy in (0, 12, 8):
            before = enemy.energy
            event = ResourceEventService(db).create_resource_change_event(
                "review", ResourceChangeEventCreate(
                    target_side="enemy", target_elf_id="elf_enemy", resource_type="energy",
                    change_type="manual_set", value=energy,
                ),
            )
            assert event.resource_change_event.before_value == before
            assert enemy.energy == event.resource_change_event.after_value == energy
            row = next(e for e in service.get_state(battle).elves if e["side"] == "enemy")
            assert row["ability"] == ability
            slot = service.preview_skill("review", SkillPreviewInput(
                side="self", elf_id="elf_self", skill_id=case["candidate"]["id"],
            ))
            target = slot["damage_preview"]["current_target"]
            assert float(target["multipliers"]["stat_stage"]) == pytest.approx(
                1 / (1 + energy / 10), abs=0.0001,
            ), target
            layers = target["damage_layers"]
            assert layers["settlement"]["total"] == target["damage_value"]
            if energy:
                assert layers["defense"]["sources"] == [
                    {"name": "囤积", "value": str(energy / 10)}
                ]
                assert float(layers["power"]["stage_terms"][1]) == pytest.approx(1 + energy / 10)
                assert any(m["effect_name"] == "囤积" for m in target["stat_modifiers"])
        service.void_event("review", event.battle_event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event("review", event.battle_event.event_id)
        assert enemy.energy == 12


@pytest.mark.parametrize("leech_first,expected_gain,expected_hp", [
    (True, 2, 450), (False, 8, 480),
])
def test_leech_preview_interleaves_both_sides_and_caps_heal(
    session_factory, leech_first, expected_gain, expected_hp,
):
    with session_factory() as db:
        _, battle, service = _prepare(db, "孢子", "effect_burn")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        actor.current_hp_value, actor.current_hp_percent = 490, 98
        enemy.panel_stats_json = dumps_json(dict(loads_json(enemy.panel_stats_json, {}), hp=400))
        enemy.current_hp_value = 400
        db.commit()
        rows = [("enemy", "effect_leech_seed"), ("self", "effect_burn")]
        if not leech_first:
            rows.reverse()
        for side, key in rows:
            _apply(db, service, side, key, 5)
        preview = {e["side"]: e["ailment_preview"] for e in service.get_state(battle).elves}
        assert [i["effect_id"] for i in preview["self"]["items"]] == [k for _, k in rows]
        assert preview["enemy"]["loss_percent"] == 10
        assert preview["self"]["loss_percent"] == 10
        assert preview["self"]["gain_percent"] == expected_gain
        assert actor.current_hp_value == 490
        service.end_turn("review", EndTurnInput())
        assert (actor.current_hp_value, enemy.current_hp_value) == (expected_hp, 360)


@pytest.mark.parametrize("estimated_hp,expected,reason", [
    (None, 0, "最大生命未知"), (499, 5.8, "估算"),
])
def test_leech_projection_with_percent_only_target(session_factory, estimated_hp, expected, reason):
    from app.services.turn_settlement_service import TurnSettlementService

    with session_factory() as db:
        _, battle, service = _prepare(db, "孢子")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        actor.current_hp_value, actor.current_hp_percent = 200, 40
        enemy.panel_stats_json, enemy.current_hp_value = "{}", None
        db.commit()
        _apply(db, service, "enemy", "effect_leech_seed", 3)
        settlement = TurnSettlementService(db)
        hp = {enemy.state_id: estimated_hp} if estimated_hp else {}
        rows = settlement.preview_ailments(battle, settlement._load_active_effects("review"), hp)
        assert rows[enemy.state_id]["loss_percent"] == 6
        assert rows[actor.state_id]["gain_percent"] == expected
        assert rows[actor.state_id]["items"][0]["reason"] == reason
        assert actor.current_hp_value == 200 and enemy.current_hp_value is None


def test_leech_preview_prevents_later_freeze(session_factory):
    with session_factory() as db:
        _, battle, service = _prepare(db, "孢子", "effect_freeze", "effect_burn")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value, actor.current_hp_percent = 110, 22
        db.commit()
        _apply(db, service, "enemy", "effect_leech_seed", 3)
        _apply(db, service, "self", "effect_freeze", 4)
        _apply(db, service, "self", "effect_burn", 1)
        row = next(e for e in service.get_state(battle).elves if e["side"] == "self")
        heal, freeze, burn = row["ailment_preview"]["items"]
        assert burn["loss_percent"] == 2
        assert heal["gain_percent"] == 6 and freeze["loss_percent"] == 0
        service.end_turn("review", EndTurnInput())
        assert actor.current_hp_percent == 26


def test_applying_freeze_to_elf_already_at_threshold(session_factory):
    with session_factory() as db:
        _, battle, service = _prepare(db, "霜降")
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        enemy.current_hp_value, enemy.current_hp_percent = 100, 20
        db.commit()
        _apply(db, service, "enemy", "effect_freeze", 3)
        assert not enemy.is_defeated
        _apply(db, service, "enemy", "effect_freeze", 1)
        assert enemy.is_defeated and service.get_state(battle).mana["enemy"] == 3


def test_freeze_checks_damage_immediately_and_replays(session_factory):
    with session_factory() as db:
        case, battle, service = _prepare(db, "花火", "effect_freeze")
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        _apply(db, service, "enemy", "effect_freeze", 4)
        result = _damage(db, case, hp_percent_after=20)
        assert enemy.is_defeated and enemy.current_hp_value == 0
        assert service.get_state(battle).mana["enemy"] == 3
        event_id = result.battle_event.event_id
        replay = EventReplayService(db)
        replay.replay_from_event("review", event_id)
        assert enemy.is_defeated and enemy.current_hp_percent == 0
        service.void_event("review", event_id, BattleEventVoidInput())
        replay.replay_from_event("review", event_id)
        assert not enemy.is_defeated and service.get_state(battle).mana["enemy"] == 4


def test_freeze_earlier_than_burn_intercepts_before_later_heal(session_factory):
    with session_factory() as db:
        _, battle, service = _prepare(db, "孢子", "effect_freeze", "effect_burn")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value, actor.current_hp_percent = 110, 22
        db.commit()
        _apply(db, service, "self", "effect_freeze", 4)
        _apply(db, service, "self", "effect_burn", 1)
        _apply(db, service, "enemy", "effect_leech_seed", 3)
        row = next(e for e in service.get_state(battle).elves if e["side"] == "self")
        assert row["ailment_preview"]["loss_percent"] == 22
        assert row["ailment_preview"]["gain_percent"] == 0
        service.end_turn("review", EndTurnInput())
        assert actor.is_defeated and actor.current_hp_percent == 0


def test_legacy_leech_layer_cap_with_single_damage_and_heal(session_factory):
    with session_factory() as db:
        case, battle, service = _prepare(db, "孢子")
        key = "effect_leech_seed"
        original = db.get(EffectDefinition, key)
        original.max_layers, original.stack_rule = 1, "replace"
        original.data_version = "p0_manual_20260529"
        original.resource_modifier_json = dumps_json(dict(
            loads_json(original.resource_modifier_json, {}), percent_per_layer=0.06,
        ))
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        actor.current_hp_value, actor.current_hp_percent = 200, 40
        enemy.panel_stats_json = dumps_json(dict(loads_json(enemy.panel_stats_json, {}), hp=499))
        enemy.current_hp_value = 499
        db.commit()
        assert get_effect(key, db).max_layers == 99
        _apply(db, service, "enemy", key, 1)
        row = next(e for e in service.get_state(battle).elves if e["side"] == "self")
        assert row["ailment_preview"]["gain_percent"] == 1.8
        service.end_turn("review", EndTurnInput())
        assert (enemy.current_hp_value, actor.current_hp_value) == (490, 209)
        _cast(service, battle, case)
        assert _layers(db, "enemy", key) == 4
        service.end_turn("review", EndTurnInput())
        assert (enemy.current_hp_value, actor.current_hp_value) == (451, 248)
        _apply(db, service, "enemy", key, 98)
        assert _layers(db, "enemy", key) == 99
        assert original.max_layers == 1


@pytest.mark.parametrize("name", ["除厄", "洗礼", "晒太阳", "生日蛋糕"])
def test_cleanse_ordinary_only(session_factory, name):
    with session_factory() as db:
        key = "effect_dual_attack_down_layered"
        positive = "effect_dual_attack_up_layered"
        case, battle, service = _prepare(db, name, key, "effect_poison")
        side = "enemy" if name == "晒太阳" else "self"
        for effect in (key, positive, "effect_poison"):
            _apply(db, service, side, effect, 2)
        event = _cast(service, battle, case)
        _verify(db, event)
        assert _layers(db, side, "effect_poison") == 2
        assert _layers(db, side, key) == (2 if side == "enemy" else 0)
        expected = {"生日蛋糕": 4, "晒太阳": 0}.get(name, 2)
        assert _layers(db, side, positive) == expected
        assert _layers(db, "self", "effect_energy_cost_down_layered") == int(name == "洗礼")


@pytest.mark.parametrize("legacy", [None, "将敌方所有增益，转化成中毒。"])
@pytest.mark.parametrize("immune", [True, False])
def test_poison_conversion_removes_even_on_immunity(session_factory, monkeypatch, legacy, immune):
    with session_factory() as db:
        case, battle, service = _prepare(db, "毒雾", "effect_poison", legacy=legacy,
                                         types=["poison" if immune else "normal"])
        key = "effect_dual_attack_up_layered"
        _apply(db, service, "enemy", key, 3)
        event = _cast(service, battle, case)
        _verify(db, event)
        expected = [] if immune else [("effect_poison", "enemy", 3, None)]
        assert _active(db) == expected
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        replay = EventReplayService(db)
        replay.replay_from_event("review", event.event_id)
        assert _active(db) == expected
        service.void_event("review", event.event_id, BattleEventVoidInput())
        replay.replay_from_event("review", event.event_id)
        assert _active(db) == [(key, "enemy", 3, None)]


def test_double_negative_includes_status_and_excludes_marks(session_factory):
    with session_factory() as db:
        ordinary, status, mark = (
            "effect_dual_attack_down_layered", "effect_poison", "effect_poison_mark",
        )
        case, battle, service = _prepare(db, "落井下毒", ordinary, status, mark)
        for key in (ordinary, status, mark):
            _apply(db, service, "enemy", key, 2)
        _verify(db, _cast(service, battle, case))
        assert [_layers(db, "enemy", key) for key in (ordinary, status, mark)] == [4, 4, 2]


def test_combustion_settles_once_and_reverts(session_factory, monkeypatch):
    with session_factory() as db:
        case, battle, service = _prepare(db, "充分燃烧")
        _apply(db, service, "enemy", "effect_burn", 5)
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        event = _cast(service, battle, case)
        output = _verify(db, event)["live_rule_results"]
        assert len(output) == 2 and output[0]["layers_after"] == 10
        assert _layers(db, "enemy", "effect_burn") == 5
        after = enemy.current_hp_value
        assert 0 < after < 500
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        replay = EventReplayService(db)
        replay.replay_from_event("review", event.event_id)
        assert enemy.current_hp_value == after
        service.void_event("review", event.event_id, BattleEventVoidInput())
        replay.replay_from_event("review", event.event_id)
        # 重放未录入实际血量的敌方时，基线仅确认满血百分比。
        assert enemy.current_hp_value is None and enemy.current_hp_percent == 100
        assert _layers(db, "enemy", "effect_burn") == 5


@pytest.mark.parametrize("name", ["充分燃烧", "生日蛋糕", "落井下毒", "毒雾", "洗礼"])
def test_empty_effect_set_is_not_a_second_write(session_factory, name):
    with session_factory() as db:
        case, battle, service = _prepare(db, name, "effect_poison")
        event = _cast(service, battle, case)
        _verify(db, event)
        assert _active(db) == ([("effect_energy_cost_down_layered", "self", 1, None)]
                               if name == "洗礼" else [])
