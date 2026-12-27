"""入场选择表的正式状态、伤害、资源与回放集成验证。"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.battle_engine.profile_operations import ORDINARY_FIELDS, entry_operations
from app.battle_engine.profile_rules import ProfileCase
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.modifier_resolver import ModifierResolver
from app.db.base import utc_now
from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.schemas.battle import SwitchElfInput
from app.schemas.event import BattleEventCreate, DamageEventCreate
from app.services import trait_profile_service as profiles
from app.services.battle_service import BattleService
from app.services.buff_service import ordinary_modifier, protected_buff
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.tests import test_core_default_skill as core
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory


def setup(db, bloodline, *, side="self", types=None, hp=200):
    core._seed_static_rules(db)
    db.flush()
    battle = Battle(battle_id="profile", phase="preparation", turn_number=0,
                    self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy")
    db.add(battle)
    for current in ("self", "enemy"):
        elf = db.get(ElfDefinition, "elf_" + current)
        elf.forms_json = dumps_json({"ability": {
            "name": "稀兽花宝" if current == side else "",
            "description": profiles.DESCRIPTION if current == side else "",
        }})
        elf.element_types_json = dumps_json(types if current != side and types is not None
                                           else ["normal"])
        state = core._elf_state("profile", current, elf.elf_id, energy=10)
        state.current_hp_value, state.current_hp_percent = hp, hp / 5
        state.bloodline = bloodline if current == side else None
        db.add(state)
    db.commit()
    service = BattleService(db)
    service.start_battle("profile")
    event = db.scalars(select(BattleEvent).where(BattleEvent.event_type == "turn_start")).one()
    return battle, service, event


def actor(db, side="self"):
    return db.get(BattleElfState, f"state_profile_{side}_elf_{side}")


def effects(db):
    return {(r.owner_side, r.owner_scope, r.effect_id): r.layers
            for r in db.scalars(select(BattleEffectInstance).where(
                BattleEffectInstance.is_active.is_(True),
            ))}


@pytest.mark.parametrize("line,expected", [
    ("普通", {("self", "elf", "effect_trait_power"): 4}),
    ("水系", {("self", "elf", "effect_trait_entry_cost"): 2}),
    ("光", {("self", "elf", "effect_trait_magic_attack"): 8}),
    ("地", {("enemy", "elf", "effect_speed_down_layered"): 6,
            ("enemy", "elf", "effect_hit_count_down_layered"): 3}),
    ("龙", {("enemy", "elf", "effect_magic_defense_down_layered"): 8}),
    ("电", {("self", "elf", "effect_trait_entry_speed"): 10}),
    ("虫", {("enemy", "elf", "effect_physical_defense_down_layered"): 8}),
    ("武", {("self", "elf", "effect_trait_physical_attack"): 8}),
    ("翼", {("self", "elf", "effect_trait_hits"): 3}),
    ("萌", {("enemy", "elf", "effect_physical_attack_down_layered"): 6,
            ("enemy", "elf", "effect_magic_attack_down_layered"): 6}),
    ("恶魔系", {("self", "elf", "effect_trait_lifesteal"): 50}),
    ("机械血脉", {("self", "elf", "effect_trait_physical_defense"): 6,
                   ("self", "elf", "effect_trait_magic_defense"): 6}),
    ("幻", {("enemy", "side", "effect_starfall_mark"): 2}),
    ("首领", {}), ("污染", {}), ("奇异", {}),
])
def test_confirmed_entry_values_use_unified_effects_and_frozen_sources(
    session_factory, line, expected,
):
    with session_factory() as db:
        _, _, event = setup(db, line)
        assert effects(db) == expected
        rows = loads_json(event.payload_json)["trait_results"]
        assert rows and all(r["status"] in {"executed", "resolved"} for r in rows)
        assert all(r["profile_id"] == profiles.FLOWER and r["entry_event_id"] == event.event_id
                   and len(r["profile_digest"]) == 64 for r in rows)
        snapshot = db.get(BattleEffectSnapshot, event.snapshot_id)
        assert {r["effect_id"] for r in loads_json(snapshot.full_snapshot_json)} == {
            key[2] for key in expected
        }
        count = len(list(db.scalars(select(EffectChangeEvent))))
        assert profiles.enter(db, event, actor(db)) == []
        assert effects(db) == expected
        assert len(list(db.scalars(select(EffectChangeEvent)))) == count
        for _ in range(2):
            EventReplayService(db).replay_from_event("profile", event.event_id)
            assert effects(db) == expected
        for _, _, effect_id in expected:
            definition = db.get(EffectDefinition, effect_id)
            if effect_id in {value[0] for value in ORDINARY_FIELDS.values()}:
                assert ordinary_modifier(definition)
                assert definition.can_be_transferred and definition.can_be_stolen


@pytest.mark.parametrize("line,effect,count,immune", [
    ("火", "effect_burn", 6, "fire"),
    ("冰", "effect_freeze", 2, "ice"),
    ("毒", "effect_poison", 2, "poison"),
])
@pytest.mark.parametrize("immune_target", [False, True])
def test_entry_abnormal_uses_target_form_immunity(
    session_factory, line, effect, count, immune, immune_target,
):
    with session_factory() as db:
        _, _, event = setup(db, line, types=[immune] if immune_target else ["normal"])
        assert effects(db) == ({} if immune_target else {("enemy", "elf", effect): count})
        rows = loads_json(event.payload_json)["trait_results"]
        assert rows[-1]["status"] == ("skipped" if immune_target else "executed")
        if immune_target:
            assert rows[-1]["reason"] == "属性免疫"


def test_heal_and_energy_loss_use_actual_resources_and_replay(session_factory):
    with session_factory() as db:
        _, service, event = setup(db, "草")
        assert actor(db).current_hp_value == 300
        assert len(list(db.scalars(select(ResourceChangeEvent)))) == 1
        EventReplayService(db).replay_from_event("profile", event.event_id)
        assert actor(db).current_hp_value == 300
        actor(db).bloodline = "幽"
        actor(db, "enemy").energy = 1
        db.commit()
        service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
        event = db.scalars(select(BattleEvent).where(
            BattleEvent.event_type == "switch_elf",
        ).order_by(BattleEvent.created_at.desc())).first()
        assert actor(db, "enemy").energy == 0
        rows = list(db.scalars(select(ResourceChangeEvent).where(
            ResourceChangeEvent.battle_event_id == event.event_id,
        )))
        assert len(rows) == 1 and rows[0].before_value == 1 and rows[0].after_value == 0


def test_reentry_self_rewards_reset_and_ordinary_penalties_follow_target(session_factory):
    with session_factory() as db:
        _, service, _ = setup(db, "光")
        assert protected_buff(db.get(EffectDefinition, "effect_trait_magic_attack"))
        for _ in range(2):
            service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
            assert effects(db) == {("self", "elf", "effect_trait_magic_attack"): 8}
        actor(db).bloodline = "地"
        db.commit()
        service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
        assert len(effects(db)) == 2
        assert ordinary_modifier(db.get(EffectDefinition, "effect_speed_down_layered"))
        assert not protected_buff(db.get(EffectDefinition, "effect_hit_count_down_layered"))
        service.switch_elf("profile", SwitchElfInput(side="enemy", elf_id="elf_enemy"))
        assert not effects(db)


def test_formal_cost_damage_and_lifesteal_consume_profile_effects(session_factory):
    with session_factory() as db:
        battle, service, _ = setup(db, "水")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.base_energy_cost = 3
        db.commit()
        event = service.create_event("profile", BattleEventCreate(
            event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            target_side="enemy", target_elf_id="elf_enemy", skill_id=skill.skill_id,
            skill_confirmed=True,
        ))
        assert loads_json(event.payload_json)["skill_runtime"]["unit_energy_cost"] == 1
        assert actor(db).energy == 9
        actor(db).bloodline = "武"
        db.commit()
        service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
        context = DamageFormulaContext(
            battle_id=battle.battle_id, attacker_side="self", attacker_elf_id="elf_self",
            defender_side="enemy", defender_elf_id="elf_enemy", skill_category="physical",
            snapshot_payload=service._active_effect_snapshot_payload("profile"),
        )
        ModifierResolver(db).resolve_formula_modifiers(context, {})
        assert context.stat_stage_multiplier == Decimal("1.8")
        actor(db).bloodline = "暗"
        db.commit()
        service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
        before = actor(db).current_hp_value
        DamageEventService(db).create_damage_event("profile", DamageEventCreate(
            turn_number=1, attacker_side="self", attacker_elf_id="elf_self",
            defender_side="enemy", defender_elf_id="elf_enemy", skill_id=skill.skill_id,
            skill_confirmed=True, damage_value=21, damage_display_type="single_damage",
            sync_observation=False, new_action=True,
        ))
        assert actor(db).current_hp_value == before + 10


@pytest.mark.parametrize("line", [None, "未确认血脉"])
def test_unknown_bloodline_blocks_zero_bonus_cost_and_damage(session_factory, line):
    with session_factory() as db:
        battle, service, event = setup(db, line)
        assert not effects(db)
        assert profiles.unknown_factors(db, actor(db), 1)
        skill = db.get(SkillDefinition, "skill_attack")
        assert service._trait_skill_cost_modifier("profile", "self", "elf_self", skill)[
            "items"
        ][0]["status"] == "unknown"
        result = service.entry_damage_bonus(battle, actor(db), skill, event)
        assert result["profile_unknown"]
        # 事后填血脉不会追溯补发旧入场效果，必须重新入场或更正原事件。
        actor(db).bloodline = "水"
        db.commit()
        assert profiles.unknown_factors(db, actor(db), 1)
        service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
        assert not profiles.unknown_factors(db, actor(db), 1)
        assert effects(db) == {("self", "elf", "effect_trait_entry_cost"): 2}


def test_enemy_entry_targets_other_side_and_voided_source_does_not_survive(session_factory):
    with session_factory() as db:
        _, service, event = setup(db, "萌", side="enemy")
        assert effects(db) == {("self", "elf", "effect_physical_attack_down_layered"): 6,
                               ("self", "elf", "effect_magic_attack_down_layered"): 6}
        # 正式重放只消费已冻结的状态变化，不读取后来改变的血脉或说明。
        actor(db, "enemy").bloodline = "光"
        event.is_voided = True
        db.commit()
        EventReplayService(db).replay_from_event("profile", event.event_id)
        assert not effects(db)
        assert profiles.unknown_factors(db, actor(db, "enemy"), 1)
        assert service.get_state(db.get(Battle, "profile"))


def test_soft_deleted_definition_is_not_reenabled_or_partially_applied(session_factory):
    with session_factory() as db:
        _, service, _ = setup(db, "地")
        service.switch_elf("profile", SwitchElfInput(side="enemy", elf_id="elf_enemy"))
        db.get(EffectDefinition, "effect_hit_count_down_layered").deleted_at = utc_now()
        db.commit()
        service.switch_elf("profile", SwitchElfInput(side="self", elf_id="elf_self"))
        assert not effects(db)
        assert db.get(EffectDefinition, "effect_hit_count_down_layered").deleted_at
        assert profiles.unknown_factors(db, actor(db), 1)


def test_entry_adapter_never_rounds_unsupported_season_values():
    raw = dict(key="season", label="赛季变化", effects=[dict(
        stage="entry", target="actor", field="magic_attack", value=85,
        unit="trait_percent_until_exit",
    )])
    with pytest.raises(ValueError, match="精确转换"):
        entry_operations(ProfileCase.model_validate(raw))
