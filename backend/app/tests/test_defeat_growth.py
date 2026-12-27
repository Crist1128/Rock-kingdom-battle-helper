"""击败后永久成长在出招、后补伤害、分段和历史作废间只发放一次。"""

import pytest
from sqlalchemy import select

from app.battle_engine.completed_skill import SUN_GROWTH
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.schemas.event import BattleEventVoidInput, DamageEventCreate
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.tests import test_core_default_skill as core
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory


def _setup(db):
    battle, service, cast, _ = core._review_battle(db, "")
    skill = db.get(SkillDefinition, "skill_attack")
    skill.raw_description, skill.base_power, skill.skill_category = SUN_GROWTH, 75, "magic"
    # 旧包中的无条件成长必须被整体替代。
    skill.damage_rule_json = dumps_json(dict(manual_review=dict(future_hooks=[dict(
        hook_type="persistent_skill_power_modifier", target="source_skill",
        power_multiplier=9, status="executable",
    )])))
    db.commit()
    return battle, service, cast


def _power(db):
    slot = db.scalar(select(BattleSkillSlot).where(
        BattleSkillSlot.battle_id == "review", BattleSkillSlot.side == "self",
        BattleSkillSlot.skill_id == "skill_attack",
    ))
    return slot.current_power if slot.current_power is not None else 75


def _damage(db, action=None, **kwargs):
    if "post_damage_defeat_condition" in kwargs:
        kwargs["condition_flags"] = {
            "post_damage_defeat_condition": kwargs.pop("post_damage_defeat_condition"),
        }
    return DamageEventService(db).create_damage_event("review", DamageEventCreate(
        attacker_side="self", attacker_elf_id="elf_self",
        defender_side="enemy", defender_elf_id="elf_enemy",
        skill_id="skill_attack", skill_confirmed=True, damage_value=20,
        action_event_id=action, damage_display_type="single_damage",
        sync_observation=False, **kwargs,
    ))


def _action(db):
    return db.scalar(select(BattleEvent).where(BattleEvent.event_type == "skill_use"))


@pytest.mark.parametrize("flag,power", [(True, 150), (False, 75), (None, 75)])
def test_growth_requires_confirmed_defeat_and_replaces_old_hook(session_factory, flag, power):
    with session_factory() as db:
        _, _, cast = _setup(db)
        cast(condition_flags={} if flag is None else {"post_damage_defeat_condition": flag})
        assert _power(db) == power


def test_late_defeat_growth_replays_and_void_restores_original(session_factory):
    with session_factory() as db:
        _, service, cast = _setup(db)
        cast()
        action = _action(db)
        result = _damage(db, action.event_id, post_damage_defeat_condition=True)
        assert _power(db) == 150
        payload = loads_json(result.battle_event.payload_json, {})
        assert payload["confirmed_defeat_growth"][0]["after"] == 150
        # 公式读取出招前的 75，不让本次击败后的成长反过来提高本次伤害。
        context = loads_json(result.damage_event.formula_context_json, {})
        assert context["base_power"] == 75
        EventReplayService(db).replay_from_event("review", result.battle_event.event_id)
        assert _power(db) == 150
        service.void_event("review", result.battle_event.event_id,
                           BattleEventVoidInput(reason="撤销击败"))
        EventReplayService(db).replay_from_event("review", result.battle_event.event_id)
        assert _power(db) == 75


def test_already_confirmed_action_is_not_doubled_again_on_linked_damage(session_factory):
    with session_factory() as db:
        _, _, cast = _setup(db)
        cast(condition_flags={"post_damage_defeat_condition": True})
        _damage(db, _action(db).event_id, post_damage_defeat_condition=True)
        assert _power(db) == 150


def test_independent_damage_grows_once(session_factory):
    with session_factory() as db:
        _setup(db)
        _damage(db, post_damage_defeat_condition=True, new_action=True)
        assert _power(db) == 150


def test_combo_late_defeat_grows_once_for_whole_action(session_factory):
    with session_factory() as db:
        _, _, cast = _setup(db)
        cast()
        action = _action(db)
        _damage(db, action.event_id, hit_index=1, hit_count=2,
                post_damage_defeat_condition=True)
        assert _power(db) == 150
        _damage(db, action.event_id, hit_index=2, hit_count=2,
                post_damage_defeat_condition=True)
        assert _power(db) == 150


@pytest.mark.parametrize("facts", [
    dict(skill_completion="interrupted"),
    dict(hit_result="missed"),
    dict(hit_result="blocked"),
])
def test_failed_action_does_not_grow(session_factory, facts):
    with session_factory() as db:
        _, _, cast = _setup(db)
        cast(condition_flags={"post_damage_defeat_condition": True}, **facts)
        assert _power(db) == 75


def test_voided_origin_disables_linked_automatic_growth(session_factory):
    with session_factory() as db:
        _, service, cast = _setup(db)
        cast()
        action = _action(db)
        _damage(db, action.event_id, post_damage_defeat_condition=True)
        assert _power(db) == 150
        service.void_event("review", action.event_id, BattleEventVoidInput(reason="出招有误"))
        EventReplayService(db).replay_from_event("review", action.event_id)
        assert _power(db) == 75


def test_replaced_original_slot_does_not_grow_the_new_skill(session_factory):
    with session_factory() as db:
        _, _, cast = _setup(db)
        # 先冻结阳火增辉出招，再模拟本槽被另一招替换。
        cast()
        action = _action(db)
        slot = db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == "review", BattleSkillSlot.side == "self",
            BattleSkillSlot.skill_id == "skill_attack",
        ))
        db.add(SkillDefinition(
            skill_id="replacement", skill_name="替换招式", element_type="fire",
            skill_category="magic", base_power=30, base_energy_cost=1,
        ))
        db.flush()
        slot.skill_id, slot.current_power = "replacement", 30
        db.commit()
        result = _damage(db, action.event_id, post_damage_defeat_condition=True)
        assert slot.current_power == 30
        assert not loads_json(result.battle_event.payload_json, {}).get("confirmed_defeat_growth")


def test_infection_converts_defeated_targets_poison_layers_to_side_mark(session_factory):
    with session_factory() as db:
        _, _, _, _ = core._review_battle(db, "")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.skill_name = "感染病"
        skill.raw_description = "造成魔伤，若击败敌方则将中毒转化为中毒印记。"
        skill.skill_category = "magic"
        defender = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        defender.current_hp_value = 10
        defender.current_hp_percent = 1
        core._review_status(db, "effect_poison")
        core._review_status(db, "effect_poison_mark", True)
        db.flush()
        db.add(BattleEffectInstance(
            instance_id="infection_poison",
            battle_id="review",
            effect_id="effect_poison",
            category="abnormal",
            owner_scope="elf",
            owner_side="enemy",
            owner_elf_id="elf_enemy",
            layers=4,
            is_active=True,
            applied_turn=1,
        ))
        db.commit()

        result = _damage(
            db, new_action=True, skill_completion="completed", target_poison_immunity=False,
        )

        mark = db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == "review",
            BattleEffectInstance.effect_id == "effect_poison_mark",
            BattleEffectInstance.owner_scope == "side",
            BattleEffectInstance.owner_side == "self",
            BattleEffectInstance.is_active.is_(True),
        ))
        poison = db.get(BattleEffectInstance, "infection_poison")
        payload = loads_json(result.battle_event.payload_json, {})
        assert defender.is_defeated
        assert mark is not None and mark.layers == 4
        assert poison is not None and not poison.is_active and poison.layers == 0
        assert [row["status"] for row in payload["infection_poison_mark_results"]] == [
            "executed", "executed",
        ]


def test_infection_does_not_convert_poison_without_defeat(session_factory):
    with session_factory() as db:
        _, _, _, _ = core._review_battle(db, "")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.skill_name = "感染病"
        skill.raw_description = "造成魔伤，若击败敌方则将中毒转化为中毒印记。"
        skill.skill_category = "magic"
        core._review_status(db, "effect_poison")
        core._review_status(db, "effect_poison_mark", True)
        db.flush()
        db.add(BattleEffectInstance(
            instance_id="infection_poison",
            battle_id="review",
            effect_id="effect_poison",
            category="abnormal",
            owner_scope="elf",
            owner_side="enemy",
            owner_elf_id="elf_enemy",
            layers=4,
            is_active=True,
            applied_turn=1,
        ))
        db.commit()

        result = _damage(db, new_action=True, skill_completion="completed")

        assert db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == "review",
            BattleEffectInstance.effect_id == "effect_poison_mark",
            BattleEffectInstance.is_active.is_(True),
        )) is None
        assert "infection_poison_mark_results" not in loads_json(
            result.battle_event.payload_json, {},
        )
