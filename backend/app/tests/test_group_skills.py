"""整招组操作的旧规则接管、实际驱散奖励与历史重放。"""

import pytest
from sqlalchemy import select

from app.battle_engine.compiler import compile_rules
from app.battle_engine.mark_rules import (
    BLOOD,
    BURN_MARKS,
    COMBUSTION,
    DOUBLE_NEGATIVE,
    DUALITY,
    POISON_BUFFS,
    WISH,
)
from app.battle_engine.planner import plan
from app.data_pipeline.rocom.season_rules import infer
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.schemas.event import BattleEventVoidInput, DamageEventCreate
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.tests import test_core_default_skill as core
from app.tests.test_season_rules import _attack, _use
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory


@pytest.mark.parametrize("trait,burn,poison", [("", 5, 0), ("coal", 15, 0), ("flame", 5, 5)])
def test_combustion_full_settlement_and_cascade(session_factory, trait, burn, poison):
    from app.battle_engine import tactical
    from app.models.battle import BattleElfState

    with session_factory() as db:
        _, service, cast = _setup(db, COMBUSTION)
        if trait:
            db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
                "ability": {"description": tactical.COAL if trait == "coal" else tactical.FLAME},
            })
        definition = db.get(EffectDefinition, "effect_burn")
        rule = loads_json(definition.resource_modifier_json, {})
        rule["after_settlement"] = {"layer_change": "halve_floor"}
        definition.resource_modifier_json = dumps_json(rule)
        db.commit()
        _apply(db, service, "enemy", "effect_burn", 5)
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        before = target.current_hp_value
        result = cast()
        assert _layers(db, "enemy", "effect_burn") == burn
        assert _layers(db, "enemy", "effect_poison") == poison
        assert target.current_hp_value == before - 50
        summary = result["effect_operation_results"][-1]
        assert summary["status"] == "settled"
        assert "observation_result" not in summary
        child = db.get(BattleEvent, summary["battle_event_id"])
        parent = loads_json(child.payload_json, {})["trigger_battle_event_id"]
        assert loads_json(child.payload_json, {})["effect_layers"] == 10
        service.void_event("review", parent, BattleEventVoidInput(reason="撤销即时灼烧"))
        assert child.is_voided
        EventReplayService(db).replay_from_event("review", parent)
        assert _layers(db, "enemy", "effect_burn") == 5
        assert _layers(db, "enemy", "effect_poison") == 0


def test_combustion_without_burn_does_not_invent_damage(session_factory):
    with session_factory() as db:
        _, _, cast = _setup(db, COMBUSTION)
        cast()
        assert not list(db.scalars(select(BattleEvent).where(BattleEvent.event_type == "damage")))


@pytest.mark.parametrize("flag,protected", [(True, True), (False, False), (None, False)])
def test_blood_protects_every_lethal_hit_and_expires(session_factory, flag, protected):
    from app.models.battle import BattleElfState
    from app.models.event import ResourceChangeEvent
    from app.schemas.battle import EndTurnInput
    from app.services.survival_service import SURVIVAL

    with session_factory() as db:
        battle, service, cast = _setup(db, BLOOD)
        skill = db.get(SkillDefinition, "skill_attack")
        skill.skill_category = "defense"
        db.commit()
        cast(**({"condition_flags": {"response_attack_success": flag}} if flag is not None else {}))
        assert bool(_layers(db, "self", SURVIVAL)) == protected
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value, actor.current_hp_percent = 10, 2
        db.commit()
        for _ in range(2):
            result = DamageEventService(db).create_damage_event("review", DamageEventCreate(
                attacker_side="enemy", attacker_elf_id="elf_enemy",
                defender_side="self", defender_elf_id="elf_self", damage_value=20,
                damage_display_type="single_damage", sync_observation=False,
            ))
            assert actor.current_hp_value == (1 if protected else 0)
            assert actor.is_defeated is not protected
            if protected:
                data = loads_json(result.battle_event.payload_json, {})
                assert data["lethal_survival"]["hp_after"] == 1
                resource = db.scalar(select(ResourceChangeEvent).where(
                    ResourceChangeEvent.battle_event_id == result.battle_event.event_id,
                    ResourceChangeEvent.resource_type == "hp",
                ))
                assert resource.after_value == 1
        if protected:
            EventReplayService(db).replay_from_event("review", result.battle_event.event_id)
            assert actor.current_hp_value == 1
            service.end_turn("review", EndTurnInput())
            assert not _layers(db, "self", SURVIVAL)
            assert battle.turn_number == 2


def test_blood_keeps_manual_hp_and_switch_clears_protection(session_factory):
    from app.models.battle import BattleElfState
    from app.schemas.battle import SwitchElfInput
    from app.services.survival_service import SURVIVAL, active

    with session_factory() as db:
        battle, service, cast = _setup(db, BLOOD)
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        db.commit()
        cast(condition_flags={"response_attack_success": True})
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        assert active(db, actor, 1)
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
        assert not _layers(db, "self", SURVIVAL)
        cast(condition_flags={"response_attack_success": True})
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="enemy", attacker_elf_id="elf_enemy",
            defender_side="self", defender_elf_id="elf_self", damage_value=999,
            hp_value_after=0, damage_display_type="single_damage", sync_observation=False,
        ))
        assert actor.current_hp_value == 0 and actor.is_defeated


def test_blood_survives_immediate_status_and_then_end_turn_burn(session_factory):
    from app.models.battle import BattleElfState
    from app.schemas.battle import EndTurnInput
    from app.services.turn_settlement_service import TurnSettlementService

    with session_factory() as db:
        battle, service, cast = _setup(db, BLOOD)
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        rule = loads_json(db.get(EffectDefinition, "effect_burn").resource_modifier_json, {})
        rule["after_settlement"] = {"layer_change": "halve_floor"}
        db.get(EffectDefinition, "effect_burn").resource_modifier_json = dumps_json(rule)
        db.commit()
        cast(condition_flags={"response_attack_success": True})
        _apply(db, service, "self", "effect_burn", 4)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value, actor.current_hp_percent = 1, 0.2
        db.commit()
        source = db.scalars(select(BattleEvent).where(BattleEvent.event_type == "skill_use")).one()
        TurnSettlementService(db).settle_immediate_status(battle, source, actor, "effect_burn")
        assert actor.current_hp_value == 1 and not actor.is_defeated
        service.end_turn("review", EndTurnInput())
        assert actor.current_hp_value == 1 and not actor.is_defeated
        service.end_turn("review", EndTurnInput())
        assert actor.current_hp_value == 0 and actor.is_defeated


def test_blood_voided_source_and_other_turn_cannot_protect(session_factory):
    from app.models.battle import BattleElfState
    from app.services.survival_service import active

    with session_factory() as db:
        battle, service, cast = _setup(db, BLOOD)
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        db.commit()
        cast(condition_flags={"response_attack_success": True})
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        assert active(db, actor, 1)
        assert not active(db, actor, 2)
        source = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "skill_use"))
        service.void_event("review", source.event_id, BattleEventVoidInput(reason="撤销血气"))
        assert not active(db, actor, battle.turn_number)
        actor.current_hp_value, actor.current_hp_percent = 1, 0.2
        db.commit()
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="enemy", attacker_elf_id="elf_enemy",
            defender_side="self", defender_elf_id="elf_self", damage_value=20,
            damage_display_type="single_damage", sync_observation=False,
        ))
        assert actor.current_hp_value == 0 and actor.is_defeated


@pytest.mark.parametrize("value_type,value", [("value", 600), ("percent", 120)])
def test_blood_resource_damage_protection_and_manual_override(session_factory, value_type, value):
    from app.models.battle import BattleElfState
    from app.schemas.event import ResourceChangeEventCreate
    from app.services.resource_event_service import ResourceEventService

    with session_factory() as db:
        _, _, cast = _setup(db, BLOOD)
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        db.commit()
        cast(condition_flags={"response_attack_success": True})
        service = ResourceEventService(db)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        request = ResourceChangeEventCreate(
            resource_type="hp", change_type="damage", value_type=value_type, value=value,
            target_side="self", target_elf_id="elf_self",
        )
        result = service.create_resource_change_event("review", request)
        assert result.resource_change_event.after_value == 1
        assert actor.current_hp_value == 1 and actor.current_hp_percent == 0.2
        assert not actor.is_defeated
        EventReplayService(db).replay_from_event("review", result.battle_event.event_id)
        assert not actor.is_defeated
        assert actor.current_hp_value == 1
        service.create_resource_change_event(
            "review", request.model_copy(update={"after_value": 0}),
        )
        assert actor.is_defeated


def test_blood_resource_hp_consumption_remains_unprotected(session_factory):
    from app.models.battle import BattleElfState
    from app.schemas.event import ResourceChangeEventCreate
    from app.services.resource_event_service import ResourceEventService

    with session_factory() as db:
        _, _, cast = _setup(db, BLOOD)
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        db.commit()
        cast(condition_flags={"response_attack_success": True})
        ResourceEventService(db).create_resource_change_event("review", ResourceChangeEventCreate(
            resource_type="hp", change_type="consume", value=600,
            target_side="self", target_elf_id="elf_self",
        ))
        assert db.get(BattleElfState, "state_review_self_elf_self").is_defeated


def test_blood_unknown_max_hp_needs_explicit_remaining_hp(session_factory):
    from app.models.battle import BattleElfState
    from app.schemas.event import ResourceChangeEventCreate
    from app.services.resource_event_service import ResourceEventService

    with session_factory() as db:
        _, _, cast = _setup(db, BLOOD)
        db.get(SkillDefinition, "skill_attack").skill_category = "defense"
        db.commit()
        cast(condition_flags={"response_attack_success": True})
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.panel_stats_json = "{}"
        db.commit()
        with pytest.raises(ValueError, match="最大生命"):
            ResourceEventService(db).create_resource_change_event(
                "review", ResourceChangeEventCreate(
                    resource_type="hp", change_type="damage", value_type="percent", value=120,
                    target_side="self", target_elf_id="elf_self",
                ),
            )
        assert not actor.is_defeated and actor.current_hp_percent == 100


def _setup(db, text):
    battle, service, cast, _ = core._review_battle(db, "")
    for key in ("effect_starfall_mark", "other_mark"):
        core._review_status(db, key, True)
    for key in ("effect_burn", "effect_poison"):
        core._review_status(db, key)
    skill = db.get(SkillDefinition, "skill_attack")
    skill.raw_description = text
    if text != WISH:
        skill.skill_category = "status"
    # 新入口必须整条接管两个旧时点，不能把旧操作再发一遍。
    skill.effect_operations_json = dumps_json([
        dict(op_type="apply_effect", target="enemy", effect_id="effect_burn",
             layers=99, timing=timing)
        for timing in ("on_skill_use", "after_damage")
    ])
    db.commit()
    return battle, service, cast


def _apply(db, service, side, key, layers):
    from app.schemas.event import BattleEventCreate

    service.create_event("review", BattleEventCreate(
        event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
        target_side=side, target_elf_id="elf_" + side,
        payload_json=dumps_json(dict(manual_effect_operations=[dict(
            op_type="apply_effect", target=side, effect_id=key, layers=layers,
        )])),
    ))


def _layers(db, side, key):
    return sum(db.scalars(select(BattleEffectInstance.layers).where(
        BattleEffectInstance.battle_id == "review", BattleEffectInstance.owner_side == side,
        BattleEffectInstance.effect_id == key, BattleEffectInstance.is_active.is_(True),
        BattleEffectInstance.deleted_at.is_(None),
    )))


@pytest.mark.parametrize("flag,expected", [(True, 10), (False, 5), (None, 5)])
def test_duality_adds_before_doubling_and_unknown_does_not_guess(session_factory, flag, expected):
    with session_factory() as db:
        _, service, cast = _setup(db, DUALITY)
        _apply(db, service, "enemy", "effect_starfall_mark", 2)
        facts = {} if flag is None else dict(condition_flags={"response_defense_success": flag})
        result = cast(**facts)
        assert _layers(db, "enemy", "effect_starfall_mark") == expected
        assert _layers(db, "enemy", "effect_burn") == 0
        if flag is None:
            assert any(r.get("reason") == "confirm_defense_response"
                       for r in result["effect_operation_results"])


def test_wish_only_adds_to_preexisting_mark_kinds_on_both_sides(session_factory):
    with session_factory() as db:
        _, service, cast = _setup(db, WISH)
        _apply(db, service, "self", "other_mark", 2)
        _apply(db, service, "enemy", "effect_starfall_mark", 3)
        cast()
        assert _layers(db, "self", "other_mark") == 3
        assert _layers(db, "enemy", "effect_starfall_mark") == 4
        assert _layers(db, "self", "effect_starfall_mark") == 0
        assert _layers(db, "enemy", "effect_burn") == 0


def test_burn_marks_counts_both_sides_and_replay_void(session_factory):
    with session_factory() as db:
        _, service, cast = _setup(db, BURN_MARKS)
        _apply(db, service, "self", "other_mark", 2)
        _apply(db, service, "enemy", "effect_starfall_mark", 3)
        result = cast()
        assert _layers(db, "self", "other_mark") == 0
        assert _layers(db, "enemy", "effect_starfall_mark") == 0
        assert _layers(db, "enemy", "effect_burn") == 25
        assert result["effect_operation_results"][-1]["removed_layers"] == 5
        event = db.scalars(select(BattleEvent).where(BattleEvent.event_type == "skill_use")).one()
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert _layers(db, "enemy", "effect_burn") == 25
        service.void_event("review", event.event_id, BattleEventVoidInput(reason="测试撤销"))
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert _layers(db, "self", "other_mark") == 2
        assert _layers(db, "enemy", "effect_starfall_mark") == 3
        assert _layers(db, "enemy", "effect_burn") == 0


def test_missing_reward_definition_preserves_marks(session_factory):
    from app.models.static import EffectDefinition

    with session_factory() as db:
        _, service, cast = _setup(db, BURN_MARKS)
        _apply(db, service, "self", "other_mark", 2)
        db.delete(db.get(EffectDefinition, "effect_burn"))
        db.commit()
        result = cast()
        assert _layers(db, "self", "other_mark") == 2
        assert result["effect_operation_results"][-1]["status"] == "unknown"


@pytest.mark.parametrize("text", [WISH, DUALITY, BURN_MARKS, DOUBLE_NEGATIVE, POISON_BUFFS])
@pytest.mark.parametrize("facts", [
    dict(skill_completion="interrupted"), dict(hit_result="missed"),
])
def test_failed_group_action_does_not_mutate_effects(session_factory, text, facts):
    with session_factory() as db:
        _, service, cast = _setup(db, text)
        _apply(db, service, "enemy", "effect_starfall_mark", 3)
        _apply(db, service, "self", "other_mark", 2)
        cast(**facts)
        assert _layers(db, "enemy", "effect_starfall_mark") == 3
        assert _layers(db, "self", "other_mark") == 2
        assert _layers(db, "enemy", "effect_burn") == 0


def test_linked_damage_cannot_repeat_wish_effect(session_factory):
    with session_factory() as db:
        _, service, cast = _setup(db, WISH)
        _apply(db, service, "enemy", "effect_starfall_mark", 3)
        cast()
        action = db.scalars(select(BattleEvent).where(BattleEvent.event_type == "skill_use")).one()
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self",
            defender_side="enemy", defender_elf_id="elf_enemy", skill_id="skill_attack",
            skill_confirmed=True, action_event_id=action.event_id, damage_value=20,
            damage_display_type="single_damage", sync_observation=False,
        ))
        assert _layers(db, "enemy", "effect_starfall_mark") == 4
        assert _layers(db, "enemy", "effect_burn") == 0


def test_independent_combo_wish_adds_marks_only_after_last_hit(session_factory):
    with session_factory() as db:
        _, service, _ = _setup(db, WISH)
        _apply(db, service, "enemy", "effect_starfall_mark", 3)
        damage_service = DamageEventService(db)

        def hit(index, action=None):
            return damage_service.create_damage_event("review", DamageEventCreate(
                attacker_side="self", attacker_elf_id="elf_self",
                defender_side="enemy", defender_elf_id="elf_enemy", skill_id="skill_attack",
                skill_confirmed=True, action_event_id=action, damage_value=20,
                hit_index=index, hit_count=2, new_action=action is None,
                damage_display_type="single_damage", sync_observation=False,
            ))

        first = hit(1)
        assert _layers(db, "enemy", "effect_starfall_mark") == 3
        hit(2, first.battle_event.event_id)
        assert _layers(db, "enemy", "effect_starfall_mark") == 4
        assert _layers(db, "enemy", "effect_burn") == 0


def test_duality_candidate_response_is_enemy_defense_not_own_skill_category():
    p = _program(DUALITY)
    assert not p.rules.definitions[0].pending
    use = _use().model_copy(update={"response": "defense"})
    result = plan(p, use)
    assert any(d.change.unit == "requested_layer_multiplier" for d in result.proposed)
    failed = plan(p, use.model_copy(update={"response": "failed"}))
    assert not any(d.change.unit == "requested_layer_multiplier" for d in failed.proposed)


@pytest.mark.parametrize("own,enemy,expected", [(2, 3, 25), (0, 3, 15), (0, 0, 0)])
def test_burn_marks_candidate_requires_both_actual_removed_counts(own, enemy, expected):
    p = _program(BURN_MARKS)
    assert not p.rules.definitions[0].pending
    use = _use().model_copy(update={
        "opponent_id": "enemy", "dispelled_actor_marks": own, "dispelled_opponent_marks": enemy,
    })
    reward = next(d for d in plan(p, use).decisions if d.phase == "after_dispel")
    assert reward.status == ("proposed" if expected else "skipped")
    if expected:
        assert reward.change.value == expected
    unknown = plan(p, use.model_copy(update={"dispelled_actor_marks": None}))
    assert any(d.phase == "after_dispel" and d.status == "unknown" for d in unknown.decisions)


def _program(text, *, kind="skill"):
    raw = _attack("造成物伤。").rules.model_dump(mode="json")
    branches, pending, _ = infer(text, kind, {
        "星陨印记": ("effect_starfall_mark", "side"),
        "灼烧": ("effect_burn", "elf"),
    }, "status" if kind == "skill" else None)
    raw["definitions"][0].update(
        kind=kind, branches=branches, pending=pending,
        elf_ids=["form"] if kind == "trait" else [],
    )
    if kind == "trait":
        raw["definitions"][0]["provenance"]["basis"] = None
    return compile_rules(dumps_json(raw).encode())


@pytest.mark.parametrize("percent", [50, 75])
def test_early_attack_traits_require_actual_order(percent):
    from app.battle_engine.schema import ActionFacts

    text = f"若先于敌方攻击，本次技能威力+{percent}%。"
    p = _program(text, kind="trait")
    assert not p.rules.definitions[0].pending
    use = _use().model_copy(update={"conditions": ActionFacts(order="first")})
    assert plan(p, use).proposed[0].change.value == percent
    use = use.model_copy(update={"conditions": ActionFacts(order="last")})
    assert not plan(p, use).proposed
    assert plan(p, _use()).decisions[0].status == "unknown"


@pytest.mark.parametrize("text,expected", [(DOUBLE_NEGATIVE, 4), (POISON_BUFFS, 2)])
def test_ordinary_groups_exclude_trait_buffs_and_marks(session_factory, text, expected):
    from app.models.static import EffectDefinition
    with session_factory() as db:
        _, service, cast = _setup(db, text)
        core._review_status(db, "ordinary_negative")
        db.commit()
        _apply(db, service, "enemy", "ordinary_negative", 2)
        _apply(db, service, "enemy", "effect_dual_attack_up_layered", 2)
        _apply(db, service, "enemy", "effect_starfall_mark", 3)
        # 独立特性定义须带保护标志，确保转换不会取走该份增益。
        trait = EffectDefinition(
            effect_id="protected", effect_name="特性增益", category="stat_modifier",
            polarity="positive", owner_scope="elf", target_scope="single_elf",
            attach_target_type="elf", display_group="stat_modifier", stack_rule="add_layers",
            special_rule_id="trait_buff",
        )
        db.add(trait)
        db.commit()
        _apply(db, service, "enemy", "protected", 7)
        cast()
        assert _layers(db, "enemy", "effect_starfall_mark") == 3
        assert _layers(db, "enemy", "protected") == 7
        if text == DOUBLE_NEGATIVE:
            assert _layers(db, "enemy", "ordinary_negative") == expected
            assert _layers(db, "enemy", "effect_dual_attack_up_layered") == 2
        else:
            assert _layers(db, "enemy", "effect_poison") == expected
            assert _layers(db, "enemy", "effect_dual_attack_up_layered") == 0
            assert _layers(db, "enemy", "ordinary_negative") == 2


def test_negative_double_triggers_induction_immediately(session_factory):
    from app.battle_engine.weather_rules import INDUCTION
    from app.models.battle import BattleElfState
    from app.models.static import ElfDefinition
    from app.services.weather_service import ensure_definitions

    with session_factory() as db:
        _, service, cast = _setup(db, DOUBLE_NEGATIVE)
        ensure_definitions(db)
        db.get(ElfDefinition, "elf_enemy").element_types_json = '["normal"]'
        db.commit()
        _apply(db, service, "enemy", INDUCTION, 1)
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        before = enemy.current_hp_value
        result = cast()
        assert _layers(db, "enemy", INDUCTION) == 0
        assert enemy.current_hp_value == before - 125
        assert any(r.get("induction_damage") for r in result["effect_operation_results"])
        assert _layers(db, "enemy", "effect_burn") == 0


def test_removed_mark_reward_requires_all_declared_dispel_sources():
    p = _program(BURN_MARKS).rules.payload()
    p["definitions"][0]["branches"] = [
        row for row in p["definitions"][0]["branches"] if row["target"] != "actor_side"
    ]
    with pytest.raises(ValueError, match="来源"):
        compile_rules(dumps_json(p).encode())


def test_new_layer_multiplier_is_available_for_season_tuning():
    from app.services.rule_tuning_service import _branch_fields

    p = _program(DUALITY)
    scale = next(b for b in p.rules.definitions[0].branches if b.operation == "scale_layers")
    field = _branch_fields(scale, {})[0]
    assert (field.field, field.value, field.minimum) == ("multiplier", 2, 2)
