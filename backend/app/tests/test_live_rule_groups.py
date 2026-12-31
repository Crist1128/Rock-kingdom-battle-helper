"""正式子包、逐次释放和关闭分组的历史兼容。"""

import pytest

from app.api.v1.endpoints.rule_preview import live_choices
from app.api.v1.endpoints.skills import get_skill
from app.core.config import settings
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import ElfDefinition, SkillDefinition
from app.schemas.battle import EndTurnInput, SkillPreviewInput
from app.schemas.event import BattleEventVoidInput, DamageEventCreate
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.services.live_rule_service import battle_skill_view, groups
from app.tests.test_legacy_rule_overlap import (
    UNRESOLVED_SEMANTIC_CASES,
    _active,
    _cast,
    _setup,
    session_factory,
)
from app.utils.json import dumps_json, loads_json

__all__ = ["session_factory"]


MULTIHIT_TEXT = {
    "三连破": "自己获得物攻+30%，3连击。",
    "花炮": "2连击，每次连击自己获得魔攻+60%。",
    "易燃物质": "造成魔伤，2连击，每次连击使敌方获得2层灼烧。",
    "冰捆缚": "2连击，每次连击敌方获得全技能能耗+1。",
    "连续毒针": "造成物伤，2连击，每次连击使敌方获得1层中毒。",
    "星链": "2连击，每次连击使敌方获得1层星陨印记。",
    "电离爆破": "敌方获得魔攻-20%，速度-20，2连击。",
}


def _old_multihit(skill_id, name, category, effects):
    basis = dict(category=category, energy=1, element="normal",
                 power=None if category == "status" else 25)
    return dict(candidate=dict(id=skill_id, name=name, branches=[], provenance=dict(basis=basis)),
                legacy_effect_ids=effects, legacy_description=MULTIHIT_TEXT[name],
                legacy_operations=[dict(op_type="apply_effect", target="enemy_side",
                                        effect_id=effects[0], layers=9, timing="after_damage")])


@pytest.mark.parametrize("skill_id,name,category,hits,effect_id,layers", [
    ("rocom_skill_a3604cfd83", "三连破", "status", 3,
     "effect_physical_attack_up_layered", 3),
    ("rocom_skill_feb29d2c03", "花炮", "status", 2,
     "effect_magic_attack_up_layered", 6),
    ("rocom_skill_32cd578268", "易燃物质", "magic", 2, "effect_burn", 2),
    ("rocom_skill_b1031554ca", "冰捆缚", "status", 2,
     "effect_energy_cost_up_layered", 1),
    ("rocom_skill_7758d694bf", "连续毒针", "physical", 2, "effect_poison", 1),
    ("rocom_skill_0b5524a6dc", "星链", "status", 2, "effect_starfall_mark", 1),
])
def test_old_package_multihit_status_view_is_dynamic(
    session_factory, skill_id, name, category, hits, effect_id, layers,
):
    skill = SkillDefinition(
        skill_id=skill_id, skill_name=name, raw_description=MULTIHIT_TEXT[name],
        element_type="normal", skill_category=category, base_power=None,
        base_energy_cost=1, priority_modifier=0, hit_rule_json="{}",
        effect_operations_json="[]",
    )
    view = battle_skill_view(skill)
    hit_rule = loads_json(view.hit_rule_json, {})
    operations = loads_json(view.effect_operations_json, [])
    assert hit_rule["hit_count"] == hits
    assert operations[0]["effect_id"] == effect_id
    assert operations[0]["layers_per_hit"] == layers
    assert operations[0]["layers_from"] == "current_hit_count"
    assert skill.effect_operations_json == "[]"
    with session_factory() as db:
        case = _old_multihit(skill_id, name, category, [effect_id])
        battle, service = _setup(db, case)
        event = _cast(service, battle, case, response=False)
        from app.services.rule_execution_service import RuleExecutionService
        report = RuleExecutionService(db).preview_saved_skill_event(
            event, groups(settings.battle_rule_groups)[case["candidate"]["id"]][1],
        )
        assert report.status == "verified", report.blockers
        side = "self" if name in {"三连破", "花炮"} else "enemy"
        expected = [(effect_id, side, hits * layers, None)]
        assert _active(db) == expected
        if category != "status":
            _damage(db, case, action_event_id=event.event_id)
            assert _active(db) == expected
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert _active(db) == expected
        service.void_event("review", event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert not _active(db)


def test_electric_ion_burst_compat_restores_both_debuffs(session_factory):
    skill = SkillDefinition(
        skill_id="rocom_skill_b4c8cd2b16", skill_name="电离爆破",
        raw_description="敌方获得魔攻-20%，速度-20，2连击。",
        element_type="electric", skill_category="status", base_power=None,
        base_energy_cost=1, priority_modifier=0, hit_rule_json="{}",
        effect_operations_json="[]",
    )
    view = battle_skill_view(skill)
    assert loads_json(view.hit_rule_json, {})["hit_count"] == 2
    assert {item["effect_id"] for item in loads_json(view.effect_operations_json, [])} == {
        "effect_magic_attack_down_layered", "effect_speed_down_layered",
    }

    with session_factory() as db:
        effects = ["effect_magic_attack_down_layered", "effect_speed_down_layered"]
        case = _old_multihit(skill.skill_id, skill.skill_name, "status", effects)
        battle, service = _setup(db, case)
        _cast(service, battle, case, hit_count=3)
        assert _active(db) == [(key, "enemy", 6, None) for key in effects]


@pytest.mark.parametrize("skill_id,name,category,effect_id,layers", [
    ("rocom_skill_32cd578268", "易燃物质", "magic", "effect_burn", 2),
    ("rocom_skill_7758d694bf", "连续毒针", "physical", "effect_poison", 1),
])
@pytest.mark.parametrize("mode", ["whole", "blocked", "missed", "interrupted", "overload"])
def test_multihit_damage_waits_for_completion(
    session_factory, monkeypatch, skill_id, name, category, effect_id, layers, mode,
):
    with session_factory() as db:
        case = _old_multihit(skill_id, name, category, [effect_id])
        _setup(db, case)
        if mode == "overload":
            monkeypatch.setattr("app.services.battle_service.return_bonuses", lambda *a, **kw: {
                "self": {"elf_id": "elf_self", "next_use_count": 1},
            })
        if mode in {"whole", "overload"}:
            result = _damage(db, case, hit_count=3)
            hits = 6 if mode == "overload" else 3
        else:
            fields = dict(attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
                          defender_elf_id="elf_enemy", skill_confirmed=True, skill_id=skill_id,
                          damage_display_type="combo_repeated_damage", per_hit_damage_value=0,
                          hit_count=2, hit_result="missed" if mode == "missed" else "blocked",
                          sync_observation=False)
            damage = DamageEventService(db)
            first = damage.create_damage_event("review", DamageEventCreate(hit_index=1, **fields))
            assert not _active(db)
            result = damage.create_damage_event("review", DamageEventCreate(
                hit_index=2, action_event_id=first.battle_event.event_id,
                skill_completion="interrupted" if mode == "interrupted" else "completed", **fields,
            ))
            hits = 0 if mode == "interrupted" else 2
        expected = [(effect_id, "enemy", layers * hits, None)] if hits else []
        assert _active(db) == expected
        EventReplayService(db).replay_from_event("review", result.battle_event.event_id)
        assert _active(db) == expected


@pytest.mark.parametrize("name,element,manual,expected", [
    ("易燃物质", "火", None, 0), ("连续毒针", "毒", None, 0),
    ("连续毒针", "毒", False, 2), ("连续毒针", "水", True, 0),
])
def test_multihit_immunity(session_factory, name, element, manual, expected):
    with session_factory() as db:
        burn = name == "易燃物质"
        skill_id = "rocom_skill_32cd578268" if burn else "rocom_skill_7758d694bf"
        effect = "effect_burn" if burn else "effect_poison"
        case = _old_multihit(skill_id, name, "magic" if burn else "physical", [effect])
        _setup(db, case)
        db.get(ElfDefinition, "elf_enemy").element_types_json = dumps_json(["normal", element])
        db.commit()
        result = _damage(db, case, target_poison_immunity=manual)
        assert _active(db) == ([(effect, "enemy", expected, None)] if expected else [])
        if not expected:
            data = loads_json(result.battle_event.payload_json, {})
            assert data["effect_operation_results"][0]["reason"] == "属性免疫"


def _verify_followup(db, event):
    from app.services.rule_execution_service import RuleExecutionService

    report = RuleExecutionService(db).preview_saved_skill_event(
        event, groups(settings.battle_rule_groups)[event.skill_id][1],
    )
    assert report.status == "verified", report


@pytest.mark.parametrize("name,bonus", [("见招拆招", 55), ("气势一击", 180)])
@pytest.mark.parametrize("prior", ["self", "teammate", "interrupted", "void"])
def test_followup_previous_action_is_personal_and_frozen(session_factory, name, bonus, prior):
    with session_factory() as db:
        case = _case(name)
        if name == "气势一击":
            case["legacy_damage_rule_json"] = dumps_json(dict(dynamic_power_rules=[
                dict(condition="previous_turn_response_success", power_add=180),
            ]))
        battle, service = _setup(db, case)
        previous = db.get(SkillDefinition, "skill_attack")
        previous.skill_category = "status"
        row = _cast(service, battle, {"candidate": {"id": previous.skill_id}},
                    completion="interrupted" if prior == "interrupted" else "completed")
        if prior == "teammate":
            row.actor_elf_id = "elf_teammate"
        if prior == "void":
            service.void_event("review", row.event_id, BattleEventVoidInput())
        previous.skill_category = "physical"
        db.commit()
        service.end_turn("review", EndTurnInput())
        expected = bonus if prior == "self" else 0
        preview = _preview(service, case)["damage_preview"]["current_target"]
        assert int(preview["damage_layers"]["power"]["flat"]) == expected
        event = _cast(service, battle, case, response=False)
        _verify_followup(db, event)
        damage = _damage(db, case, action_event_id=event.event_id)
        context = loads_json(damage.damage_event.formula_context_json, {})
        assert int(context["flat_power_bonus"]) == expected
        assert "dynamic_power_rules" not in context["rule_resolution_details"]


@pytest.mark.parametrize("defending", [True, False])
def test_followup_response_belongs_to_defender(session_factory, defending):
    with session_factory() as db:
        case = _case("气势一击")
        battle, service = _setup(db, case)
        actor, target = ("enemy", "self") if defending else ("self", "enemy")
        db.add(BattleEvent(
            event_id="test_previous_response_event", battle_id=battle.battle_id,
            turn_number=1, event_type="damage", actor_side=actor,
            actor_elf_id=f"elf_{actor}", target_side=target, target_elf_id=f"elf_{target}",
            skill_confirmed=True, payload_json=dumps_json({
                "defense_skill_id": "defense", "response_attack_success": True,
            }),
        ))
        battle.turn_number = 2
        db.commit()
        preview = _preview(service, case)["damage_preview"]["current_target"]
        assert int(preview["damage_layers"]["power"]["flat"]) == (180 if defending else 0)


def test_followup_missing_cost_unknown(session_factory):
    from app.services.live_rule_service import followup_facts, followup_preview

    with session_factory() as db:
        case = _case("触底强击")
        _setup(db, case)
        item = groups(settings.battle_rule_groups)[case["candidate"]["id"]]
        facts = followup_facts(db, "review", 2, "self", "elf_self", item[2], 4, None, 1)
        step, = followup_preview(item, "review", "self", "elf_self", facts)
        assert step["current_attack"] is None and step["unknown"]


@pytest.mark.parametrize("indexed", [True, False])
def test_followup_overload_per_use(session_factory, monkeypatch, indexed):
    with session_factory() as db:
        case = _case("触底强击")
        battle, service = _setup(db, case)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        from app.schemas.event import ResourceChangeEventCreate
        from app.services.resource_event_service import ResourceEventService

        ResourceEventService(db).create_resource_change_event(
            "review", ResourceChangeEventCreate(
                target_side="self", target_elf_id="elf_self", resource_type="energy",
                change_type="manual_set", value=8,
            ),
        )
        monkeypatch.setattr("app.services.battle_service.return_bonuses", lambda *a, **kw: {
            "self": {"elf_id": "elf_self", "next_use_count": 1},
        })
        preview = _preview(service, case)["damage_preview"]["current_target"]
        uses = preview["damage_by_use"]
        assert [int(u["layers"]["power"]["effective"]) for u in uses] == [95, 215]
        assert preview["effective_total_damage"] == sum(u["damage"] for u in uses)
        event = _cast(service, battle, case, response=False)
        _verify_followup(db, event)
        assert actor.energy == 0
        link = dict(action_event_id=event.event_id)
        if not indexed:
            damage = _damage(db, case, **link)
            data = loads_json(damage.battle_event.payload_json, {})
            assert data["estimate_skipped_reason"] == "followup_condition_unknown"
            assert not data["sync_observation"]
            with pytest.raises(ValueError, match="整招"):
                _damage(db, case, skill_use_index=1, **link)
            return
        for index, flat in [(1, 0), (2, 120)]:
            damage = _damage(db, case, skill_use_index=index, **link)
            context = loads_json(damage.damage_event.formula_context_json, {})
            assert int(context["flat_power_bonus"]) == flat
            assert context["rule_resolution_details"]["skill_use_index"] == index
            assert actor.energy == 0
        with pytest.raises(ValueError, match="已记录"):
            _damage(db, case, skill_use_index=2, **link)
        with pytest.raises(ValueError, match="使用次数"):
            _damage(db, case, skill_use_index=3, **link)
        service.void_event("review", event.event_id, BattleEventVoidInput())
        assert db.get(BattleEvent, damage.battle_event.event_id).is_voided
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert actor.energy == 8



@pytest.mark.parametrize(("name", "energy", "expected"), [
    ("穿膛", 2, "5"),
    ("穿膛", 3, "1"),
])
def test_situation_energy_condition_is_previewed_and_frozen(
    session_factory, name, energy, expected,
):
    with session_factory() as db:
        case = _case(name)
        battle, service = _setup(db, case)
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        target.energy = energy
        db.commit()
        preview = _preview(service, case)["damage_preview"]["current_target"]
        assert preview["status"] == "calculated"
        assert str(preview["damage_layers"]["power"]["skill"]) == expected
        event = _cast(service, battle, case, response=False)
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        assert runtime["live_rule"]["group"] == "situation"
        if energy == 2:
            assert runtime["live_rule"]["modifier"]["mode"] == "current_multiply"
            assert runtime["live_rule"]["modifier"]["value"] == 5
        else:
            assert runtime["live_rule"]["modifier"] is None
        damage = _damage(db, case, action_event_id=event.event_id)
        context = loads_json(damage.damage_event.formula_context_json, {})
        if energy == 2:
            assert (
                context["rule_resolution_details"]["current_attack"]["mode"]
                == "current_multiply"
            )


def test_situation_fixed_cost_overrides_runtime_slot_cost(session_factory):
    with session_factory() as db:
        case = _case("岩脉崩毁")
        battle, service = _setup(db, case)
        skill = db.get(SkillDefinition, case["candidate"]["id"])
        skill.base_energy_cost = 9
        db.commit()
        preview = _preview(service, case)
        assert preview["effective_energy_cost"] == 4
        event = _cast(service, battle, case, response=False)
        runtime = loads_json(event.payload_json, {})["skill_runtime"]
        assert runtime["unit_energy_cost"] == 4
        assert runtime["live_rule"]["fixed_cost"] == 4


@pytest.mark.parametrize(
    ("name", "effect_id", "layers", "expected_mode", "expected_value"),
    [
        ("极寒领域", "effect_freeze", 1, "current_add", 60),
        ("鸩毒", "effect_poison", 3, "current_add", 30),
    ],
)
def test_simple_situation_power_rules_use_action_snapshot(
    name, effect_id, layers, expected_mode, expected_value,
):
    """简单状态条件只读取出招前快照，缺少状态时不会猜测加成。"""
    from app.battle_engine.planner import plan
    from app.battle_engine.schema import ActionFacts, ActiveEffect, Slot, Use

    item = next(value for value in groups(settings.battle_rule_groups).values()
                if value[2].name == name)
    definition = item[2]
    slot = Slot(
        slot_id="slot",
        skill_id=definition.id,
        power=definition.provenance.basis.power,
        energy=definition.provenance.basis.energy,
        confirmed=True,
    )
    with_effect = Use(
        battle_id="simple-situation",
        action_id="use-with-effect",
        actor_id="elf_self",
        side="self",
        form_id="elf_self",
        opponent_id="elf_enemy",
        used_slot="slot",
        confirmed=True,
        trigger="skill",
        skill_completion="completed",
        slots=(slot,),
        opponent_effects=(ActiveEffect(effect_id=effect_id, layers=layers),),
        conditions=ActionFacts(order="first"),
    )
    decision, = plan(item[1], with_effect).decisions
    assert decision.status == "proposed"
    assert decision.change and decision.change.unit == expected_mode
    assert decision.change.value == expected_value

    without_effect = with_effect.model_copy(update={
        "action_id": "use-without-effect", "opponent_effects": (),
    })
    decision, = plan(item[1], without_effect).decisions
    assert decision.status == "skipped"


def test_simple_situation_percent_power_rule_preserves_first_action_semantics():
    """扇风使用当前行动顺序，百分比威力修正不混成固定威力。"""
    from app.battle_engine.planner import plan
    from app.battle_engine.schema import ActionFacts, Slot, Use

    item = next(value for value in groups(settings.battle_rule_groups).values()
                if value[2].name == "扇风")
    definition = item[2]
    slot = Slot(slot_id="slot", skill_id=definition.id, power=75, energy=3, confirmed=True)
    use = Use(
        battle_id="simple-situation",
        action_id="first",
        actor_id="elf_self",
        side="self",
        form_id="elf_self",
        opponent_id="elf_enemy",
        used_slot="slot",
        confirmed=True,
        trigger="skill",
        skill_completion="completed",
        slots=(slot,),
        conditions=ActionFacts(order="first"),
    )
    decision, = plan(item[1], use).decisions
    assert decision.status == "proposed"
    assert decision.change and decision.change.unit == "current_percent_add"
    assert decision.change.value == 50


@pytest.mark.parametrize(
    ("name", "position", "expected_status", "expected_value"),
    [("械斗", 1, "proposed", 60), ("械斗", 2, "skipped", None),
     ("磁暴", 3, "proposed", 30), ("齿轮切开", 2, "skipped", None)],
)
def test_simple_slot_position_rules_do_not_guess_transmission(
    name, position, expected_status, expected_value,
):
    """槽位本次修正可以先接入，传动仍不会因同一规则自动推断。"""
    from app.battle_engine.planner import plan
    from app.battle_engine.schema import Slot, Use

    item = next(value for value in groups(settings.battle_rule_groups).values()
                if value[2].name == name)
    definition = item[2]
    slot = Slot(slot_id="slot", skill_id=definition.id,
                power=definition.provenance.basis.power,
                energy=definition.provenance.basis.energy, confirmed=True)
    use = Use(
        battle_id="slot-situation", action_id=f"{name}-{position}", actor_id="elf_self",
        side="self", form_id="elf_self", opponent_id="elf_enemy", used_slot="slot",
        used_slot_position=position, confirmed=True, trigger="skill", skill_completion="completed",
        slots=(slot,),
    )
    decision, = plan(item[1], use).decisions
    assert decision.status == expected_status
    if expected_value is not None:
        assert decision.change and decision.change.value == expected_value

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


def test_delayed_stun_starts_next_turn_and_expires_after_that_turn(session_factory):
    """焚身的下回合眩晕由统一时限状态承载，避免当前招和下回合都错位。"""
    with session_factory() as db:
        case = _case("焚身")
        battle, service = _setup(db, case)
        _cast(service, battle, case)
        assert not _active(db)
        service.end_turn(battle.battle_id, EndTurnInput())
        assert _active(db) == [("effect_stun", "self", 1, 1)]
        service.end_turn(battle.battle_id, EndTurnInput())
        assert _active(db) == []


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("name,choice,success,flat,factor", [
    ("友谊满溢", 1, True, 0, 1), ("友谊满溢", 2, True, 0, 2),
    ("友谊满溢", 2, False, 0, 1), ("驱赶", 1, True, 20, 1),
    ("驱赶", 2, False, 0, 1), ("驱赶", 2, True, 140, 1),
])
def test_attack_choices(session_factory, monkeypatch, linked, name, choice, success, flat, factor):
    with session_factory() as db:
        case = _case(name)
        battle, service = _setup(db, case)
        facts = dict(choices=[dict(choice_id="choice_1", option_id=f"option_{choice}")])
        if linked:
            origin = _cast(service, battle, case, response=success, **facts)
            monkeypatch.setattr(settings, "battle_rule_groups", ())
            facts = dict(action_event_id=origin.event_id)
        else:
            facts.update(skill_completion="completed", response_status_success=success)
        result = _damage(db, case, **facts)
        context = loads_json(result.damage_event.formula_context_json, {})
        assert context["base_power"] == case["candidate"]["provenance"]["basis"]["power"]
        assert float(context["power_multiplier"]) == factor
        assert float(context["flat_power_bonus"]) == flat
        original = origin if linked else result.battle_event
        slot_id = loads_json(original.payload_json, {})["skill_runtime"]["slot_id"]
        slot = db.get(BattleSkillSlot, slot_id)
        assert slot.current_power == (90 if name == "友谊满溢" and choice == 1 else None)


def test_choice_unknown_does_not_feed_inference(session_factory):
    with session_factory() as db:
        case = _case("友谊满溢")
        battle, service = _setup(db, case)
        row = _cast(service, battle, case, response=None,
                    choices=[dict(choice_id="choice_1", option_id="option_2")])
        result = _damage(db, case, action_event_id=row.event_id)
        data = loads_json(result.battle_event.payload_json, {})
        assert data["estimate_skipped_reason"] == "attack_choice_unknown"
        assert data["sync_observation"] is False


@pytest.mark.parametrize("cancel", ["return", "void", "interrupted", "after"])
def test_delayed_stun_cancel_and_replay(session_factory, monkeypatch, cancel):
    from app.schemas.battle import SwitchElfInput

    with session_factory() as db:
        case = _case("焚身")
        battle, service = _setup(db, case)
        row = _cast(service, battle, case,
                    completion="interrupted" if cancel == "interrupted" else "completed")
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        if cancel == "return":
            service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
        if cancel == "void":
            service.void_event("review", row.event_id, BattleEventVoidInput())
        service.end_turn("review", EndTurnInput())
        if cancel == "after":
            assert _active(db) == [("effect_stun", "self", 1, 1)]
            service.void_event("review", row.event_id, BattleEventVoidInput())
            EventReplayService(db).replay_from_event("review", row.event_id)
        assert not _active(db)


@pytest.mark.parametrize("name,factor,effect,layers", [
    ("突袭", 3, None, 0), ("无影脚", 2, None, 0),
    ("炙热波动", 2, "effect_burn", 8), ("滚雪球", 2, "effect_freeze", 4),
    ("地陷", 2, "effect_physical_defense_up_layered", 14),
])
def test_response_power_once(session_factory, monkeypatch, name, factor, effect, layers):
    with session_factory() as db:
        case = _case(name)
        case["legacy_damage_rule_json"] = dumps_json(dict(response_rule=dict(
            target="status", modifier="power_multiplier", success_multiplier=factor,
        )))
        battle, service = _setup(db, case)
        target = _preview(service, case)["damage_preview"]["current_target"]
        assert float(target["damage_layers"]["power"]["skill"]) == 1
        option, = target["attack_options"]
        assert float(option["layers"]["power"]["skill"]) == factor
        row = _cast(service, battle, case, response=True)
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        result = _damage(db, case, action_event_id=row.event_id, response_status_success=False)
        context = loads_json(result.damage_event.formula_context_json, {})
        assert float(context["power_multiplier"]) == factor
        if effect:
            assert [r[2] for r in _active(db) if r[0] == effect] == [layers]


@pytest.mark.parametrize("enabled,discount", [(True, 2), (False, 1)])
def test_s5_burst_preview_and_inheritance(session_factory, monkeypatch, enabled, discount):
    monkeypatch.setattr(settings, "s5_burst_compat", enabled)
    key = "rocom_skill_a76fbe4eb9"
    old = "造成魔伤，迸发：本技能能耗-1。"
    case = dict(candidate=dict(id=key, name="超导", branches=[], provenance=dict(
        basis=dict(category="magic", element="electric", energy=3, power=90),
    )), legacy_description=old, legacy_operations=[])
    with session_factory() as db:
        battle, service = _setup(db, case)
        assert get_skill(key, db).raw_description == old.replace("-1", f"-{discount}")
        assert _preview(service, case)["effective_energy_cost"] == 3 - discount
        event = _cast(service, battle, case)
        payload = loads_json(event.payload_json, {})
        assert payload["skill_runtime"]["unit_energy_cost"] == 3 - discount
        effect, = payload["burst_effects"]
        assert effect["field"] == "energy" and effect["value"] == -discount
        assert db.get(SkillDefinition, key).raw_description == old


def test_choice_preview_after_permanent_growth(session_factory):
    with session_factory() as db:
        case = _case("友谊满溢")
        battle, service = _setup(db, case)
        _cast(service, battle, case, choices=[dict(choice_id="choice_1", option_id="option_1")])
        for _ in range(2):
            target = _preview(service, case)["damage_preview"]["current_target"]
            normal, boosted = target["attack_options"]
            assert normal["damage"] == target["damage_value"]
            assert float(normal["layers"]["power"]["base"]) == 90
            assert float(boosted["layers"]["power"]["effective"]) == 180


@pytest.mark.parametrize("name,expected", [("火焰护盾", 6), ("外附传播", 2), ("冰墙", 2)])
def test_guard_late_response_once(session_factory, name, expected):
    with session_factory() as db:
        case = _case(name)
        battle, service = _setup(db, case)
        row = _cast(service, battle, case, response=None)
        assert not _active(db)
        for _ in range(2):
            DamageEventService(db).create_damage_event("review", DamageEventCreate(
                attacker_side="enemy", attacker_elf_id="elf_enemy", defender_side="self",
                defender_elf_id="elf_self", skill_id="skill_attack", skill_confirmed=True,
                damage_display_type="single_damage", damage_value=10, sync_observation=False,
            ))
            assert [r[2] for r in _active(db) if r[1] == "enemy"] == [expected], row.payload_json


@pytest.mark.parametrize("name", ["高温回火", "闪光弹", "闪击折返", "遁地", "移花接木"])
def test_retreat_protection(session_factory, name):
    with session_factory() as db:
        case = _case(name)
        battle, service = _setup(db, case)
        for turn in (1, 2):
            row = _cast(service, battle, case)
            data = loads_json(row.payload_json, {})
            assert bool(data.get("self_leave_battlefield")) == (turn == 2)
            assert battle.self_active_elf_id == "elf_self"
            if turn == 1:
                service.end_turn("review", EndTurnInput())


@pytest.mark.parametrize("element,expected", [("light", 20), ("water", 8)])
def test_previous_element_uses_one_writer(session_factory, element, expected):
    with session_factory() as db:
        case = _case("星火")
        battle, service = _setup(db, case)
        db.get(SkillDefinition, "skill_attack").element_type = element
        db.commit()
        _cast(service, battle, dict(candidate=dict(id="skill_attack")))
        service.end_turn("review", EndTurnInput())
        row = _cast(service, battle, case)
        data = loads_json(row.payload_json, {})
        assert bool(data["previous_element_check"].get("previous_use_event_id")) == (expected == 20)
        assert _active(db) == [("effect_burn", "enemy", expected, None)]


def test_legacy_after_damage_does_not_repeat_live_effect(session_factory, monkeypatch):
    with session_factory() as db:
        case = _case("网缚")
        key = "effect_physical_defense_down_layered"
        case["legacy_operations"] = [dict(
            timing="after_damage", op_type="apply_effect", effect_id=key,
            target="opponent", layers=3,
        )]
        battle, service = _setup(db, case)
        row = _cast(service, battle, case)
        monkeypatch.setattr(settings, "battle_rule_groups", ())
        _damage(db, case, action_event_id=row.event_id)
        assert _active(db) == [(key, "enemy", 3, None)]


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
