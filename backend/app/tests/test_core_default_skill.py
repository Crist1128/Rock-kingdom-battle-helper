"""核心默认技能与战斗初始资源测试。"""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.battle_engine.mana import EXTRA_LOSS, RANSOM, defeat_loss
from app.calculation.formula_context import DamageFormulaContext
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID, DEFAULT_INITIAL_ENERGY
from app.core.enums import BattleEventType, BattlePhase, DamageDisplayType, Side
from app.core.evolution import EVOLUTION_SOURCE
from app.db.base import Base
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, ResourceChangeEvent
from app.models.static import (
    EffectDefinition,
    ElfDefinition,
    ElfEvolutionChain,
    ElfEvolutionStage,
    NatureDefinition,
    PlayerElfBuild,
    PlayerElfBuildSkill,
    SkillDefinition,
)
from app.schemas.battle import (
    EndTurnInput,
    LineupInput,
    RuntimeFormChangeInput,
    SelfBuildChangeInput,
    SkillPreviewInput,
    SkillSlotRuntimeUpdateInput,
    StepChoiceInput,
    SwitchElfInput,
)
from app.schemas.event import BattleEventCreate, DamageEventCreate
from app.seed.core_skills import ensure_core_skills
from app.services import return_service as returns
from app.services import trait_service
from app.services.battle_service import BattleService
from app.services.damage_event_service import DamageEventService
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import resolve_entry
from app.services.event_replay_service import EventReplayService
from app.services.rule_preview_service import capture_current_entry, capture_event_use
from app.services.turn_settlement_service import TurnSettlementService
from app.utils.json import dumps_json, loads_json


@pytest.fixture()
def session_factory() -> Iterator[sessionmaker[Session]]:
    """创建隔离内存数据库。"""
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    Base.metadata.create_all(engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_setup_lineup_initializes_energy_and_common_skill(
    session_factory: sessionmaker[Session],
) -> None:
    """录入阵容时双方精灵初始能量为 10，并拥有默认通用技能。"""
    with session_factory() as session:
        _seed_static_rules(session)
        ensure_core_skills(session)
        session.flush()
        session.add(Battle(battle_id="battle_defaults", phase=BattlePhase.PREPARATION.value))
        session.add(
            PlayerElfBuild(
                build_id="build_self",
                elf_id="elf_self",
                nature_id="nature_test",
                individual_talent_distribution_json=dumps_json({}),
                final_stats_json=dumps_json(
                    {
                        "hp": 500,
                        "physical_attack": 100,
                        "physical_defense": 100,
                        "magic_attack": 100,
                        "magic_defense": 100,
                        "speed": 100,
                    }
                ),
            )
        )
        session.flush()
        session.add(
            PlayerElfBuildSkill(
                build_id="build_self",
                slot_index=0,
                skill_id="skill_attack",
            )
        )
        session.commit()

        BattleService(session).setup_lineup(
            "battle_defaults",
            LineupInput(
                elves=[
                    {
                        "side": "self",
                        "elf_id": "elf_self",
                        "build_id": "build_self",
                        "is_active_elf": True,
                    },
                    {"side": "enemy", "elf_id": "elf_enemy", "is_active_elf": True},
                ]
            ),
        )

        states = list(
            session.scalars(
                select(BattleElfState)
                .where(BattleElfState.battle_id == "battle_defaults")
                .order_by(BattleElfState.side)
            ).all()
        )
        assert {state.energy for state in states} == {DEFAULT_INITIAL_ENERGY}
        for state in states:
            assert DEFAULT_COMMON_SKILL_ID in loads_json(state.skill_ids_json, [])

        self_state = next(state for state in states if state.side == "self")
        assert self_state.source_build_id == "build_self"
        assert DEFAULT_COMMON_SKILL_ID in loads_json(self_state.confirmed_skill_ids_json, [])


def test_existing_battle_uses_current_avatars_without_rewriting_state(
    session_factory: sessionmaker[Session],
) -> None:
    """图鉴换图后，旧对局的原始和局内形态都能加载新图，缺图时保留历史地址。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        original = session.get(ElfDefinition, "elf_self")
        form = session.get(ElfDefinition, "elf_enemy")
        assert original and form
        original.avatar = "/api/v1/assets/rocom/raw/images/nrc_avatars/base.png"
        form.avatar = "/api/v1/assets/rocom/raw/images/nrc_avatars/form.png"
        session.flush()
        state = BattleElfState(
            state_id="state_old",
            battle_id="battle_old",
            side="self",
            elf_id=original.elf_id,
            elf_name=original.elf_name,
            avatar="old.png",
            panel_stats_json="{}",
        )
        service = BattleService(session)
        item = service._battle_elf_state_dicts([state], [])[0]
        assert item["avatar"] == item["effective_avatar"] == original.avatar

        state.runtime_form_elf_id = form.elf_id
        state.runtime_form_avatar = "old_form.png"
        item = service._battle_elf_state_dicts([state], [])[0]
        assert item["avatar"] == original.avatar
        assert item["runtime_form_avatar"] == item["effective_avatar"] == form.avatar
        assert (state.avatar, state.runtime_form_avatar) == ("old.png", "old_form.png")

        form.avatar = ""
        session.flush()
        item = service._battle_elf_state_dicts([state], [])[0]
        assert item["effective_avatar"] == "old_form.png"


def test_skill_runtime_supports_missing_hp_dynamic_energy_cost(
    session_factory: sessionmaker[Session],
) -> None:
    """Dynamic energy cost can be reduced by the actor's missing HP percent."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        session.add(
            SkillDefinition(
                skill_id="skill_missing_hp_cost",
                skill_name="missing hp cost",
                element_type="普通",
                skill_category="physical",
                base_power=50,
                base_energy_cost=8,
                priority_modifier=0,
                damage_rule_json=dumps_json(
                    {
                        "dynamic_energy_cost_rule": {
                            "missing_hp_percent_step": 10,
                            "energy_cost_delta_per_step": -1,
                        }
                    }
                ),
            )
        )
        session.add(
            Battle(
                battle_id="battle_missing_hp_cost",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
            )
        )
        session.flush()
        state = _elf_state("battle_missing_hp_cost", "self", "elf_self", energy=20)
        state.current_hp_value = 300
        state.current_hp_percent = 60.0
        session.add(state)
        event = BattleEvent(
            event_id="event_missing_hp_cost",
            battle_id="battle_missing_hp_cost",
            turn_number=1,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side="self",
            actor_elf_id="elf_self",
            skill_id="skill_missing_hp_cost",
            skill_confirmed=True,
            payload_json=dumps_json({}),
        )
        session.add(event)
        session.commit()

        result = BattleService(session)._process_skill_runtime(event)

        assert result is not None
        assert result["effective_energy_cost"] == 4
        session.flush()
        session.refresh(state)
        assert state.energy == 16


def test_other_element_skill_use_can_add_listener_skill_power(
    session_factory: sessionmaker[Session],
) -> None:
    """Using another skill of the configured element can persistently add listener power."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_listener",
                    skill_name="listener",
                    element_type="light",
                    skill_category="magic",
                    base_power=40,
                    base_energy_cost=0,
                    priority_modifier=0,
                    damage_rule_json=dumps_json(
                        {
                            "manual_review": {
                                "future_hooks": [
                                    {
                                        "hook_type": "persistent_skill_power_modifier",
                                        "target": "source_skill",
                                        "power_add": 60,
                                        "trigger": "other_element_skill_use",
                                        "element_type": "草",
                                        "status": "executable",
                                    }
                                ]
                            }
                        }
                    ),
                ),
                SkillDefinition(
                    skill_id="skill_grass_used",
                    skill_name="grass used",
                    element_type="grass",
                    skill_category="magic",
                    base_power=30,
                    base_energy_cost=0,
                    priority_modifier=0,
                ),
                Battle(
                    battle_id="battle_other_element",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                ),
                _elf_state("battle_other_element", "self", "elf_self", energy=20),
            ]
        )
        session.flush()
        session.add_all(
            [
                BattleSkillSlot(
                    slot_id="slot_listener",
                    battle_id="battle_other_element",
                    side="self",
                    elf_id="elf_self",
                    slot_index=0,
                    skill_id="skill_listener",
                    active_effect_instance_ids_json=dumps_json([]),
                    manual_override=False,
                ),
            ]
        )
        event = BattleEvent(
            event_id="event_grass_used",
            battle_id="battle_other_element",
            turn_number=1,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side="self",
            actor_elf_id="elf_self",
            skill_id="skill_grass_used",
            skill_confirmed=True,
            payload_json=dumps_json({}),
        )
        session.add(event)
        session.commit()

        result = BattleService(session)._process_skill_runtime(event)

        assert result is not None
        assert result["other_skill_use_listener_results"][0]["power_add"] == 60
        slot = session.get(BattleSkillSlot, "slot_listener")
        assert slot is not None
        assert slot.current_power == 100


def test_response_success_listener_reduces_skill_cost_until_used(
    session_factory: sessionmaker[Session],
) -> None:
    """A response-success listener can reduce its own slot cost and reset after use."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_qichen",
                    skill_name="qichen",
                    element_type="普通",
                    skill_category="status",
                    base_power=None,
                    base_energy_cost=10,
                    priority_modifier=0,
                    damage_rule_json=dumps_json(
                        {
                            "manual_review": {
                                "future_hooks": [
                                    {
                                        "hook_type": "response_success_skill_cost_listener",
                                        "target": "source_skill",
                                        "cost_delta": -3,
                                        "trigger": "any_response_success",
                                        "status": "executable",
                                    },
                                    {
                                        "hook_type": "reset_skill_cost_modifier",
                                        "target": "source_skill",
                                        "trigger": "after_skill_use",
                                        "status": "executable",
                                    },
                                ]
                            }
                        }
                    ),
                ),
                SkillDefinition(
                    skill_id="skill_response",
                    skill_name="response",
                    element_type="普通",
                    skill_category="status",
                    base_power=None,
                    base_energy_cost=0,
                    priority_modifier=0,
                ),
                Battle(
                    battle_id="battle_response_listener",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                ),
                _elf_state("battle_response_listener", "self", "elf_self", energy=30),
            ]
        )
        session.flush()
        session.add_all(
            [
                BattleSkillSlot(
                    slot_id="slot_qichen",
                    battle_id="battle_response_listener",
                    side="self",
                    elf_id="elf_self",
                    slot_index=0,
                    skill_id="skill_qichen",
                    active_effect_instance_ids_json=dumps_json([]),
                    manual_override=False,
                ),
            ]
        )
        response_event = BattleEvent(
            event_id="event_response_success",
            battle_id="battle_response_listener",
            turn_number=1,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side="self",
            actor_elf_id="elf_self",
            skill_id="skill_response",
            skill_confirmed=True,
            payload_json=dumps_json(
                {"condition_flags": {"response_attack_success": True}}
            ),
        )
        session.add(response_event)
        session.commit()

        BattleService(session)._process_skill_runtime(response_event)
        slot = session.get(BattleSkillSlot, "slot_qichen")
        assert slot is not None
        assert slot.current_energy_cost == 7

        use_event = BattleEvent(
            event_id="event_qichen_use",
            battle_id="battle_response_listener",
            turn_number=2,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side="self",
            actor_elf_id="elf_self",
            skill_id="skill_qichen",
            skill_confirmed=True,
            payload_json=dumps_json({}),
        )
        session.add(use_event)
        session.flush()
        result = BattleService(session)._process_skill_runtime(use_event)

        assert result is not None
        assert result["base_runtime_energy_cost"] == 7
        assert slot.current_energy_cost == 10


def test_effect_operation_can_target_enemy_current_turn_used_skill_slot(
    session_factory: sessionmaker[Session],
) -> None:
    """Effect operations can attach a skill-slot modifier to the opponent's used skill."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        session.add(
            EffectDefinition(
                effect_id="effect_slot_cost_up",
                effect_name="slot cost up",
                category="skill_modifier",
                polarity="negative",
                display_group="skill_modifier",
                display_priority=1,
                owner_scope="skill_slot",
                target_scope="single_skill_slot",
                attach_target_type="skill_slot",
                default_layers=1,
                max_layers=1,
                stack_rule="refresh",
                duration_type="turns",
                default_duration_turns=3,
                skill_modifier_json=dumps_json(
                    {"modifier_type": "skill_energy_cost_delta", "energy_cost_delta": 7}
                ),
            )
        )
        session.add(
            Battle(
                battle_id="battle_control",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add_all(
            [
                BattleSkillSlot(
                    slot_id="slot_enemy_used",
                    battle_id="battle_control",
                    side="enemy",
                    elf_id="elf_enemy",
                    slot_index=0,
                    skill_id="skill_attack",
                    active_effect_instance_ids_json=dumps_json([]),
                    manual_override=False,
                ),
                BattleEvent(
                    event_id="event_enemy_used",
                    battle_id="battle_control",
                    turn_number=1,
                    action_order=1,
                    event_type=BattleEventType.SKILL_USE.value,
                    actor_side="enemy",
                    actor_elf_id="elf_enemy",
                    skill_id="skill_attack",
                    skill_confirmed=True,
                    payload_json=dumps_json({}),
                ),
            ]
        )
        control_event = BattleEvent(
            event_id="event_control",
            battle_id="battle_control",
            turn_number=1,
            action_order=2,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side="self",
            actor_elf_id="elf_self",
            target_side="enemy",
            target_elf_id="elf_enemy",
            skill_id="skill_attack",
            skill_confirmed=True,
            payload_json=dumps_json({}),
        )
        session.add(control_event)
        session.commit()

        results = EffectOperationExecutor(session).execute_operations_for_event(
            control_event,
            [
                {
                    "op_type": "apply_effect",
                    "effect_id": "effect_slot_cost_up",
                    "target": "enemy_current_turn_used_skill",
                    "layers": 1,
                    "condition": "always",
                }
            ],
        )

        assert results[0]["status"] == "executed"
        instance = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.effect_id == "effect_slot_cost_up"
            )
        )
        assert instance is not None
        assert instance.owner_scope == "skill_slot"
        assert instance.owner_skill_slot_id == "slot_enemy_used"


def test_damage_event_triggers_after_use_power_modifier(
    session_factory: sessionmaker[Session],
) -> None:
    """录入攻击伤害后，应执行“使用后本技能威力增加”的技能槽钩子。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add(
            SkillDefinition(
                skill_id="skill_blow_fire",
                skill_name="吹火",
                element_type="火",
                skill_category="physical",
                base_power=50,
                base_energy_cost=1,
                priority_modifier=0,
                damage_rule_json=dumps_json(
                    {
                        "manual_review": {
                            "future_hooks": [
                                {
                                    "status": "executable",
                                    "hook_type": "persistent_skill_power_modifier",
                                    "trigger": "after_skill_use",
                                    "target": "source_skill",
                                    "power_add": 20,
                                }
                            ]
                        }
                    }
                ),
            )
        )
        session.add(
            Battle(
                battle_id="battle_blow_fire",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add_all(
            [
                _elf_state("battle_blow_fire", "self", "elf_self", energy=10),
                _elf_state("battle_blow_fire", "enemy", "elf_enemy", energy=10),
            ]
        )
        session.commit()

        DamageEventService(session).create_damage_event(
            "battle_blow_fire",
            DamageEventCreate(
                attacker_side="self",
                attacker_elf_id="elf_self",
                defender_side="enemy",
                defender_elf_id="elf_enemy",
                skill_id="skill_blow_fire",
                skill_confirmed=True,
                damage_display_type=DamageDisplayType.SINGLE_DAMAGE,
                damage_value=10,
                sync_observation=False,
            ),
        )

        slot = session.scalar(
            select(BattleSkillSlot).where(
                BattleSkillSlot.battle_id == "battle_blow_fire",
                BattleSkillSlot.skill_id == "skill_blow_fire",
            )
        )
        assert slot is not None
        assert slot.current_power == 70


def test_damage_event_triggers_other_fire_skill_power_multiplier(
    session_factory: sessionmaker[Session],
) -> None:
    """录入其他火系攻击伤害后，山火应按当前精灵自己的技能槽永久翻倍。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_mountain_fire",
                    skill_name="山火",
                    element_type="fire",
                    skill_category="physical",
                    base_power=15,
                    base_energy_cost=3,
                    priority_modifier=0,
                    damage_rule_json=dumps_json(
                        {
                            "manual_review": {
                                "future_hooks": [
                                    {
                                        "status": "executable",
                                        "hook_type": "persistent_skill_power_modifier",
                                        "trigger": "other_element_skill_use",
                                        "element_type": "火",
                                        "target": "source_skill",
                                        "power_multiplier": 2,
                                    }
                                ]
                            }
                        }
                    ),
                ),
                SkillDefinition(
                    skill_id="skill_other_fire",
                    skill_name="其他火系",
                    element_type="fire",
                    skill_category="physical",
                    base_power=30,
                    base_energy_cost=1,
                    priority_modifier=0,
                ),
            ]
        )
        session.add(
            Battle(
                battle_id="battle_mountain_fire",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add_all(
            [
                _elf_state("battle_mountain_fire", "self", "elf_self", energy=10),
                _elf_state("battle_mountain_fire", "enemy", "elf_enemy", energy=10),
                BattleSkillSlot(
                    slot_id="slot_mountain_fire",
                    battle_id="battle_mountain_fire",
                    side="self",
                    elf_id="elf_self",
                    slot_index=0,
                    skill_id="skill_mountain_fire",
                    active_effect_instance_ids_json=dumps_json([]),
                    manual_override=False,
                ),
            ]
        )
        session.commit()

        DamageEventService(session).create_damage_event(
            "battle_mountain_fire",
            DamageEventCreate(
                attacker_side="self",
                attacker_elf_id="elf_self",
                defender_side="enemy",
                defender_elf_id="elf_enemy",
                skill_id="skill_other_fire",
                skill_confirmed=True,
                damage_display_type=DamageDisplayType.SINGLE_DAMAGE,
                damage_value=10,
                sync_observation=False,
            ),
        )

        slot = session.get(BattleSkillSlot, "slot_mountain_fire")
        assert slot is not None
        assert slot.current_power == 30


def test_attack_presets_cover_full_ranking_and_preserve_general_skills(
    session_factory: sessionmaker[Session],
) -> None:
    """通用榜含状态、重复项，攻击榜仍应按采用率找到四招并独立导入。"""
    from app.data_pipeline.nrc_pet_usage.importer import import_attack_skills
    from app.data_pipeline.rocom.candymo_pet_usage_cleaner import SOURCE, clean_candymo_usage

    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        elf = session.get(ElfDefinition, "elf_enemy")
        assert elf
        elf.source_identity_key = "enemy"
        categories = ["status", "physical", "status", "magic", "physical", "magic", "magic"]
        for index, category in enumerate(categories):
            session.add(SkillDefinition(
                skill_id=f"s{index}", skill_name=f"招式{index}", element_type="normal",
                skill_category=category, base_energy_cost=2, base_power=70,
            ))
        session.commit()
        ranking = [
            {"id": i, "name": f"招式{i}", "percent": 90 - rank}
            for rank, i in enumerate([0, 1, 2, 3, 1, 4, 5, 6])
        ]
        cleaned = clean_candymo_usage(
            {"records": [{"pet_base_id": 1, "pvp": {"top_skill": ranking}}]},
            {},
            {"records": [{"fields": {"游戏编号": 1}, "nrc_records": [{"identity_key": "enemy"}]}]},
            db=session,
            nature_path=None,
        )
        row = cleaned["elves"][0]
        assert [s["skill_id"] for s in row["skills"]] == ["s0", "s1", "s2", "s3"]
        expected = ["s1", "s3", "s4", "s5"]
        assert [s["skill_id"] for s in row["attack_skills"]] == expected
        assert [s["rank"] for s in row["attack_skills"]] == [1, 2, 3, 4]
        assert row["attack_skills"][-1]["percent"] == 84
        original = {"source": SOURCE, "recommended_skills": row["skills"], "other": 42}
        elf.common_individual_talent_patterns_json = dumps_json(original)
        session.commit()
        service = BattleService(session)
        battle = Battle(battle_id="preview", enemy_active_elf_id=elf.elf_id)
        enemy = _elf_state("preview", "enemy", elf.elf_id, energy=10)

        def previews() -> list[str]:
            slots = service._battle_skill_slot_dicts(battle, [enemy], [], [], [])
            return [
                slot["skill_id"] for slot in slots if slot["slot_kind"] == "recommended_virtual"
            ]

        assert previews() == ["s1", "s3"]
        assert import_attack_skills(session, [row], source=SOURCE)["updated"] == 1
        assert loads_json(elf.common_individual_talent_patterns_json) == original
        bad = {**row, "attack_skills": [{"skill_id": "s0"}]}
        assert import_attack_skills(session, [bad], source=SOURCE, commit=True)["errors"]
        assert import_attack_skills(session, [row], source=SOURCE, commit=True)["updated"] == 1
        assert import_attack_skills(session, [row], source=SOURCE)["unchanged"] == 1
        assert loads_json(elf.common_individual_talent_patterns_json) == {
            **original, "recommended_attack_skills": row["attack_skills"]
        }
        assert previews() == expected
        assert loads_json(enemy.confirmed_skill_ids_json) == []
        session.add_all([battle, enemy])
        session.commit()
        updated = service.update_skill_slot_runtime(
            "preview",
            "recommended_skill_slot:preview:enemy:elf_enemy:s1",
            SkillSlotRuntimeUpdateInput(current_power=123, notes="测试热门技能威力覆盖"),
        )
        updated_slot = next(
            item for item in updated.skill_slots
            if item["skill_id"] == "s1" and item.get("slot_kind") == "recommended_virtual"
        )
        assert updated_slot["current_power"] == 123
        assert updated_slot["recommendation_rank"] == 1
        assert updated_slot["power_preview"]["base_power"] == 123


def test_battle_state_enriches_carried_skill_slots_with_power_preview(
    session_factory: sessionmaker[Session],
) -> None:
    """Battle state should expose carried slots and current-state power preview."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add(
            ElfDefinition(
                elf_id="elf_enemy_bench",
                elf_name="bench enemy",
                avatar="",
                element_types_json=dumps_json(["normal"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        for index in range(2, 5):
            session.add(
                SkillDefinition(
                    skill_id=f"skill_attack_{index}",
                    skill_name=f"attack {index}",
                    element_type="normal",
                    skill_category="physical",
                    base_power=40 + index,
                    base_energy_cost=index,
                    priority_modifier=0,
                )
            )
        session.add(
            EffectDefinition(
                effect_id="effect_test_physical_attack_up",
                effect_name="physical attack up",
                category="stat_modifier",
                polarity="positive",
                display_group="stat_modifier",
                display_priority=1,
                owner_scope="elf",
                target_scope="single_elf",
                attach_target_type="elf",
                default_layers=1,
                stack_rule="replace",
                duration_type="until_removed",
                clear_on_switch=True,
                stat_modifier_json=dumps_json(
                    {
                        "modifier_type": "stat_stage",
                        "stat": "physical_attack",
                        "value_type": "percent_add",
                        "value": 1.0,
                    }
                ),
            )
        )
        session.add(Battle(battle_id="battle_slot_preview", phase=BattlePhase.PREPARATION.value))
        session.add(
            PlayerElfBuild(
                build_id="build_slot_preview",
                elf_id="elf_self",
                nature_id="nature_test",
                individual_talent_distribution_json=dumps_json({}),
                final_stats_json=dumps_json(
                    {
                        "hp": 500,
                        "physical_attack": 100,
                        "physical_defense": 100,
                        "magic_attack": 100,
                        "magic_defense": 100,
                        "speed": 100,
                    }
                ),
            )
        )
        session.flush()
        for slot_index, skill_id in enumerate(
            ["skill_attack", "skill_attack_2", "skill_attack_3", "skill_attack_4"]
        ):
            session.add(
                PlayerElfBuildSkill(
                    build_id="build_slot_preview",
                    slot_index=slot_index,
                    skill_id=skill_id,
                )
            )
        session.commit()

        service = BattleService(session)
        service.setup_lineup(
            "battle_slot_preview",
            LineupInput(
                elves=[
                    {
                        "side": "self",
                        "elf_id": "elf_self",
                        "build_id": "build_slot_preview",
                        "is_active_elf": True,
                    },
                    {"side": "enemy", "elf_id": "elf_enemy", "is_active_elf": True},
                    {"side": "enemy", "elf_id": "elf_enemy_bench", "is_active_elf": False},
                ]
            ),
        )
        enemy_states = list(
            session.scalars(
                select(BattleElfState).where(
                    BattleElfState.battle_id == "battle_slot_preview",
                    BattleElfState.side == "enemy",
                )
            ).all()
        )
        assert len(enemy_states) == 2
        for enemy_state in enemy_states:
            enemy_state.panel_stats_json = dumps_json(
                {
                    "hp": 500,
                    "physical_attack": 100,
                    "physical_defense": 100,
                    "magic_attack": 100,
                    "magic_defense": 100,
                    "speed": 100,
                }
            )
            enemy_state.current_hp_value = 500
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_slot_preview",
                battle_id="battle_slot_preview",
                effect_id="effect_test_physical_attack_up",
                category="stat_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=1,
                is_active=True,
            )
        )
        enemy_definition = session.get(ElfDefinition, "elf_enemy")
        assert enemy_definition is not None
        enemy_definition.forms_json = dumps_json({
            "ability": {
                "name": "无差别过滤",
                "description": "在场时，所有精灵连击数固定为2。",
            }
        })
        enemy_definition.common_individual_talent_patterns_json = dumps_json(
            {
                "recommended_skills": [
                    {"skill_id": "skill_attack", "rank": 1, "percent": 63.5}
                ],
                "source": "api_candymo_pet_usage",
            }
        )
        session.commit()

        battle = session.get(Battle, "battle_slot_preview")
        assert battle is not None
        state = service.get_state(battle)
        self_state = next(
            item for item in state.elves
            if item["side"] == "self" and item["elf_id"] == "elf_self"
        )
        assert self_state["nature_id"] == "nature_test"
        assert self_state["nature_source"] == "runtime_state"
        self_slots = [
            item for item in state.skill_slots
            if item["side"] == "self" and item["elf_id"] == "elf_self"
        ]
        assert len(self_slots) == 4
        assert [item["slot_index"] for item in self_slots] == [0, 1, 2, 3]
        assert {item["skill_id"] for item in self_slots} == {
            "skill_attack",
            "skill_attack_2",
            "skill_attack_3",
            "skill_attack_4",
        }
        first_slot = self_slots[0]
        assert first_slot["skill_name"] == "测试攻击"
        assert first_slot["static_base_power"] == 50
        assert first_slot["effective_energy_cost"] == 0
        assert first_slot["trait_fixed_hit_count"]["hit_count"] == 2
        assert first_slot["damage_preview"]["current_target"]["hit_count"] == 2
        assert first_slot["power_preview"]["multipliers"]["stab"] == "1.25"
        assert first_slot["power_preview"]["multipliers"]["stat_stage"] == "2"
        assert first_slot["power_preview"]["effective_display_power"] == 125
        damage_preview = first_slot["damage_preview"]
        assert damage_preview["status"] == "resolved"
        assert len(damage_preview["targets"]) == 2
        recommended_slots = [
            item for item in state.skill_slots
            if item["side"] == "enemy" and item.get("slot_kind") == "recommended_virtual"
        ]
        assert len(recommended_slots) == 1
        assert recommended_slots[0]["recommendation_source"] == "api_candymo_pet_usage"
        assert recommended_slots[0]["recommendation_percent"] == 63.5
        assert recommended_slots[0]["damage_preview"]["status"] == "resolved"
        assert damage_preview["current_target"]["elf_id"] == "elf_enemy"
        assert damage_preview["current_target"]["damage_value"] == 224
        assert damage_preview["current_target"]["damage_percent"] == 44.8

        # 同一招在对手侧未确认，试算仍应完整应用双方的状态与固定连击。
        enemy_trial = SkillPreviewInput(side="enemy", elf_id="elf_enemy", skill_id="skill_attack")
        trial = service.preview_skill(battle.battle_id, enemy_trial)
        assert trial["slot_kind"] == "preview" and trial["is_virtual"]
        assert trial["damage_preview"] == recommended_slots[0]["damage_preview"]
        own_trial = SkillPreviewInput(side="self", elf_id="elf_self", skill_id="skill_attack")
        trial = service.preview_skill(battle.battle_id, own_trial)
        assert trial["damage_preview"] == damage_preview
        assert trial["power_preview"] == first_slot["power_preview"]
        adjusted = service.preview_skill(
            battle.battle_id, own_trial.model_copy(update={"power": 90}),
        )
        assert adjusted["damage_preview"]["current_target"]["damage_value"] > 224
        assert len(adjusted["damage_preview"]["targets"]) == 2
        with pytest.raises(ValueError, match="上场精灵"):
            service.preview_skill(battle.battle_id, own_trial.model_copy(update={"side": "enemy"}))
        with pytest.raises(LookupError):
            service.preview_skill(battle.battle_id, own_trial.model_copy(update={"skill_id": "x"}))
        assert not session.dirty and not session.new
        assert service.get_state(battle).skill_slots == state.skill_slots

        damage_result = DamageEventService(session).create_damage_event(
            "battle_slot_preview",
            DamageEventCreate(
                turn_number=1,
                attacker_side="enemy",
                attacker_elf_id="elf_enemy",
                defender_side="self",
                defender_elf_id="elf_self",
                skill_id="skill_attack",
                skill_confirmed=True,
                damage_display_type=DamageDisplayType.SINGLE_DAMAGE,
                damage_value=56,
                sync_observation=False,
            ),
        )
        event_payload = loads_json(damage_result.battle_event.payload_json, {})
        assert event_payload["skill_runtime"]["record_source"] == "damage_event"
        assert event_payload["skill_runtime"]["slot_created"] is True

        battle = session.get(Battle, "battle_slot_preview")
        assert battle is not None
        state_after_enemy_damage = service.get_state(battle)
        enemy_slots = [
            item for item in state_after_enemy_damage.skill_slots
            if item["side"] == "enemy" and item["elf_id"] == "elf_enemy"
        ]
        assert len(enemy_slots) == 1
        assert enemy_slots[0]["skill_id"] == "skill_attack"
        enemy_damage_preview = enemy_slots[0]["damage_preview"]
        assert enemy_damage_preview["status"] == "resolved"
        assert enemy_damage_preview["current_target"]["elf_id"] == "elf_self"
        assert enemy_damage_preview["current_target"]["status"] == "calculated"
        assert enemy_damage_preview["current_target"]["damage_value"] > 0


@pytest.mark.parametrize(("before", "after"), [(2, 7), (8, 10), (10, 10), (15, 15)])
def test_common_focus_skill_gains_energy(
    session_factory: sessionmaker[Session], before: int, after: int,
) -> None:
    """聚能通常回复 5 点，上限 10，已超额不倒扣。"""
    with session_factory() as session:
        _seed_static_rules(session)
        ensure_core_skills(session)
        session.flush()
        session.add(
            Battle(
                battle_id="battle_focus",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add(_elf_state("battle_focus", "self", "elf_self", energy=before))
        session.add(_elf_state("battle_focus", "enemy", "elf_enemy", energy=DEFAULT_INITIAL_ENERGY))
        session.commit()

        BattleService(session).create_event(
            "battle_focus",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id=DEFAULT_COMMON_SKILL_ID,
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_focus",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == after

        resource_event = session.scalar(
            select(ResourceChangeEvent).where(ResourceChangeEvent.battle_id == "battle_focus")
        )
        assert resource_event is not None
        assert resource_event.resource_type == "energy"
        assert resource_event.change_type == "gain"
        assert resource_event.before_value == before
        assert resource_event.after_value == after


def test_skill_use_consumes_base_energy_cost(
    session_factory: sessionmaker[Session],
) -> None:
    """使用普通技能时应按 SkillDefinition.base_energy_cost 扣除行动方能量。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add(
            SkillDefinition(
                skill_id="skill_cost_3",
                skill_name="测试耗能技能",
                element_type="normal",
                skill_category="physical",
                base_power=50,
                base_energy_cost=3,
                priority_modifier=0,
            )
        )
        session.add(
            Battle(
                battle_id="battle_cost",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add(_elf_state("battle_cost", "self", "elf_self", energy=DEFAULT_INITIAL_ENERGY))
        session.add(_elf_state("battle_cost", "enemy", "elf_enemy", energy=DEFAULT_INITIAL_ENERGY))
        session.commit()

        BattleService(session).create_event(
            "battle_cost",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_cost_3",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_cost",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == DEFAULT_INITIAL_ENERGY - 3

        resource_event = session.scalar(
            select(ResourceChangeEvent).where(ResourceChangeEvent.battle_id == "battle_cost")
        )
        assert resource_event is not None
        assert resource_event.resource_type == "energy"
        assert resource_event.change_type == "consume"
        assert resource_event.value == 3
        assert resource_event.before_value == DEFAULT_INITIAL_ENERGY
        assert resource_event.after_value == DEFAULT_INITIAL_ENERGY - 3


@pytest.mark.parametrize(
    ("category", "own_trait", "opponent_trait", "expected_cost"),
    [
        ("physical", None, {"name": "冰封", "description": "在场时，敌方全技能能耗+1。"}, 4),
        ("defense", {"name": "缩壳", "description": "携带的防御技能能耗-2。"}, None, 1),
        (
            "defense",
            {"name": "缩壳", "description": "携带的防御技能能耗-2。"},
            {"name": "冰封", "description": "在场时，敌方全技能能耗+1。"},
            2,
        ),
    ],
)
def test_trait_cost_modifiers_change_actual_skill_energy_consumption(
    session_factory: sessionmaker[Session],
    category: str,
    own_trait: dict | None,
    opponent_trait: dict | None,
    expected_cost: int,
) -> None:
    """特性费用修正应进入实际技能扣能，而非只影响工作台显示。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        actor = session.get(ElfDefinition, "elf_self")
        opponent = session.get(ElfDefinition, "elf_enemy")
        assert actor is not None and opponent is not None
        actor.forms_json = dumps_json({"ability": own_trait} if own_trait else {})
        opponent.forms_json = dumps_json({"ability": opponent_trait} if opponent_trait else {})
        session.add(
            SkillDefinition(
                skill_id="skill_trait_cost", skill_name="特性费用测试",
                element_type="普通", skill_category=category, base_power=0,
                base_energy_cost=3, priority_modifier=0,
            )
        )
        session.add(
            Battle(
                battle_id="battle_trait_cost", phase=BattlePhase.BATTLE.value,
                turn_number=1, self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add(_elf_state("battle_trait_cost", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_trait_cost", "enemy", "elf_enemy", energy=10))
        session.commit()

        BattleService(session).create_event(
            "battle_trait_cost",
            BattleEventCreate(
                turn_number=1, event_type=BattleEventType.SKILL_USE.value,
                actor_side="self", actor_elf_id="elf_self", target_side="enemy",
                target_elf_id="elf_enemy", skill_id="skill_trait_cost", skill_confirmed=True,
                manual_override=True,
            ),
        )

        actor_state = session.scalar(select(BattleElfState).where(
            BattleElfState.battle_id == "battle_trait_cost",
            BattleElfState.side == "self",
        ))
        assert actor_state is not None
        assert actor_state.energy == 10 - expected_cost


@pytest.mark.parametrize(
    ("name", "description", "fixed"),
    [
        ("无差别过滤", "在场时，所有精灵连击数固定为2。", 2),
        ("强制过滤", "在场时，所有精灵连击数固定为1。", 1),
    ],
)
def test_filter_traits_return_final_fixed_hit_count(
    name: str, description: str, fixed: int,
) -> None:
    result = trait_service.fixed_hit_count([{"name": name, "description": description}])
    assert result == {
        "status": "resolved", "hit_count": fixed,
        "items": [{"source": name, "hit_count": fixed}],
    }


def test_force_filter_wins_and_keeps_both_sources() -> None:
    """强制过滤优先，保留双方来源。"""
    result = trait_service.fixed_hit_count([
        {"name": "无差别过滤", "description": "在场时，所有精灵连击数固定为2。"},
        {"name": "强制过滤", "description": "在场时，所有精灵连击数固定为1。"},
    ])
    assert result["status"] == "resolved"
    assert result["hit_count"] == 1
    assert [item["hit_count"] for item in result["items"]] == [2, 1]


def test_filter_trait_overrides_manual_hit_count_for_skill_runtime(
    session_factory: sessionmaker[Session],
) -> None:
    """在场过滤的固定连击数是最终值，覆盖技能事件中的其它连击修正。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        opponent = session.get(ElfDefinition, "elf_enemy")
        assert opponent is not None
        opponent.forms_json = dumps_json({
            "ability": {
                "name": "无差别过滤",
                "description": "在场时，所有精灵连击数固定为2。",
            }
        })
        session.add(Battle(
            battle_id="battle_filter_hit_count", phase=BattlePhase.BATTLE.value,
            turn_number=1, self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        ))
        session.flush()
        session.add(_elf_state("battle_filter_hit_count", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_filter_hit_count", "enemy", "elf_enemy", energy=10))
        session.commit()

        result = BattleService(session).create_event(
            "battle_filter_hit_count",
            BattleEventCreate(
                turn_number=1, event_type=BattleEventType.SKILL_USE.value,
                actor_side="self", actor_elf_id="elf_self", target_side="enemy",
                target_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
                payload_json=dumps_json({"hit_count": 4}), manual_override=True,
            ),
        )
        runtime = loads_json(result.payload_json, {})["skill_runtime"]
        assert runtime["base_hit_count"] == 4
        assert runtime["effective_hit_count"] == 2
        assert runtime["trait_fixed_hit_count"]["status"] == "resolved"


def test_skill_use_consumes_runtime_skill_slot_energy_cost(
    session_factory: sessionmaker[Session],
) -> None:
    """Runtime skill slot cost should override SkillDefinition.base_energy_cost."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add(
            SkillDefinition(
                skill_id="skill_cost_runtime",
                skill_name="runtime cost skill",
                element_type="normal",
                skill_category="physical",
                base_power=50,
                base_energy_cost=3,
                priority_modifier=0,
            )
        )
        session.add(
            Battle(
                battle_id="battle_runtime_cost",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add(
            _elf_state("battle_runtime_cost", "self", "elf_self", energy=DEFAULT_INITIAL_ENERGY)
        )
        session.add(
            _elf_state("battle_runtime_cost", "enemy", "elf_enemy", energy=DEFAULT_INITIAL_ENERGY)
        )
        session.add(
            BattleSkillSlot(
                slot_id="runtime_slot_cost",
                battle_id="battle_runtime_cost",
                side="self",
                elf_id="elf_self",
                slot_index=0,
                skill_id="skill_cost_runtime",
                current_energy_cost=1,
                active_effect_instance_ids_json=dumps_json([]),
            )
        )
        session.commit()

        event = BattleService(session).create_event(
            "battle_runtime_cost",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_cost_runtime",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_runtime_cost",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == DEFAULT_INITIAL_ENERGY - 1

        payload = loads_json(event.payload_json, {})
        assert payload["skill_runtime"]["static_energy_cost"] == 3
        assert payload["skill_runtime"]["effective_energy_cost"] == 1


def test_side_skill_modifier_mark_changes_runtime_energy_cost(
    session_factory: sessionmaker[Session],
) -> None:
    """Side-scope skill modifier marks should affect skill runtime cost."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_cost_marked",
                    skill_name="marked cost skill",
                    element_type="normal",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=3,
                    priority_modifier=0,
                ),
                EffectDefinition(
                    effect_id="effect_wet_mark",
                    effect_name="wet mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    skill_modifier_json=dumps_json(
                        {
                            "modifier_type": "energy_cost_delta",
                            "energy_cost_delta_per_layer": -1,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_mark_cost",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_mark_cost", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_mark_cost", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_wet",
                battle_id="battle_mark_cost",
                effect_id="effect_wet_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=2,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        event = BattleService(session).create_event(
            "battle_mark_cost",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_cost_marked",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_mark_cost",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == 9
        payload = loads_json(event.payload_json, {})
        assert payload["skill_runtime"]["effective_energy_cost"] == 1


def test_one_use_cost_modifier_is_consumed_after_skill_use(
    session_factory: sessionmaker[Session],
) -> None:
    """一次性费用修正参与扣能后应扣减 remaining_uses 并失效。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_once_cost",
                    skill_name="once cost skill",
                    element_type="normal",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=3,
                    priority_modifier=0,
                ),
                EffectDefinition(
                    effect_id="effect_team_energy_cost_down_layered",
                    effect_name="team cost down",
                    category="skill_modifier",
                    polarity="positive",
                    display_group="skill_modifier",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    skill_modifier_json=dumps_json(
                        {
                            "modifier_type": "energy_cost_delta",
                            "energy_cost_delta_per_layer": -1,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_once_cost",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_once_cost", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_once_cost", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_once_cost",
                battle_id="battle_once_cost",
                effect_id="effect_team_energy_cost_down_layered",
                category="skill_modifier",
                owner_scope="side",
                owner_side="self",
                layers=2,
                remaining_uses=1,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        event = BattleService(session).create_event(
            "battle_once_cost",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_once_cost",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_once_cost",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == 9
        instance = session.get(BattleEffectInstance, "effect_once_cost")
        assert instance is not None
        assert instance.is_active is False
        assert instance.remaining_uses == 0
        payload = loads_json(event.payload_json, {})
        assert payload["skill_runtime"]["effective_energy_cost"] == 1
        assert payload["skill_runtime"]["consumed_skill_modifier_effects"][0]["status"] == (
            "consumed"
        )


def test_damage_event_applies_and_consumes_one_use_power_modifier(
    session_factory: sessionmaker[Session],
) -> None:
    """下一次攻击威力修正应进入伤害上下文，并在伤害事件后消耗。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_power_once",
                    skill_name="once power skill",
                    element_type="普通",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=0,
                    priority_modifier=0,
                ),
                EffectDefinition(
                    effect_id="effect_skill_power_up_layered",
                    effect_name="skill power up",
                    category="skill_modifier",
                    polarity="positive",
                    display_group="skill_modifier",
                    display_priority=1,
                    owner_scope="elf",
                    target_scope="single_elf",
                    attach_target_type="elf",
                    skill_modifier_json=dumps_json(
                        {
                            "modifier_type": "skill_power_add",
                            "power_add_per_layer": 10,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_once_power",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_once_power", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_once_power", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_once_power",
                battle_id="battle_once_power",
                effect_id="effect_skill_power_up_layered",
                category="skill_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=7,
                remaining_uses=1,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        result = DamageEventService(session).create_damage_event(
            "battle_once_power",
            DamageEventCreate(
                turn_number=1,
                attacker_side="self",
                attacker_elf_id="elf_self",
                defender_side="enemy",
                defender_elf_id="elf_enemy",
                skill_id="skill_power_once",
                skill_confirmed=True,
                damage_display_type=DamageDisplayType.SINGLE_DAMAGE,
                damage_value=100,
                sync_observation=False,
            ),
        )

        context = loads_json(result.damage_event.formula_context_json, {})
        skill_modifier = context["rule_resolution_details"]["skill_modifier"][0]
        assert skill_modifier["effect_instance_id"] == "effect_once_power"
        assert skill_modifier["power_add"] == "70"
        assert str(context["flat_power_bonus"]) == "70"
        instance = session.get(BattleEffectInstance, "effect_once_power")
        assert instance is not None
        assert instance.is_active is False
        assert instance.remaining_uses == 0
        event_payload = loads_json(result.battle_event.payload_json, {})
        assert event_payload["consumed_skill_modifier_effects"][0]["effect_instance_id"] == (
            "effect_once_power"
        )


def test_combo_damage_event_uses_manual_hit_count_for_total_and_context(
    session_factory: sessionmaker[Session],
) -> None:
    """连击伤害事件应以手动连击数为准，并用单段×次数更新总伤害。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        skill = session.get(SkillDefinition, "skill_attack")
        assert skill is not None
        skill.hit_rule_json = dumps_json(
            {
                "damage_display_type": "combo_repeated_damage",
                "runtime_record_strategy": "per_hit_damage",
                "hit_count": 3,
            }
        )
        session.add(
            Battle(
                battle_id="battle_combo_damage",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.flush()
        session.add(_elf_state("battle_combo_damage", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_combo_damage", "enemy", "elf_enemy", energy=10))
        session.commit()

        result = DamageEventService(session).create_damage_event(
            "battle_combo_damage",
            DamageEventCreate(
                turn_number=1,
                attacker_side="self",
                attacker_elf_id="elf_self",
                defender_side="enemy",
                defender_elf_id="elf_enemy",
                skill_id="skill_attack",
                skill_confirmed=True,
                damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
                per_hit_damage_value=45,
                hit_count=2,
                sync_observation=False,
            ),
        )

        assert result.damage_event.damage_value == 90
        assert result.damage_event.computed_total_damage_value == 90
        context = loads_json(result.damage_event.formula_context_json, {})
        assert context["hit_count"] == 2
        assert context["rule_resolution_details"]["hit_rule"]["source"] == "manual_payload"
        assert context["rule_resolution_details"]["hit_rule"]["skill_hit_count"] == 3
        enemy_state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_combo_damage",
                BattleElfState.side == "enemy",
                BattleElfState.elf_id == "elf_enemy",
            )
        )
        assert enemy_state is not None
        assert enemy_state.current_hp_value == 410
        resource_event = session.scalar(
            select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_id == "battle_combo_damage",
                ResourceChangeEvent.resource_type == "hp",
            )
        )
        assert resource_event is not None
        assert resource_event.value == 90


def test_conditional_mark_skill_modifiers_require_matching_flags(
    session_factory: sessionmaker[Session],
) -> None:
    """条件类印记必须等玩家/事件明确标记后才进入威力公式。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                EffectDefinition(
                    effect_id="effect_windrise_mark",
                    effect_name="windrise mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    skill_modifier_json=dumps_json(
                        {
                            "modifier_type": "skill_power_multiplier",
                            "power_multiplier_add_per_layer": 0.2,
                            "required_condition_flag": "actor_moves_before_target",
                            "skill_category": "physical_or_magic",
                        }
                    ),
                ),
                EffectDefinition(
                    effect_id="effect_electric_charge_mark",
                    effect_name="electric charge mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=2,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    skill_modifier_json=dumps_json(
                        {
                            "modifier_type": "burst_power_add",
                            "skill_category": "physical_or_magic",
                            "power_add_per_layer": 10,
                            "requires_burst": True,
                        }
                    ),
                ),
            ]
        )
        session.commit()

        snapshot_payload = [
            {
                "effect_id": "effect_windrise_mark",
                "owner_scope": "side",
                "owner_side": "self",
                "layers": 2,
            },
            {
                "effect_id": "effect_electric_charge_mark",
                "owner_scope": "side",
                "owner_side": "self",
                "layers": 2,
            },
        ]
        context = DamageFormulaContext(
            battle_id="battle_modifier_flags",
            attacker_side="self",
            defender_side="enemy",
            skill_category="magic",
            base_power=50,
            snapshot_payload=snapshot_payload,
        )

        service = BattleService(session)
        no_flags = service._skill_power_modifier_from_effects(context, snapshot_payload, "")
        assert no_flags["items"] == []
        assert no_flags["flat_power_bonus"] == 0

        context.rule_resolution_details["condition_flags"] = {
            "actor_moves_before_target": True,
            "burst_triggered": True,
        }
        with_flags = service._skill_power_modifier_from_effects(context, snapshot_payload, "")
        assert str(with_flags["multiplier"]) == "1.4"
        assert with_flags["flat_power_bonus"] == 20


def test_cute_mark_adds_one_layer_to_new_positive_stat_buff(
    session_factory: sessionmaker[Session],
) -> None:
    """萌化印记只给新获得的属性类增益额外 +1 层。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_gain_attack",
                    skill_name="gain attack",
                    element_type="normal",
                    skill_category="status",
                    base_power=None,
                    base_energy_cost=0,
                    priority_modifier=0,
                    effect_operations_json=dumps_json(
                        [
                            {
                                "op_type": "apply_effect",
                                "effect_id": "effect_attack_up_layered",
                                "target": "actor_side",
                                "layers": 1,
                                "condition": "always",
                            }
                        ]
                    ),
                ),
                EffectDefinition(
                    effect_id="effect_cute_mark",
                    effect_name="cute mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                ),
                EffectDefinition(
                    effect_id="effect_attack_up_layered",
                    effect_name="attack up",
                    category="stat_modifier",
                    polarity="positive",
                    display_group="stat_modifier",
                    display_priority=2,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    stack_rule="add_layers",
                    stat_modifier_json=dumps_json(
                        {
                            "modifier_type": "stat_stage",
                            "stat": "physical_attack",
                            "value_per_layer": 0.1,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_cute_mark_bonus",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_cute_mark_bonus", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_cute_mark_bonus", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_cute",
                battle_id="battle_cute_mark_bonus",
                effect_id="effect_cute_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=3,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        event = BattleService(session).create_event(
            "battle_cute_mark_bonus",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_gain_attack",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        applied = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_cute_mark_bonus",
                BattleEffectInstance.effect_id == "effect_attack_up_layered",
                BattleEffectInstance.owner_side == "self",
                BattleEffectInstance.is_active.is_(True),
            )
        )
        assert applied is not None
        assert applied.layers == 2
        payload = loads_json(event.payload_json, {})
        result = payload["effect_operation_results"][0]
        assert result["layer_bonus_sources"][0]["reason"] == "cute_mark_positive_stat_bonus"


def test_entry_turn_replay_and_inherited_burst(session_factory: sessionmaker[Session]) -> None:
    """实际首发、同宠返场和借来的雷暴共用入场时点。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        session.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {"name": "专注力", "description": "入场首回合，获得物攻+100%。"}
        })
        battle = Battle(
            battle_id="entry", phase="preparation", turn_number=0,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        session.add(battle)
        storm = "rocom_skill_a6bfdb6f16"
        for skill_id, text, rules in [
            ("pulse", "造成魔伤，迸发：本技能使用次数+1。", {
                "dynamic_use_count_rule": {"condition": "burst_active", "use_count_delta": 1},
            }),
            (
                storm,
                "造成魔伤，迸发：本技能获得所有生效过的迸发，每获得1种，本技能能耗+1，威力+10。",
                {},
            ),
            ("zap", "造成魔伤，2连击，迸发：本次技能威力+20。", {
                "dynamic_power_rule": {"condition": "burst_active", "power_add": 20},
            }),
        ]:
            session.add(SkillDefinition(
                skill_id=skill_id, skill_name=skill_id, raw_description=text,
                skill_category="magic", element_type="electric", base_power=50,
                base_energy_cost=1, damage_rule_json=dumps_json(rules),
            ))
        session.flush()
        actor = _elf_state("entry", "self", "elf_self", energy=30)
        session.add_all([actor, _elf_state("entry", "enemy", "elf_enemy", energy=10)])
        for index, key in enumerate(["skill_attack", "pulse", storm, "zap"]):
            session.add(BattleSkillSlot(
                slot_id=key, skill_id=key, slot_index=index, side="self",
                battle_id="entry", elf_id="elf_self",
            ))
        session.commit()
        service = BattleService(session)
        service.start_battle("entry")
        assert battle.turn_number == 1

        def preview(key):
            slots = service.get_state(battle).skill_slots
            return next(s for s in slots if s["skill_id"] == key and s["side"] == "self")

        def cast(key):
            return service.create_event("entry", BattleEventCreate(
                turn_number=battle.turn_number, event_type="skill_use", actor_side="self",
                actor_elf_id="elf_self", skill_id=key, skill_confirmed=True,
                target_side="enemy", target_elf_id="elf_enemy",
            ))

        def entry_use():
            return capture_current_entry(session, battle_id="entry", side=Side.SELF)

        first = entry_use()
        assert first.trigger == "entry" and first.conditions.entry.entry_reason == "initial"
        assert first.action_id == first.conditions.entry.entry_event_id
        assert preview("skill_attack")["power_preview"]["multipliers"]["stat_stage"] == "2"
        assert preview("zap")["power_preview"]["effective_display_power"] == 70
        assert preview("pulse")["damage_preview"]["current_target"]["effective_use_count"] == 2
        pulse = cast("pulse")
        assert loads_json(pulse.payload_json, {})["skill_runtime"]["effective_use_count"] == 2
        battle.turn_number = 2
        session.commit()
        assert preview("skill_attack")["power_preview"]["multipliers"]["stat_stage"] == "1"
        assert preview(storm)["power_preview"]["burst_inheritance"]["unique_effect_count"] == 0
        old = cast(storm)
        assert loads_json(old.payload_json, {})["skill_runtime"]["effective_energy_cost"] == 1
        service.switch_elf("entry", SwitchElfInput(side="self", elf_id="elf_self"))
        returned = entry_use()
        assert returned.action_id != first.action_id
        assert returned.conditions.entry.entry_reason == "return"
        assert preview("skill_attack")["power_preview"]["multipliers"]["stat_stage"] == "2"
        history = preview(storm)["power_preview"]["burst_inheritance"]
        assert history["unique_effect_count"] == 1 and history["power_add"] == 10
        assert history["use_count_delta"] == 1
        after = cast(storm)
        assert preview(storm)["power_preview"]["burst_inheritance"]["unique_effect_count"] == 1
        assert "burst_trigger_event_id" not in loads_json(after.payload_json, {})
        bench = _elf_state("entry", "self", "elf_enemy", energy=12)
        bench.is_active_elf = False
        session.add(bench)
        session.commit()
        service.switch_elf("entry", SwitchElfInput(side="self", elf_id="elf_enemy"))
        assert entry_use().conditions.entry.entry_reason == "switch"
        assert resolve_entry(session, actor, 2) is None
        actor.energy = 0
        session.commit()
        original = capture_event_use(session, old)
        assert original.conditions.entry == resolve_entry(
            session, actor, 2, created=old.created_at, live=False
        )
        assert original.conditions.entry.entry_event_id == first.action_id
        assert original.conditions.actor_energy == 28
        assert original.conditions.burst_active is False
        assert capture_event_use(session, after).conditions.burst_active is True
        assert capture_event_use(session, after).conditions.entry == returned.conditions.entry
        assert preview("skill_attack")["power_preview"]["multipliers"]["stat_stage"] == "1"

        # 正式事件可以在换宠后按其冻结的阵营历史核对，执行桥接不再扣能。
        from app.battle_engine.compiler import compile_rules
        from app.services.data_packages.archive import encode
        from app.services.rule_execution_service import RuleExecutionService
        from app.tests.test_burst_history_and_threat import burst_program

        data = burst_program().rules.payload()
        data["definitions"][0]["id"] = storm
        program = compile_rules(encode(data))
        saved = capture_event_use(session, after, program)
        assert saved.burst_history.complete
        assert [f.source_id for f in saved.burst_history.effects] == ["pulse"]
        bridge = RuleExecutionService(session)
        assert bridge.preview_saved_skill_event(pulse, program).status == "verified"
        before = (actor.energy, after.snapshot_id, after.payload_json)
        assert bridge.preview_saved_skill_event(after, program).status == "verified"
        assert bridge.execute_saved_skill_event(after, program).status == "verified"
        assert before == (actor.energy, after.snapshot_id, after.payload_json)
        partial = compile_rules(encode({**data, "definitions": data["definitions"][1:]}))
        assert bridge.preview_saved_skill_event(after, partial).status == "blocked"
        partial = compile_rules(encode({**data, "definitions": data["definitions"][:1]}))
        assert bridge.preview_saved_skill_event(pulse, partial).status == "blocked"
        changed = loads_json(after.payload_json, {})
        changed["skill_runtime"]["burst_inheritance"]["power_add"] += 10
        after.payload_json = dumps_json(changed)
        assert bridge.execute_saved_skill_event(after, program).status == "blocked"


def test_automatic_returns_and_step_choices(session_factory: sessionmaker[Session]) -> None:
    """重启和过载分别返场。踏雷逐招确认，继承不作为新迸发再入库。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        actor = _elf_state("cycle", "self", "elf_self", energy=50)
        enemy = _elf_state("cycle", "enemy", "elf_enemy", energy=8)
        battle = Battle(
            battle_id="cycle", phase="preparation", turn_number=0,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        session.add_all([battle, actor, enemy])
        for key, text, category in [
            ("restart", returns.REBOOT, "status"), ("overload", returns.OVERLOAD, "status"),
            ("step", returns.STEP, "status"), ("light", "造成魔伤。", "magic"),
            ("entry_power", "造成魔伤，每次入场，本技能威力永久+40。", "magic"),
            ("zap", "造成魔伤，迸发：本次技能威力+20。", "magic"),
            ("force", returns.FORCE_RETURN, "magic"),
        ]:
            session.add(SkillDefinition(
                skill_id=key, skill_name=key, raw_description=text, base_energy_cost=2,
                skill_category=category, element_type="light" if key == "light" else "electric",
                base_power=50 if category == "magic" else None,
                effect_operations_json=dumps_json([{
                    "op_type": "prepare_next_switch_in_effect", "effect_type": "force_switch",
                    "switch_mode": "return_to_field", "condition": "response_status_success",
                }]) if key == "force" else None,
            ))
        session.add(EffectDefinition(
            effect_id="effect_energy_cost_up_layered", effect_name="能耗增加",
            category="skill_modifier", polarity="negative", display_group="skill_modifier",
            display_priority=1, owner_scope="elf", target_scope="single_elf",
            attach_target_type="elf", stack_rule="add_layers", clear_on_switch=True,
            skill_modifier_json=dumps_json({"energy_cost_delta_per_layer": 1}),
        ))
        session.flush()
        for idx, key in enumerate(["light", "entry_power", "zap", "step"]):
            session.add(BattleSkillSlot(
                slot_id=key, skill_id=key, slot_index=idx, side="self",
                battle_id="cycle", elf_id="elf_self",
            ))
        session.add(BattleSkillSlot(
            slot_id="other", skill_id="light", slot_index=0, side="enemy",
            battle_id="cycle", elf_id="elf_enemy",
        ))
        session.commit()
        service = BattleService(session)
        service.start_battle("cycle")

        def cast(key, **flags):
            row = service.create_event("cycle", BattleEventCreate(
                turn_number=battle.turn_number, event_type="skill_use", actor_side="self",
                actor_elf_id="elf_self", skill_id=key, skill_confirmed=True,
                target_side="enemy", target_elf_id="elf_enemy",
                payload_json=dumps_json({"condition_flags": flags}),
            ))
            return loads_json(row.payload_json, {})

        def end():
            row = service.end_turn("cycle", EndTurnInput())
            return loads_json(row.battle_event.payload_json, {})["scheduled_returns"]

        def slot(key):
            return next(s for s in service.get_state(battle).skill_slots if s["slot_id"] == key)

        def ability(text, name="特性"):
            session.get(ElfDefinition, "elf_self").forms_json = dumps_json({
                "ability": {"name": name, "description": text}
            })
            session.commit()

        assert slot("entry_power")["current_power"] == 90
        cast("restart")
        assert len(end()) == 1
        cast("overload")
        assert len(end()) == 2
        assert slot("entry_power")["current_power"] == 210
        assert resolve_entry(session, actor, 3).entry_reason == "return"
        ability("攻击技能获得迸发：敌方获得全技能能耗+1。", "超负荷")
        assert cast("zap")["skill_runtime"]["effective_energy_cost"] == 4
        assert slot("other")["effective_energy_cost"] == 3
        assert not end()
        ability("")
        cast("step")
        assert len(end()) == 1
        bonus = service.get_state(battle).return_bonuses["self"]
        assert bonus["inherit"] == "manual" and len(bonus["effects"]) == 2

        def choose(key, effect):
            service.confirm_step("cycle", StepChoiceInput(
                entry_id=bonus["entry_id"], skill_id=key, effect_key=effect,
            ))

        power = "skill:zap:power:20"
        cost = "trait:超负荷:opponent_energy_cost:1"
        assert bonus["eligible_skill_ids"] == ["light", "entry_power", "zap"]
        assert slot("light")["power_preview"]["burst_inheritance"]["step"]["pending"]
        assert slot("light")["power_preview"]["effective_display_power"] == 50
        with pytest.raises(ValueError):
            choose("step", power)
        with pytest.raises(ValueError):
            choose("light", "fake")
        choose("light", power)
        choose("entry_power", cost)
        assert slot("light")["power_preview"]["effective_display_power"] == 70
        choice_id = slot("light")["power_preview"]["burst_inheritance"]["step"]["choice_event_id"]
        from app.services.event_dependency_service import EventDependencies

        deps = EventDependencies.load(session, "cycle")
        assert choice_id in deps.descendants([bonus["entry_id"]])
        assert slot("entry_power")["power_preview"]["burst_inheritance"]["power_add"] == 0
        from app.battle_engine.compiler import compile_rules
        from app.services.data_packages.archive import encode
        from app.services.rule_execution_service import RuleExecutionService
        from app.tests.test_supplement_rules import candidate

        data = candidate("造成魔伤。", category="magic").rules.payload()
        data["definitions"][0]["id"] = "light"
        for key, text, trait in [
            ("zap", "造成魔伤，迸发：本次技能威力+20。", False),
            ("overload_trait", "攻击技能获得迸发：敌方获得全技能能耗+1。", True),
        ]:
            row = candidate(text, trait=trait, category="magic").rules.payload()["definitions"][0]
            row["id"] = key
            if trait:
                row.update(name="超负荷", elf_ids=["elf_self"])
            data["definitions"].append(row)
        program = compile_rules(encode(data))
        bridge = RuleExecutionService(session)
        manual = cast("light")["skill_runtime"]
        original = session.get(BattleEvent, manual["rule_input"]["action_id"])
        choose("light", None)
        assert slot("light")["power_preview"]["effective_display_power"] == 50
        frozen = capture_event_use(session, original, program).step_inheritance
        assert frozen.choice_event_id == choice_id and frozen.history.complete
        assert [f.value for f in frozen.history.effects] == [20]
        manual_rules = compile_rules(encode({**data, "definitions": data["definitions"][:2]}))
        assert bridge.execute_saved_skill_event(original, manual_rules).status == "verified"
        unconfirmed = cast("light")["skill_runtime"]
        pending = session.get(BattleEvent, unconfirmed["rule_input"]["action_id"])
        assert bridge.preview_saved_skill_event(pending, program).status == "blocked"
        assert "burst_trigger_event_id" not in cast("entry_power")
        assert slot("other")["effective_energy_cost"] == 4
        assert not end()
        with pytest.raises(ValueError):
            choose("entry_power", power)
        cast("step", response_defense_success=True)
        end()
        extra = service.preview_skill("cycle", SkillPreviewInput(
            side="self", elf_id="elf_self", skill_id="force",
        ))
        assert extra["power_preview"]["effective_display_power"] == 50
        assert "step" not in extra["power_preview"]["burst_inheritance"]
        assert slot("light")["power_preview"]["effective_display_power"] == 70
        assert slot("zap")["power_preview"]["effective_display_power"] == 70
        all_used = cast("light")["skill_runtime"]
        assert all_used["effective_energy_cost"] == 2
        assert all_used["burst_opponent_cost"] == 1
        original = session.get(BattleEvent, all_used["rule_input"]["action_id"])
        inherited = capture_event_use(session, original, program).step_inheritance
        assert inherited.history.complete and len(inherited.history.effects) == 2
        assert slot("other")["effective_energy_cost"] == 5
        end()
        assert "pending_next_switch_in" not in cast("force", response_status_success=True)
        assert end()[0]["side"] == "enemy"
        assert slot("other")["effective_energy_cost"] == 2
        ability(returns.ENCORE, "安可")
        cast("light")
        auto = end()[0]
        assert auto["plan"]["reason"] == "安可"
        assert resolve_entry(session, actor, battle.turn_number).within()
        session.get(BattleEvent, auto["plan"]["source_event_id"]).is_voided = True
        session.commit()
        assert not resolve_entry(session, actor, battle.turn_number).within()
        assert "self" not in service.get_state(battle).return_bonuses
        cast("restart")
        actor.is_defeated = True
        session.commit()
        assert end()[0]["status"] == "skipped"
        assert not end()


def test_link_damage_to_distinct_same_skill_actions(session_factory: sessionmaker[Session]) -> None:
    """同回合两次出招可分别补录。逐段与汇总不能混用，不能重复扣血和能量。"""
    with session_factory() as db:
        _seed_static_rules(db)
        db.flush()
        db.get(SkillDefinition, "skill_attack").base_energy_cost = 2
        battle = Battle(
            battle_id="links", phase="battle", turn_number=1,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        actor = _elf_state("links", "self", "elf_self", energy=10)
        target = _elf_state("links", "enemy", "elf_enemy", energy=10)
        db.add_all([battle, actor, target])
        db.commit()

        def cast():
            return BattleService(db).create_event("links", BattleEventCreate(
                event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id="elf_self",
                target_side="enemy", target_elf_id="elf_enemy", skill_id="skill_attack",
                skill_confirmed=True,
            ))

        def record(index=None, **fields):
            return DamageEventService(db).create_damage_event("links", DamageEventCreate(
                attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
                defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
                damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
                per_hit_damage_value=7, hit_count=2, hit_index=index,
                sync_observation=False, **fields,
            ))

        a, b = cast(), cast()
        assert actor.energy == 6
        with pytest.raises(ValueError, match="多次同名"):
            record()
        with pytest.raises(ValueError, match="不符"):
            record(action_event_id="missing")
        first = record(1, action_event_id=b.event_id)
        assert first.damage_event.damage_value == 7
        with pytest.raises(ValueError, match="重复段"):
            record(1, action_event_id=b.event_id)
        with pytest.raises(ValueError, match="重复段"):
            record(action_event_id=b.event_id)
        record(2, action_event_id=b.event_id)
        auto = record()
        assert loads_json(auto.battle_event.payload_json, {})["action_event_id"] == a.event_id
        assert target.current_hp_value == 472 and actor.energy == 6
        separate = record(1, new_action=True)
        record(2, action_event_id=separate.battle_event.event_id)
        assert target.current_hp_value == 458 and actor.energy == 4


def test_segment_runtime_and_end_turn_replay(session_factory: sessionmaker[Session]) -> None:
    """分段出招只扣一次，逐段受击与整招受击区分，回合末改值可重放。"""
    with session_factory() as db:
        _seed_static_rules(db)
        db.flush()
        battle = Battle(
            battle_id="seg", phase="battle", turn_number=1,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        actor = _elf_state("seg", "self", "elf_self", energy=10)
        target = _elf_state("seg", "enemy", "elf_enemy", energy=10)
        db.add_all([battle, actor, target])

        def hook(trigger, **fields):
            return dict(status="executable", target="source_skill", trigger=trigger,
                        hook_type=("persistent_skill_cost_modifier" if "cost_delta" in fields
                                   else "persistent_skill_power_modifier"), **fields)

        attack = db.get(SkillDefinition, "skill_attack")
        attack.base_energy_cost = 2
        attack.damage_rule_json = dumps_json({"manual_review": {"future_hooks": [
            hook("after_skill_use", power_add=10), hook("end_turn_in_field", power_add=20),
        ]}})
        for idx, (key, description, operation) in enumerate([
            ("rock", "每被攻击1次，本技能能耗永久-1。", hook("damage_taken", cost_delta=-1)),
            ("scout", "每受到1次抵抗的技能攻击（不含连击），本技能威力永久+20。",
             hook("damage_taken_resisted", power_add=20, per_damage_hit=True)),
            ("guess", "回合结束时，本技能威力永久+20。", hook("end_turn_in_field", power_add=20)),
        ]):
            db.add(SkillDefinition(
                skill_id=key, skill_name=key, element_type="普通", skill_category="physical",
                base_power=50, base_energy_cost=6, raw_description=description,
                damage_rule_json=dumps_json({"manual_review": {"future_hooks": [operation]}}),
            ))
            db.flush()
            db.add(BattleSkillSlot(
                slot_id=key if idx < 2 else "recommended_skill_slot:guess", skill_id=key,
                battle_id="seg", side="enemy", elf_id="elf_enemy", slot_index=idx,
            ))
        db.commit()
        service = BattleService(db)

        def cast(index):
            return service.create_event("seg", BattleEventCreate(
                event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id="elf_self",
                target_side="enemy", target_elf_id="elf_enemy", skill_id="skill_attack",
                skill_confirmed=True, action_order=2,
                payload_json=dumps_json(dict(hit_index=index, hit_count=2)),
            ))

        first = cast(1)
        slot_id = loads_json(first.payload_json, {})["skill_runtime"]["slot_id"]
        slot = db.get(BattleSkillSlot, slot_id)
        assert slot.current_power in (None, 50)
        second = cast(2)
        assert loads_json(second.payload_json, {})["action_event_id"] == first.event_id
        assert slot.current_power == 60 and actor.energy == 8

        def hit(index, **fields):
            return DamageEventService(db).create_damage_event("seg", DamageEventCreate(
                attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
                defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
                damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
                per_hit_damage_value=7, hit_count=2, hit_index=index,
                condition_flags={"damage_resisted": True}, sync_observation=False, **fields,
            ))

        hit(1, defense_skill_id="rock")
        damage = hit(2)
        formula = loads_json(damage.damage_event.formula_context_json, {})
        assert formula["base_power"] == 50
        assert formula["snapshot_id"] == loads_json(first.payload_json, {})["attack_snapshot_id"]
        assert loads_json(damage.battle_event.payload_json, {})["defense_skill_id"] == "rock"
        assert slot.current_power == 60 and actor.energy == 8
        assert db.get(BattleSkillSlot, "rock").current_energy_cost == 4
        assert db.get(BattleSkillSlot, "scout").current_power == 70
        hit(1, new_action=True)
        assert slot.current_power == 60 and actor.energy == 6
        hit(2)
        assert slot.current_power == 70 and actor.energy == 6
        assert db.get(BattleSkillSlot, "rock").current_energy_cost == 2
        assert db.get(BattleSkillSlot, "scout").current_power == 90
        service.end_turn("seg", EndTurnInput())
        assert slot.current_power == 90
        assert db.get(BattleSkillSlot, "recommended_skill_slot:guess").current_power is None
        db.get(ElfDefinition, "elf_enemy").forms_json = dumps_json({
            "ability": {"name": "陨落", "description": "在场时，双方回合结束时的效果不会触发。"}
        })
        db.commit()
        end = service.end_turn("seg", EndTurnInput())
        assert loads_json(end.battle_event.payload_json, {})["end_turn_policy"]["suppressed"]
        assert slot.current_power == 90 and battle.turn_number == 3
        EventReplayService(db).replay_from_event("seg", first.event_id)
        assert slot.current_power == 90
        assert db.get(BattleSkillSlot, "rock").current_energy_cost == 2
        assert db.get(BattleSkillSlot, "scout").current_power == 90


def test_turn_end_order_and_permanent_growth(session_factory: sessionmaker[Session]) -> None:
    """先返场再按获得顺序逐项重复。三鼓作气按单次实付费用触发。"""
    with session_factory() as db:
        _seed_static_rules(db)
        db.flush()
        battle = Battle(
            battle_id="repeat", phase="preparation", turn_number=0,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        actor = _elf_state("repeat", "self", "elf_self", energy=10)
        target = _elf_state("repeat", "enemy", "elf_enemy", energy=10)
        db.add_all([battle, actor, target])
        for key in ("effect_burn", "effect_poison"):
            db.add(EffectDefinition(
                effect_id=key, effect_name=key, category="abnormal", polarity="negative",
                owner_scope="elf", target_scope="single_elf", attach_target_type="elf",
                display_group="abnormal", clear_on_switch=True, stack_rule="add_layers",
                formula_hooks_json=dumps_json(["end_turn_status_damage"]),
                resource_modifier_json=dumps_json(dict(
                    settlement_type="end_turn", damage_kind="status", percent_per_layer=0.01,
                    percent_of="target_max_hp", uses_type_effectiveness=False,
                    after_settlement=(
                        {"layer_change": "halve_floor"} if key == "effect_burn" else {}
                    ),
                )),
            ))
        skill = db.get(SkillDefinition, "skill_attack")
        skill.raw_description = returns.OVERLOAD
        skill.base_energy_cost = 4
        fast = "在场时，双方回合结束时的效果会额外触发1次。"
        stop = "在场时，双方回合结束时的效果不会触发。"

        def ability(side, text):
            db.get(ElfDefinition, "elf_" + side).forms_json = dumps_json({
                "ability": {"name": "测试", "description": text}
            })
            db.commit()

        ability("self", "每入场1次，永久获得双攻+30%。")
        ability("enemy", fast)
        service = BattleService(db)
        service.start_battle("repeat")

        def layers():
            return {e.effect_id: e.layers for e in db.scalars(
                select(BattleEffectInstance).where(BattleEffectInstance.is_active.is_(True))
            )}

        def cast():
            return service.create_event("repeat", BattleEventCreate(
                event_type="skill_use", turn_number=battle.turn_number, actor_side="self",
                actor_elf_id="elf_self", target_side="enemy", target_elf_id="elf_enemy",
                skill_id="skill_attack", skill_confirmed=True,
            ))

        def status(key, amount):
            service.create_event("repeat", BattleEventCreate(
                event_type="effect_apply", actor_side="self", actor_elf_id="elf_self",
                turn_number=battle.turn_number, payload_json=dumps_json({
                    "manual_effect_operations": [
                        dict(op_type="apply_effect", target="actor_side", effect_id=key,
                             layers=amount)
                    ]
                }),
            ))

        atk = "effect_trait_permanent_dual_attack"
        assert layers()[atk] == 3
        status("effect_burn", 8)
        assert layers()["effect_burn"] == 8
        cast()
        result = service.end_turn("repeat", EndTurnInput())
        assert not result.settlement_events and actor.current_hp_value == 500
        assert layers() == {atk: 9}
        assert len(loads_json(result.battle_event.payload_json, {})["scheduled_returns"]) == 2
        ability("self", "使用能耗为3的技能后，获得双攻和双防永久+20%。")
        ability("enemy", "")
        skill.raw_description = ""
        slot = db.scalar(select(BattleSkillSlot).where(BattleSkillSlot.skill_id == "skill_attack"))
        slot.current_energy_cost = 3
        actor.energy = 10
        db.commit()
        row = cast()
        assert actor.energy == 1
        assert layers()[atk] == 15 and layers()["effect_trait_permanent_dual_defense"] == 6
        assert loads_json(row.payload_json, {})["skill_runtime"]["unit_energy_cost"] == 3
        ability("self", fast)
        ability("enemy", fast)
        status("effect_burn", 8)
        status("effect_poison", 1)
        result = service.end_turn("repeat", EndTurnInput())
        events = result.settlement_events
        assert [e["effect_id"] for e in events] == ["effect_burn"] * 3 + ["effect_poison"] * 3
        assert [e["layers_before"] for e in events[:3]] == [8, 4, 2]
        assert layers()["effect_burn"] == 1
        ability("enemy", stop)
        assert len(service.end_turn("repeat", EndTurnInput()).settlement_events) == 2
        ability("self", "")
        assert not service.end_turn("repeat", EndTurnInput()).settlement_events
        EventReplayService(db).replay_from_event("repeat", row.event_id)
        assert layers()[atk] == 15 and "effect_burn" not in layers()


def test_skill_growth_requires_new_cute_layer_and_trait_is_protected(
    session_factory: sessionmaker[Session],
) -> None:
    """技能授予的永久增益可驱散，特性授予的永久增益不受影响。"""
    with session_factory() as db:
        _seed_static_rules(db)
        db.flush()
        battle = Battle(
            battle_id="cute", phase="preparation", turn_number=0,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        actor = _elf_state("cute", "self", "elf_self", energy=10)
        db.add_all([battle, actor, _elf_state("cute", "enemy", "elf_enemy", energy=10)])
        elf = db.get(ElfDefinition, "elf_self")
        elf.forms_json = dumps_json({
            "ability": {"name": "超级电池", "description": "每入场1次，获得双攻永久+40%。"},
        })
        db.add(EffectDefinition(
            effect_id="effect_cute_regression", effect_name="萌化", category="mark",
            polarity="negative", display_group="mark", owner_scope="elf",
            target_scope="single_elf", attach_target_type="elf",
            clear_on_switch=True, stack_rule="add_layers",
        ))
        db.add(ElfEvolutionChain(chain_id="c", chain_key="c", source=EVOLUTION_SOURCE))
        skill = db.get(SkillDefinition, "skill_attack")
        skill.skill_category = "status"
        skill.raw_description = "自己获得萌化：速度永久+130。"
        db.commit()
        service = BattleService(db)
        service.start_battle("cute")

        def cast():
            event = service.create_event("cute", BattleEventCreate(
                event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id="elf_self",
                skill_id="skill_attack", skill_confirmed=True,
            ))
            return loads_json(event.payload_json, {})["effect_operation_results"]

        def effects():
            return {e.effect_id: e.layers for e in db.scalars(select(BattleEffectInstance).where(
                BattleEffectInstance.is_active.is_(True),
            ))}

        assert cast()[0]["reason"] == "cute_stage_unknown"
        db.add(ElfEvolutionStage(chain_id="c", elf_id="elf_self", stage_index=3, stage_name="三"))
        db.commit()
        cast()
        assert effects()["effect_skill_permanent_speed"] == 13
        skill.raw_description = "自己获得萌化：全技能能耗永久-3。"
        skill.effect_operations_json = dumps_json([dict(
            effect_id="effect_cute_regression", op_type="apply_effect", target="actor_side",
        )])
        db.commit()
        cast()
        assert effects()["effect_cute_regression"] == 2
        assert cast()[0]["reason"] == "cute_already_initial"
        assert effects()["effect_skill_permanent_cost"] == 3
        assert db.get(EffectDefinition, "effect_skill_permanent_cost").can_be_stolen
        db.add(SkillDefinition(
            skill_id="feather", skill_name="飞羽", element_type="wing", skill_category="physical",
            raw_description="迅捷，驱散敌方1种增益。", base_energy_cost=0,
            effect_operations_json=dumps_json([
                dict(op_type="clear_effects", target="enemy_side", polarity="positive")
            ]),
        ))
        db.commit()
        feather = service.create_event("cute", BattleEventCreate(
            event_type="skill_use", turn_number=1, actor_side="enemy", actor_elf_id="elf_enemy",
            target_side="self", target_elf_id="elf_self", skill_id="feather", skill_confirmed=True,
        ))
        report = loads_json(feather.payload_json, {})["effect_operation_results"][0]
        assert report["reason"] == "confirm_dispelled_buff" and len(report["candidates"]) == 2
        service.switch_elf("cute", SwitchElfInput(side="self", elf_id="elf_self"))
        assert effects() == {
            "effect_trait_permanent_dual_attack": 8,
            "effect_skill_permanent_speed": 13, "effect_skill_permanent_cost": 3,
        }
        service.create_event("cute", BattleEventCreate(
            event_type="effect_dispel", turn_number=1, actor_side="enemy", actor_elf_id="elf_enemy",
            target_side="self", target_elf_id="elf_self", payload_json=dumps_json({
                "manual_effect_operations": [
                    dict(op_type="clear_effects", target="enemy_side", polarity="positive")
                ],
            }),
        ))
        assert effects() == {"effect_trait_permanent_dual_attack": 8}
        elf.forms_json = dumps_json({"ability": {"description": "可获得的萌化层数不受限制。"}})
        db.commit()
        for _ in range(3):
            cast()
        assert effects()["effect_cute_regression"] == 3
        elf.forms_json = dumps_json({"ability": {
            "description": "若自己在萌化状态下再获得萌化会解除萌化。"
        }})
        db.commit()
        cast()
        assert "effect_cute_regression" not in effects()
        assert effects()["effect_skill_permanent_cost"] == 9


@pytest.mark.parametrize("hits,reward", [(3, 10), (4, 20)])
def test_cute_power_growth_only_after_whole_skill_and_legacy_damage_hook_is_skipped(
    session_factory: sessionmaker[Session],
    hits: int,
    reward: int,
) -> None:
    """撒娇末段后新增萌化才奖励，旧 after_damage 不重复发放。"""
    from app.services.buff_service import CUTE_POWER

    with session_factory() as db:
        battle, _, cast, effects = _review_battle(db, "")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.skill_category = "magic"
        skill.raw_description = CUTE_POWER.replace("3连击", f"{hits}连击").replace(
            "+10", f"+{reward}",
        )
        skill.effect_operations_json = dumps_json([dict(
            op_type="apply_effect", timing="after_damage", target="actor_side",
            effect_id="effect_skill_permanent_power", layers=99,
        )])
        db.add(EffectDefinition(
            effect_id="effect_cute_regression", effect_name="萌化", category="mark",
            polarity="negative", display_group="mark", owner_scope="elf",
            target_scope="single_elf", attach_target_type="elf",
            clear_on_switch=True, stack_rule="add_layers",
        ))
        db.add(ElfEvolutionChain(chain_id="cute_power", chain_key="cute_power",
                                 source=EVOLUTION_SOURCE))
        db.add(ElfEvolutionStage(chain_id="cute_power", elf_id="elf_self",
                                 stage_index=3, stage_name="第三阶段"))
        db.commit()
        for index in range(1, hits):
            cast(hit_index=index, hit_count=hits)
        assert "effect_skill_permanent_power" not in effects()
        cast(hit_index=hits, hit_count=hits)
        assert effects()["effect_cute_regression"] == 1
        assert effects()["effect_skill_permanent_power"] == reward // 10
        definition = db.get(EffectDefinition, "effect_skill_permanent_power")
        assert definition.can_be_stolen and definition.can_be_transferred
        assert not definition.clear_on_switch
        assert EffectOperationExecutor(db).execute_for_damage_event(BattleEvent(
            battle_id=battle.battle_id, skill_id=skill.skill_id,
        )) == []
        cast()
        assert effects()["effect_skill_permanent_power"] == reward // 10 * 2
        cast()
        assert effects()["effect_skill_permanent_power"] == reward // 10 * 2


def test_traits_share_entry_exit_actual_damage_and_turn_end(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        battle = Battle(
            battle_id="traits", phase="preparation", turn_number=0,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        actor = _elf_state("traits", "self", "elf_self", energy=8)
        enemy = _elf_state("traits", "enemy", "elf_enemy", energy=1)
        session.add_all([battle, actor, enemy])
        session.add(EffectDefinition(
            effect_id="effect_starfall_mark", effect_name="星陨印记",
            category="mark", polarity="negative", display_group="mark", display_priority=1,
            owner_scope="side", target_scope="side", attach_target_type="side",
            stack_rule="add_layers",
        ))

        def ability(side, text):
            session.get(ElfDefinition, "elf_" + side).forms_json = dumps_json({
                "ability": {"name": "测试", "description": text}
            })
            session.commit()

        ability("self", "入场时偷取敌方场上所有精灵3能量。")
        service = BattleService(session)
        service.start_battle("traits")
        assert (actor.energy, enemy.energy) == (10, 0)
        actor.energy = 13
        ability("self", "离场时回复10能量。")
        service.switch_elf("traits", SwitchElfInput(side="self", elf_id="elf_self"))
        assert actor.energy == 13
        actor.energy = 3
        session.commit()
        service.switch_elf("traits", SwitchElfInput(side="self", elf_id="elf_self"))
        assert actor.energy == 10
        actor.current_hp_value = 300
        session.get(SkillDefinition, "skill_attack").element_type = "grass"
        ability("self", "使用草系技能后，回复10%生命。")
        ability("enemy", "每受到1次攻击伤害，敌方获得3层星陨印记。")
        result = DamageEventService(session).create_damage_event("traits", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
            per_hit_damage_value=10, hit_count=3, sync_observation=False,
        ))
        received = loads_json(result.battle_event.payload_json, {})["received_trait_results"]
        assert [item["layers_after"] for item in received] == [3, 6, 9]
        assert actor.current_hp_value == 350
        ability("self", "回合结束时，回复12%生命。")
        ability("enemy", "回合结束时，若自己的能量为0，则回复10能量。")
        service.end_turn("traits", EndTurnInput())
        assert (actor.current_hp_value, enemy.energy) == (410, 10)


def test_burst_is_auto_eligible_on_initial_first_turn_and_records_effect(
    session_factory: sessionmaker[Session],
) -> None:
    """初始首发首回合可触发迸发，并记录具体附加效果。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_burst_attack",
                    skill_name="burst attack",
                    element_type="normal",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=1,
                    priority_modifier=0,
                ),
                EffectDefinition(
                    effect_id="effect_electric_charge_mark",
                    effect_name="electric charge mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    skill_modifier_json=dumps_json(
                        {
                            "modifier_type": "burst_power_add",
                            "skill_category": "physical_or_magic",
                            "power_add_per_layer": 10,
                            "requires_burst": True,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_burst_record",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        self_state = _elf_state("battle_burst_record", "self", "elf_self", energy=10)
        self_state.last_switch_turn = 0
        enemy_state = _elf_state("battle_burst_record", "enemy", "elf_enemy", energy=10)
        session.add_all([self_state, enemy_state])
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_burst",
                battle_id="battle_burst_record",
                effect_id="effect_electric_charge_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=2,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        event = BattleService(session).create_event(
            "battle_burst_record",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_burst_attack",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        payload = loads_json(event.payload_json, {})
        assert payload["condition_flags"]["burst_active"] is True
        assert payload["burst_effects"][0]["effect_id"] == "effect_electric_charge_mark"
        assert payload["burst_effects"][0]["power_add"] == "20"
        burst_event = session.get(BattleEvent, payload["burst_trigger_event_id"])
        assert burst_event is not None
        burst_payload = loads_json(burst_event.payload_json, {})
        assert burst_payload["trigger_type"] == "burst"
        assert burst_payload["burst_effects"][0]["power_add"] == "20"
        skill = session.get(SkillDefinition, "skill_burst_attack")
        inheritance = BattleService(session)._burst_inheritance(
            "battle_burst_record", "self", "elf_self", skill, True, 2, [],
            step=burst_payload["burst_effects"],
        )
        assert inheritance["power_add"] == 20


@pytest.mark.parametrize("bypass", [False, True])
def test_charge_skill_pays_once_with_or_without_preparation(
    session_factory: sessionmaker[Session],
    bypass: bool,
) -> None:
    """正常蓄力在准备时扣费，免蓄力在直接释放时扣费。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_charge_attack",
                    skill_name="charge attack",
                    element_type="normal",
                    skill_category="physical",
                    base_power=60,
                    base_energy_cost=3,
                    priority_modifier=0,
                    damage_rule_json=dumps_json(
                        {
                            "manual_review": {
                                "future_hooks": [
                                    {
                                        "hook_type": "charge_turn_mechanic",
                                        "status": "reserved",
                                    }
                                ]
                            }
                        }
                    ),
                ),
                EffectDefinition(
                    effect_id="effect_charge_ready",
                    effect_name="charge ready",
                    category="action_modifier",
                    polarity="positive",
                    display_group="action_modifier",
                    display_priority=1,
                    owner_scope="elf",
                    target_scope="single_elf",
                    attach_target_type="elf",
                    stack_rule="refresh",
                    clear_on_switch=True,
                ),
                Battle(
                    battle_id="battle_charge_skill",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {"name": "洄游", "description": "每次进入蓄力状态，获得全技能能耗永久-2。"}
        })
        session.add(_elf_state("battle_charge_skill", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_charge_skill", "enemy", "elf_enemy", energy=10))
        if bypass:
            session.add(
                EffectDefinition(
                    effect_id="effect_next_charge_free",
                    effect_name="下次技能无需蓄力",
                    category="action_modifier",
                    polarity="positive",
                    display_group="action_modifier",
                    display_priority=1,
                    owner_scope="elf",
                    target_scope="single_elf",
                    attach_target_type="elf",
                    stack_rule="refresh",
                    clear_on_switch=True,
                )
            )
            session.flush()
            waiver = BattleEffectInstance(
                instance_id="bypass_once",
                battle_id="battle_charge_skill",
                effect_id="effect_next_charge_free",
                category="action_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=1,
                is_active=True,
                applied_turn=1,
            )
            session.add(waiver)
        session.commit()

        first = BattleService(session).create_event(
            "battle_charge_skill",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_charge_attack",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_charge_skill",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == 7
        first_payload = loads_json(first.payload_json, {})
        assert first_payload["skill_runtime"]["effective_energy_cost"] == 3
        charge = first_payload["skill_runtime"]["charge"]
        ready = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_charge_skill",
                BattleEffectInstance.effect_id == "effect_charge_ready",
                BattleEffectInstance.owner_elf_id == "elf_self",
                BattleEffectInstance.is_active.is_(True),
            )
        )
        if bypass:
            assert "charge_trait_results" not in first_payload["skill_runtime"]
            assert charge["phase"] == "charge_bypassed"
            assert charge["release_energy_cost_policy"] == "consume_now"
            session.refresh(waiver)
            assert not waiver.is_active and ready is None
            assert capture_event_use(session, first).charge.bypass
            return
        assert first_payload["skill_runtime"]["charge_trait_results"][0]["after"] == 1
        assert charge["phase"] == "charge_started"
        assert ready is not None
        assert ready.source_skill_id == "skill_charge_attack"

        second = BattleService(session).create_event(
            "battle_charge_skill",
            BattleEventCreate(
                turn_number=2,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_charge_attack",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        session.refresh(state)
        assert state.energy == 7
        second_payload = loads_json(second.payload_json, {})
        assert second_payload["skill_runtime"]["charge"]["phase"] == "charge_released"
        session.refresh(ready)
        assert ready.is_active is False


def test_dragon_bite_mark_triggers_dual_attack_buff_on_three_cost_skill(
    session_factory: sessionmaker[Session],
) -> None:
    """Dragon bite mark should grant dual attack layers when a 3-cost skill is used."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_cost_3_dragon",
                    skill_name="dragon trigger skill",
                    element_type="dragon",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=3,
                    priority_modifier=0,
                ),
                EffectDefinition(
                    effect_id="effect_dragon_bite_mark",
                    effect_name="dragon bite mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    special_rule_id="dragon_bite_mark",
                ),
                EffectDefinition(
                    effect_id="effect_dual_attack_up_layered",
                    effect_name="dual attack up",
                    category="stat_modifier",
                    polarity="positive",
                    display_group="stat_modifier",
                    display_priority=2,
                    owner_scope="elf",
                    target_scope="single_elf",
                    attach_target_type="elf",
                    stack_rule="add_layers",
                    stat_modifier_json=dumps_json(
                        {
                            "modifier_type": "stat_stage",
                            "modifiers": [
                                {
                                    "modifier_type": "stat_stage",
                                    "stat": "physical_attack",
                                    "value_type": "percent_add",
                                    "value_per_layer": 0.1,
                                },
                                {
                                    "modifier_type": "stat_stage",
                                    "stat": "magic_attack",
                                    "value_type": "percent_add",
                                    "value_per_layer": 0.1,
                                },
                            ],
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_dragon_mark",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_dragon_mark", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_dragon_mark", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_dragon",
                battle_id="battle_dragon_mark",
                effect_id="effect_dragon_bite_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=1,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        event = BattleService(session).create_event(
            "battle_dragon_mark",
            BattleEventCreate(
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="skill_cost_3_dragon",
                skill_confirmed=True,
                manual_override=True,
            ),
        )

        applied = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_dragon_mark",
                BattleEffectInstance.effect_id == "effect_dual_attack_up_layered",
                BattleEffectInstance.owner_side == "self",
                BattleEffectInstance.owner_elf_id == "elf_self",
                BattleEffectInstance.is_active.is_(True),
            )
        )
        assert applied is not None
        assert applied.layers == 3
        payload = loads_json(event.payload_json, {})
        assert any(
            item.get("effect_id") == "effect_dual_attack_up_layered"
            for item in payload["effect_operation_results"]
        )


def test_end_turn_resource_mark_gains_energy(
    session_factory: sessionmaker[Session],
) -> None:
    """End-turn resource marks should create energy gain events."""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                EffectDefinition(
                    effect_id="effect_photosynthesis_mark",
                    effect_name="photosynthesis mark",
                    category="mark",
                    polarity="positive",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    formula_hooks_json=dumps_json(["end_turn_resource_change"]),
                    resource_modifier_json=dumps_json(
                        {
                            "settlement_type": "end_turn",
                            "operation": "resource_change",
                            "resource_type": "energy",
                            "change_type": "gain",
                            "value_per_layer": 1,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_resource_mark",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=1,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_resource_mark", "self", "elf_self", energy=5))
        session.add(_elf_state("battle_resource_mark", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_photo",
                battle_id="battle_resource_mark",
                effect_id="effect_photosynthesis_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=2,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        battle = session.get(Battle, "battle_resource_mark")
        assert battle is not None
        summaries = TurnSettlementService(session).settle_end_turn(battle, 1)

        state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_resource_mark",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.energy == 7
        assert summaries[0]["resource_type"] == "energy"
        resource_event = session.scalar(
            select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_id == "battle_resource_mark"
            )
        )
        assert resource_event is not None
        assert resource_event.change_type == "gain"


def test_switch_in_resource_mark_loses_energy(
    session_factory: sessionmaker[Session],
) -> None:
    """入场资源印记应在切换上场时结算扣能。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                ElfDefinition(
                    elf_id="elf_bench",
                    elf_name="己方替补测试精灵",
                    avatar="",
                    element_types_json=dumps_json(["普通"]),
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                ),
                EffectDefinition(
                    effect_id="effect_spiritfall_mark",
                    effect_name="spiritfall mark",
                    category="mark",
                    polarity="negative",
                    display_group="mark",
                    display_priority=1,
                    owner_scope="side",
                    target_scope="side",
                    attach_target_type="side",
                    formula_hooks_json=dumps_json(["switch_in_resource_change"]),
                    resource_modifier_json=dumps_json(
                        {
                            "settlement_type": "switch_in",
                            "operation": "resource_change",
                            "resource_type": "energy",
                            "change_type": "lose",
                            "value_per_layer": 1,
                        }
                    ),
                ),
                Battle(
                    battle_id="battle_spiritfall_mark",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=2,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        active = _elf_state("battle_spiritfall_mark", "self", "elf_self", energy=10)
        bench = _elf_state("battle_spiritfall_mark", "self", "elf_bench", energy=6)
        bench.is_active_elf = False
        enemy = _elf_state("battle_spiritfall_mark", "enemy", "elf_enemy", energy=10)
        session.add_all([active, bench, enemy])
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_spiritfall",
                battle_id="battle_spiritfall_mark",
                effect_id="effect_spiritfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=2,
                is_active=True,
                applied_turn=1,
            )
        )
        session.commit()

        BattleService(session).switch_elf(
            "battle_spiritfall_mark",
            SwitchElfInput(side="self", elf_id="elf_bench", turn_number=2),
        )

        switched_in = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_spiritfall_mark",
                BattleElfState.side == "self",
                BattleElfState.elf_id == "elf_bench",
            )
        )
        assert switched_in is not None
        assert switched_in.energy == 4
        resource_event = session.scalar(
            select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_id == "battle_spiritfall_mark",
                ResourceChangeEvent.target_elf_id == "elf_bench",
            )
        )
        assert resource_event is not None
        assert resource_event.change_type == "lose"
        assert resource_event.value == 2


def test_return_to_field_switch_clears_switch_clear_effects(
    session_factory: sessionmaker[Session],
) -> None:
    """返场应按 from=to 的切换事件执行切换清除。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                EffectDefinition(
                    effect_id="effect_charge_ready",
                    effect_name="charge ready",
                    category="action_modifier",
                    polarity="positive",
                    display_group="action_modifier",
                    display_priority=1,
                    owner_scope="elf",
                    target_scope="single_elf",
                    attach_target_type="elf",
                    stack_rule="refresh",
                    clear_on_switch=True,
                ),
                Battle(
                    battle_id="battle_return_to_field",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=3,
                    self_active_elf_id="elf_self",
                    enemy_active_elf_id="elf_enemy",
                ),
            ]
        )
        session.flush()
        session.add(_elf_state("battle_return_to_field", "self", "elf_self", energy=10))
        session.add(_elf_state("battle_return_to_field", "enemy", "elf_enemy", energy=10))
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_charge_ready_return",
                battle_id="battle_return_to_field",
                effect_id="effect_charge_ready",
                category="action_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=1,
                is_active=True,
                applied_turn=2,
            )
        )
        session.commit()

        BattleService(session).switch_elf(
            "battle_return_to_field",
            SwitchElfInput(side="self", elf_id="elf_self", turn_number=3),
        )

        event = session.scalar(
            select(BattleEvent).where(
                BattleEvent.battle_id == "battle_return_to_field",
                BattleEvent.event_type == BattleEventType.SWITCH_ELF.value,
            )
        )
        assert event is not None
        payload = loads_json(event.payload_json, {})
        assert payload["from_elf_id"] == "elf_self"
        assert payload["to_elf_id"] == "elf_self"
        assert payload["switch_mode"] == "return_to_field"

        instance = session.get(BattleEffectInstance, "effect_instance_charge_ready_return")
        assert instance is not None
        assert instance.is_active is False


def test_runtime_form_change_preserves_build_and_updates_effective_damage_preview(
    session_factory: sessionmaker[Session],
) -> None:
    """退化/形态回退应保留原精灵身份和培养，只替换有效形态参与面板与本系计算。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.add_all(
            [
                ElfDefinition(
                    elf_id="elf_degenerated",
                    elf_name="退化形态",
                    avatar="",
                    element_types_json=dumps_json(["火"]),
                    base_hp_talent=50,
                    base_physical_attack_talent=80,
                    base_physical_defense_talent=60,
                    base_magic_attack_talent=70,
                    base_magic_defense_talent=65,
                    base_speed_talent=90,
                ),
                SkillDefinition(
                    skill_id="skill_fire",
                    skill_name="火系攻击",
                    element_type="火",
                    skill_category="physical",
                    base_power=40,
                    base_energy_cost=0,
                    priority_modifier=0,
                ),
                Battle(
                    battle_id="battle_runtime_form",
                    phase=BattlePhase.PREPARATION.value,
                ),
            ]
        )
        individual = {
            "hp": 10,
            "physical_attack": 7,
            "physical_defense": 0,
            "magic_attack": 0,
            "magic_defense": 0,
            "speed": 10,
        }
        session.add(
            PlayerElfBuild(
                build_id="build_runtime_form",
                elf_id="elf_self",
                nature_id="nature_test",
                individual_talent_distribution_json=dumps_json(individual),
                final_stats_json=dumps_json(
                    {
                        "hp": 400,
                        "physical_attack": 160,
                        "physical_defense": 120,
                        "magic_attack": 120,
                        "magic_defense": 120,
                        "speed": 150,
                    }
                ),
            )
        )
        session.flush()
        session.add(
            PlayerElfBuildSkill(
                build_id="build_runtime_form",
                slot_index=0,
                skill_id="skill_fire",
            )
        )
        session.commit()

        service = BattleService(session)
        service.setup_lineup(
            "battle_runtime_form",
            LineupInput(
                elves=[
                    {
                        "side": "self",
                        "elf_id": "elf_self",
                        "build_id": "build_runtime_form",
                        "is_active_elf": True,
                    },
                    {"side": "enemy", "elf_id": "elf_enemy", "is_active_elf": True},
                ]
            ),
        )
        battle = session.get(Battle, "battle_runtime_form")
        assert battle is not None
        battle.phase = BattlePhase.BATTLE.value
        battle.self_active_elf_id = "elf_self"
        battle.enemy_active_elf_id = "elf_enemy"
        self_state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_runtime_form",
                BattleElfState.side == "self",
            )
        )
        enemy_state = session.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == "battle_runtime_form",
                BattleElfState.side == "enemy",
            )
        )
        assert self_state is not None
        assert enemy_state is not None
        self_state.current_hp_percent = 50.0
        enemy_state.panel_stats_json = dumps_json(
            {
                "hp": 300,
                "physical_attack": 100,
                "physical_defense": 100,
                "magic_attack": 100,
                "magic_defense": 100,
                "speed": 100,
            }
        )
        enemy_state.current_hp_value = 300
        session.commit()

        state_out = service.change_runtime_form(
            "battle_runtime_form",
            self_state.state_id,
            RuntimeFormChangeInput(
                effective_elf_id="elf_degenerated",
                reason="test_degenerate",
            ),
        )

        session.refresh(self_state)
        panel = loads_json(self_state.panel_stats_json, {})
        assert self_state.elf_id == "elf_self"
        assert self_state.runtime_form_elf_id == "elf_degenerated"
        assert self_state.nature_id == "nature_test"
        assert loads_json(self_state.individual_talent_distribution_json, {}) == individual
        assert panel["hp"] == 306
        assert panel["physical_attack"] == 195
        assert self_state.current_hp_value == 153

        events = list(
            session.scalars(
                select(BattleEvent).where(BattleEvent.battle_id == "battle_runtime_form")
            ).all()
        )
        assert [event.event_type for event in events] == [
            BattleEventType.RUNTIME_FORM_CHANGE.value
        ]
        payload = loads_json(events[0].payload_json, {})
        assert payload["previous_effective_elf_id"] == "elf_self"
        assert payload["effective_elf_id"] == "elf_degenerated"

        self_out = next(item for item in state_out.elves if item["side"] == "self")
        assert self_out["effective_elf_id"] == "elf_degenerated"
        assert self_out["effective_form_source"] == "runtime_form"
        slot = next(item for item in state_out.skill_slots if item["skill_id"] == "skill_fire")
        assert slot["effective_elf_id"] == "elf_degenerated"
        assert slot["attacker_element_types"] == ["火"]
        assert slot["damage_preview"]["current_target"]["multipliers"]["stab"] == "1.25"

        replay = service.replay_from_event("battle_runtime_form", events[0].event_id)
        session.refresh(self_state)
        assert self_state.runtime_form_elf_id == "elf_degenerated"
        assert loads_json(self_state.panel_stats_json, {})["hp"] == 306
        assert "runtime_form_change" not in replay.runtime_unsupported_event_types


def test_self_build_change_preserves_resources_and_replays(
    session_factory: sessionmaker[Session],
) -> None:
    """修正只影响本场，伤害、速度和事件重放使用新的面板。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        battle = Battle(
            battle_id="adjust", phase="battle", turn_number=3,
            self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
        )
        own = _elf_state("adjust", "self", "elf_self", energy=3)
        enemy = _elf_state("adjust", "enemy", "elf_enemy", energy=7)
        own.current_hp_value = 250
        own.current_hp_percent = 50.0
        own.nature_id = "nature_test"
        own.individual_talent_distribution_json = dumps_json({"hp": 7})
        preset = PlayerElfBuild(
            build_id="saved", elf_id="elf_self", nature_id="nature_test",
            individual_talent_distribution_json=own.individual_talent_distribution_json,
            final_stats_json=own.panel_stats_json,
        )
        session.add_all([battle, own, enemy, preset, NatureDefinition(
            nature_id="fast", nature_name="加速", positive_stat="speed", positive_multiplier=1.2,
            negative_stat="magic_attack", negative_multiplier=0.9, neutral_multiplier=1.0,
        )])
        for state in (own, enemy):
            session.add(BattleSkillSlot(
                slot_id=state.side, battle_id="adjust", elf_id=state.elf_id, side=state.side,
                skill_id="skill_attack", slot_index=0, current_power=80,
            ))
        session.commit()
        service = BattleService(session)
        before = service.get_state(battle)
        payload = SelfBuildChangeInput(nature_id="fast", individual_talent_distribution={
            "hp": 10, "physical_attack": 8, "physical_defense": 0, "magic_attack": 0,
            "magic_defense": 0, "speed": 10,
        })
        after = service.change_self_build("adjust", own.state_id, payload)
        panel = loads_json(own.panel_stats_json)
        assert own.nature_id == "fast" and preset.nature_id == "nature_test"
        assert loads_json(preset.individual_talent_distribution_json) == {"hp": 7}
        assert loads_json(preset.final_stats_json)["hp"] == 500
        assert own.current_hp_percent == 50 and own.current_hp_value == round(panel["hp"] / 2)
        assert own.energy == 3 and enemy.energy == 7 and battle.turn_number == 3
        assert after.speed_preview["self"]["current_speed"] == panel["speed"] > 100
        for side in ("self", "enemy"):
            old = next(s for s in before.skill_slots if s["side"] == side)
            new = next(s for s in after.skill_slots if s["side"] == side)
            assert new["current_power"] == 80
            old_damage = old["damage_preview"]["current_target"]["damage_value"]
            new_damage = new["damage_preview"]["current_target"]["damage_value"]
            assert (new_damage > old_damage) if side == "self" else (new_damage < old_damage)

        service.change_self_build("adjust", own.state_id, payload)
        event = session.scalars(select(BattleEvent)).one()
        assert event.event_type == "self_build_change"
        assert event.snapshot_id == after.latest_snapshot_id
        assert loads_json(event.payload_json)["previous_nature_id"] == "nature_test"
        replay = service.replay_from_event("adjust", event.event_id)
        assert "self_build_change" not in replay.runtime_unsupported_event_types
        assert loads_json(own.panel_stats_json) == panel and own.nature_id == "fast"
        event.is_voided = True
        session.commit()
        service.replay_from_event("adjust", event.event_id)
        assert own.nature_id == "nature_test"
        assert loads_json(own.individual_talent_distribution_json) == {"hp": 7}
        assert loads_json(own.panel_stats_json)["hp"] == 500


def test_self_build_change_validates_target_and_preserves_bench_form(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        battle = Battle(battle_id="bench", phase="battle", turn_number=2)
        own = _elf_state("bench", "self", "elf_self", energy=9)
        enemy = _elf_state("bench", "enemy", "elf_enemy", energy=9)
        own.is_active_elf = False
        own.runtime_form_elf_id = "elf_enemy"
        own.runtime_form_reason = "test"
        session.add_all([battle, own, enemy])
        session.flush()
        session.get(ElfDefinition, "elf_enemy").base_speed_talent = 50
        session.commit()
        service = BattleService(session)
        payload = SelfBuildChangeInput(nature_id="nature_test", individual_talent_distribution={
            "hp": 0, "physical_attack": 0, "physical_defense": 0, "magic_attack": 0,
            "magic_defense": 0, "speed": 0,
        })
        with pytest.raises(ValueError, match="我方"):
            service.change_self_build("bench", enemy.state_id, payload)
        with pytest.raises(LookupError):
            service.change_self_build("bench", "unknown", payload)
        with pytest.raises(ValueError, match="性格"):
            service.change_self_build("bench", own.state_id, payload.model_copy(
                update={"nature_id": "unknown"}
            ))
        with pytest.raises(ValueError, match="六维"):
            service.change_self_build("bench", own.state_id, SelfBuildChangeInput(
                nature_id="nature_test", individual_talent_distribution={"speed": 10}
            ))
        service.change_self_build("bench", own.state_id, payload)
        assert own.runtime_form_elf_id == "elf_enemy" and own.runtime_form_reason == "test"
        assert loads_json(own.panel_stats_json)["speed"] == 115
        assert not own.is_active_elf and own.energy == 9
        event = session.scalars(select(BattleEvent)).one()
        service.replay_from_event("bench", event.event_id)
        assert own.runtime_form_elf_id == "elf_enemy" and own.runtime_form_reason == "test"
        battle.phase = "finished"
        session.commit()
        with pytest.raises(ValueError, match="进行中"):
            service.change_self_build("bench", own.state_id, payload)


def test_global_training_sync_is_scoped_to_source_build(
    session_factory: sessionmaker[Session],
) -> None:
    """同精灵不同配置、局内变形和其他对局不能串写。"""
    with session_factory() as session:
        _seed_static_rules(session)
        session.flush()
        session.get(ElfDefinition, "elf_enemy").base_speed_talent = 50
        builds = [
            PlayerElfBuild(
                build_id=key, build_name=key, elf_id=elf_id, nature_id="nature_test",
                individual_talent_distribution_json="{}", final_stats_json="{}",
                is_default=key == "first", notes="保留备注",
            )
            for key, elf_id in [
                ("first", "elf_self"), ("second", "elf_self"), ("wrong", "elf_enemy")
            ]
        ]
        session.add_all(builds)
        session.add_all([Battle(battle_id=k, phase="battle") for k in ("match", "other")])
        session.flush()
        slot = PlayerElfBuildSkill(build_id="first", slot_index=0, skill_id="skill_attack")
        own = _elf_state("match", "self", "elf_self", energy=9)
        own.source_build_id = "first"
        own.runtime_form_elf_id = "elf_enemy"
        other = _elf_state("other", "self", "elf_self", energy=9)
        other.source_build_id = "first"
        session.add_all([own, other, slot])
        session.commit()
        service = BattleService(session)
        data = {
            "hp": 10, "physical_attack": 10, "physical_defense": 0, "magic_attack": 0,
            "magic_defense": 0, "speed": 0,
        }
        sync = SelfBuildChangeInput(
            scope="global", build_id="first", nature_id="nature_test",
            individual_talent_distribution=data,
        )
        for key in (None, "second"):
            with pytest.raises(ValueError, match="配置"):
                service.change_self_build("match", own.state_id, sync.model_copy(
                    update={"build_id": key}
                ))
        assert not session.scalars(select(BattleEvent)).all()
        service.change_self_build("match", own.state_id, sync)
        assert loads_json(own.panel_stats_json)["speed"] == 115
        assert loads_json(builds[0].final_stats_json)["speed"] == 170
        assert loads_json(builds[0].individual_talent_distribution_json) == data
        assert builds[0].notes == "保留备注" and builds[0].is_default
        assert builds[0].build_name == "first" and slot.skill_id == "skill_attack"
        assert builds[1].individual_talent_distribution_json == "{}"
        assert loads_json(other.panel_stats_json)["speed"] == 100
        event = session.scalars(select(BattleEvent)).one()
        assert loads_json(event.payload_json)["build_id"] == "first"
        # 旧库没有开局来源，可明确指定同精灵的配置，不能写入别的精灵。
        own.source_build_id = None
        session.commit()
        with pytest.raises(ValueError, match="所属精灵"):
            service.change_self_build("match", own.state_id, sync.model_copy(
                update={"build_id": "wrong"}
            ))
        with pytest.raises(LookupError, match="不存在"):
            service.change_self_build("match", own.state_id, sync.model_copy(
                update={"build_id": "missing"}
            ))
        service.change_self_build("match", own.state_id, sync.model_copy(
            update={"build_id": "second"}
        ))
        assert loads_json(builds[1].individual_talent_distribution_json) == data
        assert session.scalars(select(BattleEvent)).one().event_id == event.event_id


def _review_battle(db: Session, ours: str, theirs: str = ""):
    _seed_static_rules(db)
    db.flush()
    battle = Battle(
        battle_id="review", phase="preparation", turn_number=0,
        self_active_elf_id="elf_self", enemy_active_elf_id="elf_enemy",
    )
    db.add(battle)
    for side, text in (("self", ours), ("enemy", theirs)):
        key = "elf_" + side
        db.get(ElfDefinition, key).forms_json = dumps_json({"ability": {"description": text}})
        db.add(_elf_state("review", side, key, energy=10))
    db.add(EffectDefinition(
        effect_id="effect_dual_attack_up_layered", effect_name="普通双攻", category="stat_modifier",
        polarity="positive", display_group="stat_modifier_layered", owner_scope="elf",
        target_scope="single_elf", attach_target_type="elf", clear_on_switch=True,
        stack_rule="add_layers",
    ))
    db.commit()
    service = BattleService(db)
    service.start_battle("review")

    def cast(**facts):
        event = service.create_event("review", BattleEventCreate(
            event_type="skill_use", turn_number=battle.turn_number, actor_side="self",
            actor_elf_id="elf_self", target_side="enemy", target_elf_id="elf_enemy",
            skill_id="skill_attack", skill_confirmed=True, payload_json=dumps_json(facts),
        ))
        return loads_json(event.payload_json, {})

    def effects(elf="elf_self"):
        return {r.effect_id: r.layers for r in db.scalars(select(BattleEffectInstance).where(
            BattleEffectInstance.is_active.is_(True), BattleEffectInstance.owner_side == "self",
            BattleEffectInstance.owner_elf_id == elf,
        ))}

    return battle, service, cast, effects


def test_review_water_history_and_hits(session_factory):
    with session_factory() as db:
        text = "己方精灵每使用1次水系技能，自己入场时获得全技能能耗-1，且能耗为0的技能威力+30%。"
        battle, service, cast, effects = _review_battle(db, text)
        skill = db.get(SkillDefinition, "skill_attack")
        skill.element_type, skill.base_energy_cost = "water", 2
        db.commit()
        cast()
        cast(skill_completion="interrupted")
        cast()
        assert not effects()
        for _ in range(2):
            service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
            assert effects() == {"effect_trait_entry_cost": 2}
        slot = next(s for s in service.get_state(battle).skill_slots if s["side"] == "self")
        assert slot["effective_energy_cost"] == 0
        result = cast()
        frozen = capture_current_entry(db, battle_id="review", side=Side.SELF).conditions
        assert [(r.element, r.count) for r in frozen.team_element_uses] == [("water", 2)]
        assert result["entry_damage_bonus"]["trait_power_percent"] == 30
        assert result["skill_runtime"]["unit_energy_cost"] == 0
        db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {"description": "自己每失去25%生命，连击数+2。"}
        })
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        for hp, hits in [(50, 5), (75, 3), (75.1, 1)]:
            actor.current_hp_percent = hp
            db.commit()
            assert cast()["skill_runtime"]["effective_hit_count"] == hits


def test_blizzard_replaces_before_ice_immunity_in_runtime(session_factory):
    with session_factory() as db:
        battle, service, cast, _ = _review_battle(
            db, "在场时，若天气为暴风雪，回合结束敌方不会获得冻结，而是获得3层星陨印记。",
        )
        for key in ("elf_self", "elf_enemy"):
            db.get(ElfDefinition, key).element_types_json = dumps_json(["ice"])
        for key, scope, category in [("weather_blizzard", "field", "weather"),
                                     ("effect_freeze", "elf", "abnormal"),
                                     ("effect_starfall_mark", "side", "mark")]:
            db.add(EffectDefinition(
                effect_id=key, effect_name=key, category=category, owner_scope=scope,
                target_scope=scope, attach_target_type=scope, polarity="negative",
                display_group=category, stack_rule="add_layers",
                formula_hooks_json=dumps_json(
                    ["end_turn_apply_effect"] if scope == "field" else []
                ),
                resource_modifier_json=dumps_json(dict(
                    settlement_type="end_turn", operation="apply_effect", effect_id="effect_freeze",
                    target="both_active_elves", layers=2,
                ) if scope == "field" else {}),
            ))
        skill = db.get(SkillDefinition, "skill_attack")
        skill.raw_description = "将天气改为暴风雪，持续8回合。"
        skill.skill_category = "status"
        db.commit()
        cast()
        service.end_turn("review", EndTurnInput())
        effects = service.get_state(battle).active_effects
        assert not any(e["effect_id"] == "effect_freeze" for e in effects)
        mark = next(e for e in effects if e["effect_id"] == "effect_starfall_mark")
        assert (mark["owner_side"], mark["owner_elf_id"], mark["layers"]) == ("enemy", None, 3)


def test_thunder_dream_and_discharge(session_factory):
    from app.models.static import TypeEffectivenessRule
    from app.schemas.effect import EffectApplyInput
    from app.services.effect_service import BattleEffectService
    from app.services.event_replay_service import EventReplayService

    with session_factory() as db:
        battle, service, cast, effects = _review_battle(db, "")
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        db.get(ElfDefinition, "elf_self").element_types_json = dumps_json(["电系"])
        db.get(ElfDefinition, "elf_enemy").element_types_json = dumps_json(["水"])
        db.add(TypeEffectivenessRule(
            attack_element_type="electric", defense_element_type="water", multiplier=2,
        ))
        skill = db.get(SkillDefinition, "skill_attack")
        skill.raw_description = "将天气改为雷鸣，持续8回合。"
        skill.skill_category, skill.base_energy_cost = "status", 0
        db.commit()
        cast()
        service.end_turn("review", EndTurnInput())
        assert not effects() and enemy.current_hp_value == 500
        assert any(e["effect_id"] == "effect_induction" and e["layers"] == 1
                   for e in service.get_state(battle).active_effects)
        skill.raw_description, skill.skill_category = "造成物伤，敌方获得1层引电。", "physical"
        db.commit()
        cast()
        assert enemy.current_hp_value == 250
        assert not any(e["effect_id"] == "effect_induction"
                       for e in service.get_state(battle).active_effects)
        skill.raw_description, skill.skill_category = "将天气改为霞光梦境，持续8回合。", "status"
        db.commit()
        cast()
        assert service.get_state(battle).speed_preview["slower_first"]
        first = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_start"))
        EventReplayService(db).replay_from_event("review", first.event_id)
        assert enemy.current_hp_value == 250
        assert service.get_state(battle).speed_preview["slower_first"]
        manual = BattleEffectService(db)
        payload = EffectApplyInput(
            battle_id="review", effect_id="effect_induction", owner_scope="elf",
            owner_side="enemy", owner_elf_id="elf_enemy", layers=3,
        )
        with pytest.raises(ValueError, match="电系免疫"):
            manual.apply_effect(payload.model_copy(update={
                "owner_side": "self", "owner_elf_id": "elf_self",
            }))
        enemy.panel_stats_json, enemy.current_hp_value, enemy.current_hp_percent = "{}", None, 100
        db.commit()
        cleared = manual.apply_effect(payload)
        assert enemy.current_hp_percent == 50 and not cleared.is_active
        assert cleared.layers == 0


def test_weather_current_description_overrides_old_operations_and_replays(session_factory):
    from app.services.event_replay_service import EventReplayService

    with session_factory() as db:
        battle, service, cast, _ = _review_battle(db, "")
        for key, name in [("weather_rain", "雨天"), ("weather_sandstorm", "沙暴")]:
            db.add(EffectDefinition(
                effect_id=key, effect_name=name, category="weather", owner_scope="field",
                target_scope="field", attach_target_type="field", polarity="neutral",
                display_group="weather", stack_rule="replace", conflict_group="weather",
                clear_by_weather_replace=True, default_duration_turns=7,
            ))
        skill = db.get(SkillDefinition, "skill_attack")
        skill.raw_description = "将天气改为雨天，持续8回合。"
        skill.skill_category = "status"
        skill.effect_operations_json = dumps_json([dict(
            op_type="change_weather", effect_id="weather_sandstorm", target="field",
            layers=1, remaining_turns=7,
        )])
        db.commit()
        cast(skill_completion="interrupted")
        assert not service.get_state(battle).active_effects


        cast()
        cast()
        row = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "skill_use"))
        EventReplayService(db).replay_from_event("review", row.event_id)
        effects = service.get_state(battle).active_effects
        assert [(e["effect_id"], e["remaining_turns"]) for e in effects] == [("weather_rain", 8)]
        for remaining, text in [(7, "在场时，双方回合结束时的效果不会触发。"),
                                (6, "在场时，双方回合结束时的效果会额外触发1次。")]:
            db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
                "ability": {"description": text}
            })
            db.commit()
            service.end_turn("review", EndTurnInput())
            EventReplayService(db).replay_from_event("review", row.event_id)
            assert service.get_state(battle).active_effects[0]["remaining_turns"] == remaining
        for _ in range(6):
            service.end_turn("review", EndTurnInput())
        EventReplayService(db).replay_from_event("review", row.event_id)
        assert not service.get_state(battle).active_effects


@pytest.mark.parametrize(
    ("self_ability", "enemy_ability", "expected_repeat_count"),
    [
        ("", "", 1),
        ("在场时，双方回合结束时的效果不会触发。", "", 0),
        ("在场时，双方回合结束时的效果会额外触发1次。", "", 2),
        ("在场时，双方回合结束时的效果会额外触发1次。",
         "在场时，双方回合结束时的效果会额外触发1次。", 3),
        ("在场时，双方回合结束时的效果会额外触发1次。",
         "在场时，双方回合结束时的效果不会触发。", 1),
    ],
)
@pytest.mark.parametrize("initial_duration", [1, 8])
def test_weather_duration_ticks_once_per_real_turn_for_all_end_turn_policies(
    session_factory, self_ability, enemy_ability, expected_repeat_count, initial_duration,
):
    """陨落和双向光速只改回合末结算次数，不影响天气时长。"""
    from app.schemas.effect import EffectApplyInput
    from app.services.effect_service import BattleEffectService
    from app.services.event_replay_service import EventReplayService

    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, self_ability, enemy_ability)
        db.add(EffectDefinition(
            effect_id="weather_rain", effect_name="雨天", category="weather",
            owner_scope="field", target_scope="field", attach_target_type="field",
            polarity="neutral", display_group="weather", stack_rule="replace",
            conflict_group="weather", conflict_policy="replace_old",
            clear_by_weather_replace=True, default_duration_turns=initial_duration,
        ))
        db.flush()
        weather_service = BattleEffectService(db)
        weather_service.apply_effect(EffectApplyInput(
            battle_id=battle.battle_id, effect_id="weather_rain", owner_scope="field",
            turn_number=battle.turn_number, remaining_turns=initial_duration,
            notes="天气时长回归样例",
        ))
        weather = db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == battle.battle_id,
            BattleEffectInstance.effect_id == "weather_rain",
            BattleEffectInstance.is_active.is_(True),
        ))
        assert weather is not None and weather.remaining_turns == initial_duration

        service.end_turn(battle.battle_id, EndTurnInput())
        db.refresh(weather)
        expected_remaining = max(0, initial_duration - 1)
        assert weather.is_active is (expected_remaining > 0)
        assert weather.remaining_turns == expected_remaining
        end = db.scalar(select(BattleEvent).where(
            BattleEvent.battle_id == battle.battle_id,
            BattleEvent.event_type == "turn_end",
        ))
        assert end is not None
        payload = loads_json(end.payload_json, {})
        assert payload["end_turn_policy"]["count"] == expected_repeat_count
        assert payload["weather_ticks"] == [dict(
            effect_id="weather_rain", duration_before=initial_duration,
            duration_after=expected_remaining,
        )]

        first = db.scalar(select(BattleEvent).where(
            BattleEvent.battle_id == battle.battle_id,
            BattleEvent.event_type == "turn_start",
        ))
        assert first is not None
        EventReplayService(db).replay_from_event(battle.battle_id, first.event_id)
        replayed_weather = db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == battle.battle_id,
            BattleEffectInstance.effect_id == "weather_rain",
        ))
        assert replayed_weather is not None
        assert replayed_weather.is_active is (expected_remaining > 0)
        assert replayed_weather.remaining_turns == expected_remaining


def test_history_resources_initialized_once_and_replayed(session_factory):
    from app.services.event_replay_service import EventReplayService

    with session_factory() as db:
        battle, service, cast, effects = _review_battle(
            db, "初始能量为0，入场前己方精灵每放1次火系技能，回复3能量。",
            "初始生命为10%，入场前己方精灵每使用1次草系技能，回复30%生命。",
        )
        ours = db.get(BattleElfState, "state_review_self_elf_self")
        theirs = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        assert ours.energy == 0 and theirs.current_hp_value == 50
        skill = db.get(SkillDefinition, "skill_attack")
        skill.element_type, skill.base_energy_cost = "火系", 0
        db.commit()
        cast()
        for expected in [3, 6, 9, 10]:
            service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
            assert ours.energy == expected
        start = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_start"))
        EventReplayService(db).replay_from_event(battle.battle_id, start.event_id)
        assert ours.energy == 10 and theirs.current_hp_value == 50
        db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {
                "description": "己方精灵每使用1次火系技能，自己入场时获得全技能威力+10和物防+5%"
            }
        })
        db.commit()
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
        assert effects() == {"effect_trait_power": 1, "effect_trait_armor_five": 1}


def test_review_mana_and_entry(session_factory):
    ransom = RANSOM
    fake = "自己力竭时，少损失1点魔力。"
    king = "力竭时扣除4魔力。"
    wing = EXTRA_LOSS
    assert [defeat_loss(v, ransom, hostile=True, direct=True).amount
            for v in (fake, wing, king)] == [1, 3, 4]
    assert defeat_loss(fake).amount == 0
    assert defeat_loss(wing, hostile=True).amount == 2
    assert defeat_loss("", ransom, hostile=True).amount == 1
    with session_factory() as db:
        battle, service, _, effects = _review_battle(db, ransom, wing)
        for _ in range(2):
            DamageEventService(db).create_damage_event("review", DamageEventCreate(
                attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
                defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
                damage_display_type=DamageDisplayType.SINGLE_DAMAGE, damage_value=500,
                sync_observation=False, new_action=True,
            ))
        assert service.get_state(battle).mana == {"self": 4, "enemy": 1}
        db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {"description": "入场时，若敌方魔力值为1，自己获得双防+100%。"}
        })
        db.commit()
        for _ in range(2):
            service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
            assert effects() == {"effect_trait_dual_defense": 10}
        row = service.create_event("review", BattleEventCreate(
            event_type="mana_set", turn_number=1, target_side="enemy",
            payload_json=dumps_json({"mana": 3}),
        ))
        assert service.get_state(battle).mana["enemy"] == 3
        facts = capture_current_entry(db, battle_id="review", side=Side.SELF).conditions
        assert (facts.actor_entry_mana, facts.opponent_entry_mana) == (4, 1)
        assert effects() == {"effect_trait_dual_defense": 10}
        row.is_voided = True
        db.commit()
        assert service.get_state(battle).mana["enemy"] == 1


@pytest.mark.parametrize(("victim", "amount", "modifiers"), [
    ("自己力竭时，少损失1点魔力。", 1, (1, -1, 1)),
    ("对本精灵的技能，若其他翼系精灵携带相同技能，则获得迅捷。" + EXTRA_LOSS,
     3, (1, 1, 1)),
    ("棋契陛下大幅提升种族资质，力竭时扣除4魔力。", 4, (4, 0, 0)),
])
def test_mana_direct_defeat_replay(session_factory, victim, amount, modifiers):
    """最后一段实测归零优先于旧面板。改形态、重放和作废都不能重算旧特性。"""
    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, RANSOM, victim)
        event = DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type=DamageDisplayType.SINGLE_DAMAGE, damage_value=2,
            hp_percent_after=0, sync_observation=False,
        )).battle_event
        item, = loads_json(event.payload_json)["mana_losses"]
        assert item["direct"] and item["hostile"] and item["amount"] == amount
        assert (item["base"], item["victim_modifier"], item["attacker_modifier"]) == modifiers
        db.get(ElfDefinition, "elf_enemy").forms_json = "{}"
        db.commit()
        service.replay_from_event("review", event.event_id)
        assert service.get_state(battle).mana == {"self": 4, "enemy": 4 - amount}
        assert db.get(BattleElfState, "state_review_enemy_elf_enemy").is_defeated
        db.get(BattleEvent, event.event_id).is_voided = True
        db.commit()
        service.replay_from_event("review", event.event_id)
        assert service.get_state(battle).mana["enemy"] == 4
        assert not db.get(BattleElfState, "state_review_enemy_elf_enemy").is_defeated


@pytest.mark.parametrize(("effect", "victim", "source", "percent_only", "amount"), [
    ("effect_poison", "", "self", False, 1),
    ("effect_burn", RANSOM, "self", True, 2),
    ("effect_poison", EXTRA_LOSS, "self", False, 2),
    ("effect_burn", EXTRA_LOSS, "enemy", False, 1),
    ("effect_poison", RANSOM, None, True, 1),
])
def test_mana_end_turn_source(session_factory, effect, victim, source, percent_only, amount):
    """重放后仍按异常施加方归属，计算伤害用的默认对手不能冒充施加者。"""
    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, RANSOM, victim)
        db.add(EffectDefinition(
            effect_id=effect, effect_name=effect, category="abnormal", polarity="negative",
            owner_scope="elf", target_scope="single_elf", attach_target_type="elf",
            display_group="abnormal", clear_on_switch=True, stack_rule="add_layers",
            formula_hooks_json=dumps_json(["end_turn_status_damage"]),
            resource_modifier_json=dumps_json(dict(
                settlement_type="end_turn", damage_kind="status", percent_per_layer=0.1,
                percent_of="target_max_hp", uses_type_effectiveness=False,
            )),
        ))
        if percent_only:
            db.get(BattleElfState, "state_review_enemy_elf_enemy").panel_stats_json = "{}"
        db.commit()
        applied = service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side=source,
            actor_elf_id="elf_" + source if source else None,
            target_side="enemy", target_elf_id="elf_enemy",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="enemy", effect_id=effect, layers=10),
            ]}),
        ))
        service.replay_from_event("review", applied.event_id)
        instance = db.scalars(select(BattleEffectInstance)).one()
        assert instance.source_side == source
        service.end_turn("review", EndTurnInput())
        assert service.get_state(battle).mana["enemy"] == 4 - amount
        event = db.scalars(select(BattleEvent).where(
            BattleEvent.payload_json.contains('"mana_losses"'),
        )).one()
        details = loads_json(event.payload_json)
        assert details["status_percent_per_layer"] == "0.1"
        item, = details["mana_losses"]
        assert item["hostile"] == (source == "self")
        assert not item["direct"] and item["attacker_modifier"] == 0
        service.replay_from_event("review", event.event_id)
        assert db.get(BattleElfState, "state_review_enemy_elf_enemy").is_defeated
        assert service.get_state(battle).mana["enemy"] == 4 - amount


def test_review_interrupt_and_cooldown(session_factory):
    with session_factory() as db:
        battle, service, cast, effects = _review_battle(
            db, "打断敌方时，自己获得双攻+30%，被打断的技能进入2回合冷却。"
        )
        db.get(SkillDefinition, "skill_attack").effect_operations_json = dumps_json([
            dict(op_type="interrupt_action", target="responded_skill",
                 condition="response_status_success")
        ])
        db.add(SkillDefinition(
            skill_id="blocked", skill_name="被打断", element_type="水", skill_category="status",
            base_energy_cost=1, priority_modifier=0,
        ))
        db.commit()
        cast(responded_skill_id="blocked", condition_flags={"response_status_success": True})
        assert effects() == {"effect_dual_attack_up_layered": 3}
        for expected in (2, 2, 1, 0):
            slots = service.get_state(battle).skill_slots
            slot = next(s for s in slots if s["skill_id"] == "blocked")
            assert (slot.get("cooldown_remaining") or 0) == expected
            service.end_turn("review", EndTurnInput())


def test_review_drain_and_overheal(session_factory):
    with session_factory() as db:
        _, service, _, effects = _review_battle(
            db, "入场时获得50%吸血，每过量回复5%生命转化为10%物攻。"
        )
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
            per_hit_damage_value=31, hit_count=2, sync_observation=False,
        ))
        assert effects()["effect_trait_overheal"] == 30
        assert effects()["effect_trait_physical_attack"] == 1
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
        assert effects() == {"effect_trait_lifesteal": 50}


def test_review_transfer_and_growth(session_factory):
    with session_factory() as db:
        _, service, cast, effects = _review_battle(
            db, "使用能耗为3的技能时，获得双攻和双防+20%。", "获得增益时，额外获得层数+2。"
        )
        skill = db.get(SkillDefinition, "skill_attack")
        skill.base_energy_cost = 3
        skill.effect_operations_json = dumps_json([
            dict(op_type="apply_effect", target="actor_side",
                 effect_id="effect_dual_attack_up_layered", layers=2)
        ])
        db.commit()
        cast()
        assert effects()["effect_trait_dual_defense"] == 2
        db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {"description": "离场后，自己的增益和减益会被更换入场的精灵继承。"}
        })
        bench = _elf_state("review", "self", "elf_enemy", energy=10)
        bench.is_active_elf = False
        db.add(bench)
        from app.services.buff_service import ensure_buff_definitions
        key = "effect_skill_permanent_speed"
        ensure_buff_definitions(db, [{"effect_id": key}])
        db.commit()
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="actor_side", effect_id=key, layers=13),
            ]}),
        ))
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_enemy"))
        assert effects() == {}
        assert effects("elf_enemy") == {"effect_dual_attack_up_layered": 4, key: 15}


def test_review_effective_speed_and_transfer(session_factory):
    from app.models.static import TypeEffectivenessRule
    from app.services.buff_service import ensure_buff_definitions
    from app.services.modifier_transfer import MIRROR, SWAP

    with session_factory() as db:
        text = "造成克制伤害后，获得攻防速+20%，并回复2能量。"
        battle, service, cast, effects = _review_battle(db, text, MIRROR)
        db.add(TypeEffectivenessRule(
            attack_element_type="火", defense_element_type="草", multiplier=2.0,
        ))
        db.get(ElfDefinition, "elf_enemy").element_types_json = dumps_json(["草"])
        skill = db.get(SkillDefinition, "skill_attack")
        skill.element_type = "火"
        key = "effect_skill_permanent_speed"
        ensure_buff_definitions(db, [{"effect_id": key}])
        db.commit()

        def hit():
            DamageEventService(db).create_damage_event("review", DamageEventCreate(
                attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
                defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
                damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
                per_hit_damage_value=10, hit_count=1, sync_observation=False,
            ))

        hit()
        assert effects()["effect_trait_speed_percent"] == 1
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="actor_side", effect_id=key, layers=1),
            ]}),
        ))
        hit()
        preview = service.get_state(battle).speed_preview
        assert preview["self"]["current_speed"] == 156
        assert preview["active_enemy"]["speed_modifier"] == 10
        assert effects()["effect_trait_physical_defense"] == 4
        db.get(ElfDefinition, "elf_enemy").forms_json = "{}"
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="enemy_side", effect_id=key, layers=2),
            ]}),
        ))
        skill.raw_description = SWAP
        skill.effect_operations_json = dumps_json([
            dict(op_type="apply_effect", target="actor_side", effect_id=key, layers=99),
        ])
        db.commit()
        cast()
        assert effects()[key] == 3
        assert service.get_state(battle).speed_preview["active_enemy"]["speed_modifier"] == 10
        assert effects()["effect_trait_speed_percent"] == 2


def test_review_attack_cost_and_target_snapshot(session_factory):
    with session_factory() as db:
        text = "携带的能耗为1的技能，威力+50%。"
        battle, service, cast, _ = _review_battle(db, text)
        skill = db.get(SkillDefinition, "skill_attack")
        skill.base_energy_cost = 1
        db.add(EffectDefinition(
            effect_id="effect_poison", effect_name="中毒", category="abnormal",
            polarity="negative", owner_scope="elf", target_scope="single_elf",
            attach_target_type="elf", display_group="abnormal", clear_on_switch=True,
            stack_rule="add_layers",
        ))
        bench = _elf_state("review", "enemy", "elf_self", energy=10)
        bench.is_active_elf = False
        db.add(bench)
        db.commit()

        def change_trait(description):
            db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
                "ability": {"description": description}
            })
            db.commit()

        def slot():
            return next(s for s in service.get_state(battle).skill_slots
                        if s["side"] == "self" and s["skill_id"] == "skill_attack")

        result = cast()
        assert result["entry_damage_bonus"]["trait_power_percent"] == 50
        assert slot()["damage_preview"]["current_target"]["multipliers"]["power"] == "1.5"
        change_trait("使用能耗小于等于1的技能时，敌方获得4层中毒。")
        cast(skill_completion="interrupted")
        cast()
        change_trait("敌方每有1层中毒效果，自己获得连击数+1。")
        assert cast()["skill_runtime"]["effective_hit_count"] == 5
        targets = slot()["damage_preview"]["targets"]
        assert {t["elf_id"]: t["hit_count"] for t in targets} == {"elf_enemy": 5, "elf_self": 1}
        change_trait("敌方精灵离场后，更换入场的精灵获得5层中毒。")
        switch = SwitchElfInput(side="enemy", elf_id="elf_enemy")
        service.switch_elf("review", switch)
        change_trait("敌方每有1层中毒效果，自己获得连击数+1。")
        assert slot()["trait_hit_delta"] == 5
        change_trait("敌方精灵离场后，更换入场的精灵获得5层中毒。")
        db.get(ElfDefinition, "elf_enemy").element_types_json = dumps_json(["草", "毒"])
        db.commit()
        service.switch_elf("review", switch)
        change_trait("敌方每有1层中毒效果，自己获得连击数+1。")
        assert slot()["trait_hit_delta"] == 0


def test_wing_response_replaces_legacy_clear_and_keeps_buffs(session_factory):
    from app.services.modifier_transfer import WING

    with session_factory() as db:
        _, service, cast, _ = _review_battle(db, "")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.raw_description = WING
        skill.effect_operations_json = dumps_json([
            dict(op_type="clear_effects", target="enemy_side", categories=["mark"]),
        ])
        db.add(EffectDefinition(
            effect_id="effect_starfall_mark", effect_name="星陨印记", category="mark",
            polarity="negative", owner_scope="side", target_scope="enemy_side",
            attach_target_type="side", display_group="mark", stack_rule="add_layers",
        ))
        db.commit()
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="enemy_side",
                     effect_id="effect_starfall_mark", layers=3),
                dict(op_type="apply_effect", target="enemy_side",
                     effect_id="effect_dual_attack_up_layered", layers=2),
            ]}),
        ))
        assert cast()["effect_operation_results"][0]["reason"] == "confirm_wing_response"
        cast(condition_flags={"response_status_success": True})
        assert {(e.owner_side, e.effect_id): e.layers for e in db.scalars(
            select(BattleEffectInstance).where(BattleEffectInstance.is_active.is_(True))
        )} == {("self", "effect_starfall_mark"): 3, ("enemy", "effect_dual_attack_up_layered"): 2}


def test_resonance_healing_and_limit(session_factory):
    from app.schemas.resonance import ResonanceInput
    from app.services.resonance_service import activate

    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, "")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value, actor.current_hp_percent = 100, 20
        data = ResonanceInput(side="self", elf_id="elf_self", turn_number=1,
                              magic="heal", activate=True)
        result = activate(service, "review", data)
        assert actor.current_hp_value == 175
        assert result.resonance["self"]["remaining"] == 0
        with pytest.raises(ValueError, match="已用完"):
            activate(service, "review", data)
        for hp in (250, 325, 400, 400):
            service.end_turn("review", EndTurnInput())
            assert actor.current_hp_value == hp
        assert service.get_state(battle).resonance["self"]["ticks"] == 0
        enemy = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        enemy.current_hp_value, enemy.current_hp_percent = None, 10
        activate(service, "review", data.model_copy(update={
            "side": "enemy", "elf_id": "elf_enemy", "turn_number": 5,
        }))
        service.switch_elf("review", SwitchElfInput(side="enemy", elf_id="elf_enemy"))
        service.end_turn("review", EndTurnInput())
        assert enemy.current_hp_percent == 25 and enemy.current_hp_value is None


def test_wish_action_and_damage_are_one_use(session_factory):
    from app.schemas.resonance import ResonanceInput
    from app.services.resonance_service import activate

    with session_factory() as db:
        battle, service, cast, _ = _review_battle(db, "")
        service._create_battle_skill_slots("review", "self", "elf_self", ["skill_attack"])
        state = activate(service, "review", ResonanceInput(
            side="self", elf_id="elf_self", magic="wish", bloodline="火", turn_number=1,
        ))
        slot = state.resonance["self"]["wish"]
        assert slot["skill_category"] == "physical"
        target = slot["damage_preview"]["current_target"]
        assert target["wish_response_percent"] > 0
        assert target["damage_layers"]["power"]["response"] == "1"
        assert target["wish_response_layers"]["power"]["response"] == "2.5"
        response = target["wish_response_layers"]["settlement"]
        assert response["total"] == target["wish_response_damage"]
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        panel = loads_json(actor.panel_stats_json, {})
        actor.panel_stats_json = dumps_json(dict(panel, magic_attack=120))
        db.commit()
        assert service.get_state(battle).resonance["self"]["wish"]["skill_category"] == "magic"
        skill = slot["skill_id"]
        data = BattleEventCreate(
            event_type="skill_use", actor_side="self", actor_elf_id="elf_self", turn_number=1,
            skill_id=skill, skill_confirmed=True, target_side="enemy", target_elf_id="elf_enemy",
        )
        service.create_event("review", data)
        assert actor.energy == 8
        hit = DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id=skill, skill_confirmed=True,
            damage_display_type=DamageDisplayType.SINGLE_DAMAGE, damage_value=40,
            response_status_success=True, sync_observation=False,
        ))
        ctx = loads_json(hit.damage_event.formula_context_json, {})
        assert ctx["skill_category"] == "magic" and float(ctx["response_multiplier"]) == 2.5
        assert actor.energy == 8
        assert service.get_state(battle).resonance["self"]["remaining"] == 1
        with pytest.raises(ValueError, match="占用本回合行动"):
            cast()
        db.rollback()
        service.end_turn("review", EndTurnInput())
        service.create_event("review", data.model_copy(update={"turn_number": 2}))
        assert service.get_state(battle).resonance["self"]["remaining"] == 0
        assert list(db.scalars(select(BattleSkillSlot.skill_id))) == ["skill_attack"]
        with pytest.raises(ValueError, match="已用完"):
            service.create_event("review", data.model_copy(update={"turn_number": 2}))


def test_late_team_wish_initializes_bench_and_counts_standalone_damage(session_factory):
    from app.schemas.resonance import ResonanceInput
    from app.services.resonance_service import activate

    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, "")
        bench = _elf_state("review", "self", "elf_enemy", energy=10)
        bench.is_active_elf, bench.bloodline = False, "水"
        db.add(bench)
        db.commit()
        state = activate(service, "review", ResonanceInput(
            side="self", elf_id="elf_self", magic="wish", bloodline="火", turn_number=1,
        ))
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id=state.resonance["self"]["wish"]["skill_id"],
            skill_confirmed=True, damage_display_type=DamageDisplayType.SINGLE_DAMAGE,
            damage_value=40, response_status_success=False, sync_observation=False,
        ))
        service.end_turn("review", EndTurnInput())
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_enemy"))
        config = service.get_state(battle).resonance["self"]
        assert config["remaining"] == 1
        assert config["wish"]["skill_name"] == "水系愿力冲击"
        assert config["wish"]["damage_preview"]["current_target"]["wish_response_percent"] > 0


def test_wish_respects_current_buffs_and_requires_element(session_factory):
    from app.schemas.resonance import ResonanceInput
    from app.services.resonance_service import activate

    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, "")
        for side, line in (("enemy", "首领"), ("self", "火")):
            state = activate(service, "review", ResonanceInput(
                side=side, elf_id="elf_" + side, magic="wish", bloodline=line, turn_number=1,
            ))
        assert "wish" not in state.resonance["enemy"]
        assert state.resonance["self"]["wish"]["skill_category"] == "physical"
        buff = db.get(EffectDefinition, "effect_dual_attack_up_layered")
        buff.stat_modifier_json = dumps_json({
            "modifier_type": "stat_stage", "stat": "magic_attack",
            "value_type": "percent_add", "value": 0.2,
        })
        db.commit()
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="actor_side",
                     effect_id=buff.effect_id, layers=1)
            ]}),
        ))
        wish = service.get_state(battle).resonance["self"]["wish"]
        assert wish["skill_category"] == "magic"
        with pytest.raises(ValueError, match="血脉"):
            service.create_event("review", BattleEventCreate(
                event_type="skill_use", turn_number=1, actor_side="enemy", actor_elf_id="elf_enemy",
                skill_id=wish["skill_id"], skill_confirmed=True,
            ))


def test_leader_regression_keeps_trait_and_independent_wish(session_factory):
    from app.core.evolution import EVOLUTION_SOURCE
    from app.models.static import ElfEvolutionChain, ElfEvolutionStage
    from app.schemas.resonance import ResonanceInput
    from app.services.entry_service import current_ability
    from app.services.resonance_service import activate
    from app.services.trait_service import super_effective

    with session_factory() as db:
        battle, service, cast, _ = _review_battle(db, "")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.nature_id = "nature_test"
        actor.individual_talent_distribution_json = dumps_json({
            k: 0 for k in loads_json(actor.panel_stats_json, {})
        })
        db.add(ElfEvolutionChain(chain_id="test", chain_key="test", source=EVOLUTION_SOURCE))
        db.flush()
        db.add_all([
            ElfEvolutionStage(chain_id="test", elf_id="elf_self", stage_name="迪莫", stage_index=1),
            ElfEvolutionStage(chain_id="test", elf_id="elf_enemy", stage_name="圣光迪莫",
                              evolves_from_elf_id="elf_self", stage_index=4),
            EffectDefinition(effect_id="effect_cute_regression", effect_name="萌化",
                             category="abnormal", polarity="negative", owner_scope="elf",
                             target_scope="single_elf", attach_target_type="elf",
                             display_group="abnormal", stack_rule="add_layers"),
        ])
        db.get(ElfDefinition, "elf_enemy").forms_json = dumps_json({"ability": {
            "name": "裁决", "description": (
                "造成克制伤害后，获得攻防速+20%，回复2能量，首个技能替换为光系愿力冲击。"
            )
        }})
        db.commit()
        cast()
        old = db.scalar(select(BattleSkillSlot))
        old.current_power = 200
        before_id = old.slot_id
        actor.energy = 5
        result = activate(service, "review", ResonanceInput(
            side="self", elf_id="elf_self", magic="leader", turn_number=1, activate=True,
            form_id="elf_enemy", bloodline="首领",
        ))
        assert actor.runtime_form_elf_id == "elf_enemy"
        assert old.skill_id == "core_wish_slot_light" and old.current_power is None
        assert old.slot_id != before_id and actor.energy == 5
        assert result.resonance["self"]["replacement"]["previous_skill_id"] == "skill_attack"
        assert not result.active_effects
        form = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "runtime_form_change"))
        saved = loads_json(form.payload_json, {})["leader_replacement"]
        assert saved["previous"]["power"] == 200 and saved["slot_id"] == old.slot_id
        hit = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "skill_use"))
        rewards = super_effective(db, hit, actor, 1)
        assert actor.energy == 7 and len(rewards) == 6
        assert old.slot_id == saved["slot_id"]
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="actor_side",
                     effect_id="effect_cute_regression", layers=1),
            ]}),
        ))
        from app.services.event_replay_service import EventReplayService

        assert actor.runtime_form_elf_id is None and current_ability(db, actor)["name"] == "裁决"
        EventReplayService(db).replay_from_event("review", hit.event_id)
        assert actor.runtime_form_elf_id is None and current_ability(db, actor)["name"] == "裁决"
        assert service.get_state(battle).resonance["self"]["remaining"] == 0
        assert actor.energy == 7
        for _ in range(3):
            service.create_event("review", BattleEventCreate(
                event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id="elf_self",
                skill_id=old.skill_id, skill_confirmed=True,
            ))
        assert actor.energy == 1
        form.is_voided = True
        db.commit()
        EventReplayService(db).replay_from_event("review", form.event_id)
        assert old.slot_id == before_id and old.skill_id == "skill_attack"
        assert old.current_power == 200 and actor.leader_form_id is None
        assert service.get_state(battle).resonance["self"]["remaining"] == 1


def _seed_static_rules(session: Session) -> None:
    session.add_all(
        [
            ElfDefinition(
                elf_id="elf_self",
                elf_name="己方测试精灵",
                avatar="",
                element_types_json=dumps_json(["普通"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
            ElfDefinition(
                elf_id="elf_enemy",
                elf_name="敌方测试精灵",
                avatar="",
                element_types_json=dumps_json(["普通"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
            NatureDefinition(
                nature_id="nature_test",
                nature_name="测试性格",
                positive_stat="physical_attack",
                positive_multiplier=1.0,
                negative_stat="physical_defense",
                negative_multiplier=1.0,
                neutral_multiplier=1.0,
            ),
            SkillDefinition(
                skill_id="skill_attack",
                skill_name="测试攻击",
                element_type="普通",
                skill_category="physical",
                base_power=50,
                base_energy_cost=0,
                priority_modifier=0,
            ),
        ]
    )


def _elf_state(battle_id: str, side: str, elf_id: str, *, energy: int) -> BattleElfState:
    return BattleElfState(
        state_id=f"state_{battle_id}_{side}_{elf_id}",
        battle_id=battle_id,
        side=side,
        elf_id=elf_id,
        elf_name="测试精灵",
        avatar="",
        panel_stats_json=dumps_json(
            {
                "hp": 500,
                "physical_attack": 100,
                "physical_defense": 100,
                "magic_attack": 100,
                "magic_defense": 100,
                "speed": 100,
            }
        ),
        current_hp_value=500,
        current_hp_percent=100.0,
        energy=energy,
        skill_ids_json=dumps_json([DEFAULT_COMMON_SKILL_ID]),
        confirmed_skill_ids_json=dumps_json([]),
        active_effect_instance_ids_json=dumps_json([]),
        is_active_elf=True,
        is_defeated=False,
        manual_override=True,
    )


@pytest.mark.parametrize(
    ("category", "own", "opponent", "expected"),
    [
        ("defense", "携带的防御技能能耗-2。", "在场时，敌方全技能能耗+1。", -1),
        ("status", "携带的防御技能能耗-2。", "在场时，敌方全技能能耗+1。", 1),
        ("physical", "携带的防御技能能耗-2。", "在场时，敌方全技能能耗+1。", 1),
        ("defense", "携带的防御技能能耗-2。", "", -2),
        ("physical", "", "在场时，敌方全技能能耗+1。", 1),
    ],
)
def test_trait_skill_cost_modifiers_are_scoped_and_additive(
    category: str, own: str, opponent: str, expected: int,
) -> None:
    """缩壳仅影响防御技能，冰封影响敌方全部技能，费用修正可叠加。"""
    skill = SkillDefinition(
        skill_id="skill_cost_test", skill_name="测试技能", skill_category=category,
        element_type="火系", base_power=0, base_energy_cost=3,
    )
    result = trait_service.skill_cost_modifier(
        {"name": "己方特性", "description": own},
        {"name": "敌方特性", "description": opponent},
        skill,
    )
    expected_items = int(category == "defense" and bool(own)) + int(bool(opponent))
    assert result["energy_cost_delta"] == expected
    assert len(result["items"]) == expected_items


def _review_status(db, key, side=False):
    scope = "side" if side else "elf"
    db.add(EffectDefinition(
        effect_id=key, effect_name=key, category="mark" if side else "abnormal",
        polarity="negative", owner_scope=scope, target_scope="side" if side else "single_elf",
        attach_target_type=scope, display_group="abnormal", stack_rule="add_layers",
        formula_hooks_json=dumps_json(["end_turn_status_damage"]),
        resource_modifier_json=dumps_json(dict(
            settlement_type="end_turn", damage_kind="status", percent_per_layer=0.01,
            percent_of="target_max_hp", uses_type_effectiveness=False,
        )),
    ))


@pytest.mark.parametrize(("other", "normal", "poison"), [
    ("在场时，双方回合结束时的效果会额外触发1次。", 2, 3),
    ("在场时，双方回合结束时的效果不会触发。", 0, 1),
    ("在场时，双方回合结束时的中毒效果会额外触发1次。", 1, 3),
])
def test_poison_repeats_are_independent(session_factory, other, normal, poison):
    with session_factory() as db:
        _, service, _, _ = _review_battle(
            db, "在场时，双方回合结束时的中毒效果会额外触发1次。", other,
        )
        _review_status(db, "effect_poison")
        _review_status(db, "effect_poison_mark", True)
        db.commit()
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            target_side="enemy", target_elf_id="elf_enemy",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="enemy", effect_id=key, layers=1)
                for key in ("effect_poison", "effect_poison_mark")
            ]}),
        ))
        end = service.end_turn("review", EndTurnInput())
        events = loads_json(end.battle_event.payload_json, {})["settlement_events"]
        assert sum(e["effect_id"] == "effect_poison" for e in events) == poison
        assert sum(e["effect_id"] == "effect_poison_mark" for e in events) == normal


@pytest.mark.parametrize(("effect", "description"), [
    ("effect_poison", "敌方受到中毒效果伤害时，自己回复等量生命。"),
    ("effect_burn", "敌方受到灼烧伤害时，自己回复等量生命。"),
])
def test_status_heals_active_opponent_not_inflictor(session_factory, effect, description):
    with session_factory() as db:
        _, service, _, _ = _review_battle(db, description)
        _review_status(db, effect)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value = 300
        db.commit()
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="enemy", actor_elf_id="elf_enemy",
            target_side="enemy", target_elf_id="elf_enemy",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="apply_effect", target="enemy", effect_id=effect, layers=2),
            ]}),
        ))
        service.end_turn("review", EndTurnInput())
        assert actor.current_hp_value == 310


def test_mark_poison_grass_and_immunity(session_factory):
    with session_factory() as db:
        _, _, cast, _ = _review_battle(db, "使用草系技能时，敌方获得2层中毒。")
        _review_status(db, "effect_poison")
        _review_status(db, "effect_poison_mark", True)
        attack = db.get(SkillDefinition, "skill_attack")
        attack.element_type = "草"
        form = db.get(ElfDefinition, "elf_enemy")
        form.element_types_json = dumps_json(["水"])
        db.commit()
        result = cast(manual_effect_operations=[
            dict(op_type="apply_effect", target="enemy", effect_id="effect_poison_mark", layers=3),
        ])
        assert result["trait_results"][0]["layers_after"] == 2
        db.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {
                "description": "使用水系技能后，敌方获得中毒，获得层数等于中毒印记层数的2倍。"
            }
        })
        db.commit()
        assert not cast().get("trait_results")
        attack.element_type = "water"
        db.commit()
        assert cast()["trait_results"][0]["layers_after"] == 8
        form.element_types_json = dumps_json(["毒"])
        db.commit()
        assert cast()["trait_results"][0]["reason"] == "属性免疫"


def test_fruit_living_teams_and_benches(session_factory):
    with session_factory() as db:
        _, service, _, _ = _review_battle(db, "回合结束时，双方队伍中的所有精灵回复1能量。")
        bench = _elf_state("review", "enemy", "elf_self", energy=7)
        out = _elf_state("review", "self", "elf_enemy", energy=3)
        out.is_defeated = True
        bench.is_active_elf = out.is_active_elf = False
        db.add_all([bench, out])
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.energy = 14
        db.commit()
        service.end_turn("review", EndTurnInput())
        assert (actor.energy, bench.energy, out.energy) == (14, 8, 3)


def test_completed_power_and_retreat_real_descriptions(session_factory):
    with session_factory() as db:
        _, service, cast, effects = _review_battle(db, "")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.skill_category = "status"
        skill.raw_description = "下一次攻击时，技能威力+70。"
        skill.effect_operations_json = dumps_json([dict(
            op_type="apply_effect", effect_id="effect_dual_attack_up_layered", layers=7,
            target="actor_side",
        )])
        db.commit()
        first = cast()
        assert first["effect_operation_results"][0]["value"] == 70
        add = "effect_skill_next_attack_power_add_once"
        assert effects() == {add: 70}
        skill.effect_operations_json = None
        skill.raw_description = "下一次攻击时，技能威力翻倍，应对防御：改为威力变为4倍。"
        db.commit()
        assert cast()["effect_operation_results"][0]["status"] == "unknown"
        boost = cast(condition_flags={"response_defense_success": True})
        assert boost["effect_operation_results"][0]["value"] == 4
        skill.skill_category, skill.raw_description = "physical", "造成物伤，自己脱离。"
        db.commit()
        assert not cast(skill_completion="interrupted").get("self_leave_battlefield")
        assert effects()[add] == 70
        final = cast(hit_result="missed", hit_count=1, hit_index=1)
        assert final["self_leave_battlefield"]["replacement_selection"] == "manual"
        items = final["skill_runtime"]["skill_modifier"]
        assert {i["effect_id"]: i["power_add"] for i in items}[add] == "70"
        assert any(i["multiplier"] == "4" for i in items)
        assert not effects()
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
        assert not effects()


@pytest.mark.parametrize("immediate", [True, False])
def test_fearless_one_cost_growth_two_reductions(session_factory, immediate):
    from app.battle_engine.completed_skill import FEARLESS

    with session_factory() as db:
        _, _, cast, _ = _review_battle(db, "")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value = 300
        guard = db.get(SkillDefinition, "skill_attack")
        guard.skill_category = "defense"
        guard.raw_description = FEARLESS
        guard.base_energy_cost = 1
        guard.damage_rule_json = dumps_json(dict(
            damage_type="defense_modifier", damage_reduction=1, active=True,
            response_rule=dict(target="attack", condition="response_attack_success"),
        ))
        db.add(SkillDefinition(skill_id="strike", skill_name="strike", skill_category="physical",
                               element_type="water", base_power=50, base_energy_cost=1))
        db.commit()
        result = cast(condition_flags={"response_attack_success": True} if immediate else {})
        slot = db.get(BattleSkillSlot, result["skill_runtime"]["slot_id"])
        assert slot.current_energy_cost == (3 if immediate else None)
        for index, reduced in enumerate([31, 37], start=1):
            result = DamageEventService(db).create_damage_event("review", DamageEventCreate(
                attacker_side="enemy", attacker_elf_id="elf_enemy", defender_side="self",
                defender_elf_id="elf_self", skill_id="strike", skill_confirmed=True,
                damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE, hit_count=2,
                hit_index=index, hit_result="blocked", per_hit_damage_value=0,
                damage_reduced=reduced, sync_observation=False,
            ))
            payload = loads_json(result.battle_event.payload_json, {})
            assert payload["post_damage_effect_operation_results"][-1]["heal_value"] == reduced
        assert actor.current_hp_value == 368 and slot.current_energy_cost == 3
        service = BattleService(db)
        service.replay_from_event("review", result.battle_event.event_id)
        assert actor.current_hp_value == 368 and slot.current_energy_cost == 3


@pytest.mark.parametrize(("source", "boost", "text"), [
    ("翼", "冰", "若上回合双方有精灵使用翼系技能，本回合自己携带的冰系技能威力+100%。"),
    ("火", "虫", "若上回合双方有精灵使用火系技能，本回合自己携带的虫系技能威力+100%。"),
])
def test_light_history_is_previous_turn_only(session_factory, source, boost, text):
    with session_factory() as db:
        battle, service, cast, _ = _review_battle(db, text)
        skill = db.get(SkillDefinition, "skill_attack")
        skill.element_type = source
        db.commit()
        cast(skill_completion="interrupted")
        event = service.create_event("review", BattleEventCreate(
            event_type="skill_use", turn_number=1, actor_side="enemy", actor_elf_id="elf_enemy",
            target_side="self", target_elf_id="elf_self", skill_id="skill_attack",
            skill_confirmed=True,
        ))
        skill.element_type = boost
        db.commit()
        service.end_turn("review", EndTurnInput())
        result = cast()
        assert result["entry_damage_bonus"]["previous_use_event_id"] == event.event_id
        slot = next(s for s in service.get_state(battle).skill_slots if s["side"] == "self")
        assert slot["trait_power_percent"] == 100
        service.end_turn("review", EndTurnInput())
        assert not cast()["entry_damage_bonus"].get("trait_power_percent")


def test_rain_drain_respects_cast_snapshot(session_factory):
    with session_factory() as db:
        _, service, cast, _ = _review_battle(db, "天气为雨天时，使用水系攻击技能时吸血100%。")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        actor.current_hp_value = 300
        db.add(EffectDefinition(
            effect_id="weather_rain", effect_name="雨天", category="weather", owner_scope="field",
            target_scope="field", attach_target_type="field", polarity="neutral",
            display_group="weather", stack_rule="replace", conflict_group="weather",
            clear_by_weather_replace=True, default_duration_turns=8,
        ))
        db.get(SkillDefinition, "skill_attack").element_type = "water"
        db.commit()
        service.create_event("review", BattleEventCreate(
            event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
            payload_json=dumps_json({"manual_effect_operations": [
                dict(op_type="change_weather", target="field", effect_id="weather_rain", layers=1),
            ]}),
        ))
        assert cast()["entry_damage_bonus"]["rain_drain"]
        db.scalars(select(BattleEffectInstance)).one().is_active = False
        db.commit()
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type=DamageDisplayType.COMBO_REPEATED_DAMAGE,
            per_hit_damage_value=31, hit_count=2, sync_observation=False,
        ))
        assert actor.current_hp_value == 362


@pytest.mark.parametrize(("text", "effect", "layers"), [
    ("自己每消耗1点能量，回合结束时获得魔攻+10%。", "effect_trait_magic_attack", 4),
    ("自己每使用1次聚能，回合结束时获得物攻+50%。", "effect_trait_physical_attack", 10),
])
def test_turn_growth_counts_actual_consumption_and_completed_focus(
    session_factory, text, effect, layers,
):
    with session_factory() as db:
        _, service, cast, effects = _review_battle(
            db, text, "在场时，双方回合结束时的效果会额外触发1次。",
        )
        db.get(SkillDefinition, "skill_attack").base_energy_cost = 7
        db.get(BattleElfState, "state_review_self_elf_self").energy = 2
        db.add(SkillDefinition(
            skill_id=DEFAULT_COMMON_SKILL_ID, skill_name="聚能", element_type="普通",
            skill_category="status", base_energy_cost=0,
        ))
        db.commit()
        cast()
        for outcome in ("completed", "interrupted"):
            service.create_event("review", BattleEventCreate(
                event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id="elf_self",
                skill_id=DEFAULT_COMMON_SKILL_ID, skill_confirmed=True,
                payload_json=dumps_json({"skill_completion": outcome}),
            ))
        service.end_turn("review", EndTurnInput())
        assert effects()[effect] == layers
        service.end_turn("review", EndTurnInput())
        assert effects()[effect] == layers


@pytest.mark.parametrize("ours,theirs,burn,poison",[
    ("煤渣草","焰色反应",8,0), ("焰色反应","焰色反应",2,3), ("煤渣草","煤渣草",8,0),
    ("煤渣草","双向光速",12,0), ("焰色反应","双向光速",1,4),
])
def test_burn_replacement_once_per_settlement(session_factory,ours,theirs,burn,poison):
    from app.battle_engine import tactical
    names={"煤渣草":tactical.COAL,"焰色反应":tactical.FLAME,
           "双向光速":"在场时，双方回合结束时的效果会额外触发1次。"}
    with session_factory() as db:
        _,service,_,_= _review_battle(db,names[ours],names[theirs])
        for key in ("effect_burn","effect_poison"):
            _review_status(db,key)
        db.flush()
        definition=db.get(EffectDefinition,"effect_burn")
        rule=loads_json(definition.resource_modifier_json,{})
        rule["after_settlement"]={"layer_change":"halve_floor"}
        definition.resource_modifier_json=dumps_json(rule)
        db.commit()
        _apply_review_layers(service,"effect_burn",5)
        service.end_turn("review",EndTurnInput())
        assert _enemy_layers(db,"effect_burn")==burn
        assert _enemy_layers(db,"effect_poison")==poison


def _apply_review_layers(service,key,count):
    service.create_event("review", BattleEventCreate(
        event_type="effect_apply", turn_number=1, actor_side="self", actor_elf_id="elf_self",
        target_side="enemy", target_elf_id="elf_enemy",
        payload_json=dumps_json({"manual_effect_operations": [
            dict(op_type="apply_effect", target="enemy", effect_id=key, layers=count)
        ]}),
    ))


def _enemy_layers(db,key):
    return db.scalar(select(BattleEffectInstance.layers).where(
        BattleEffectInstance.owner_side=="enemy",BattleEffectInstance.is_active.is_(True),
        BattleEffectInstance.effect_id==key,
    )) or 0


def test_etch_after_all_poison_damage(session_factory):
    from app.battle_engine import tactical
    with session_factory() as db:
        _,service,_,_=_review_battle(db,tactical.ETCH,
            "在场时，双方回合结束时的中毒效果会额外触发1次。")
        _review_status(db,"effect_poison")
        _review_status(db,"effect_poison_mark",True)
        db.commit()
        _apply_review_layers(service,"effect_poison",5)
        end=service.end_turn("review",EndTurnInput())
        rows=loads_json(end.battle_event.payload_json,{})["settlement_events"]
        assert [e["layers_before"] for e in rows if e["effect_id"]=="effect_poison"]==[5,5]
        assert _enemy_layers(db,"effect_poison")==1
        assert _enemy_layers(db,"effect_poison_mark")==2


def _review_four(db, service, side):
    ids=[]
    for i,element in enumerate(("ice","ice","earth","water")):
        key=f"{side}_{i}"
        db.add(SkillDefinition(skill_id=key,skill_name=key,element_type=element,
            skill_category="physical",base_power=40+i,base_energy_cost=i*3,priority_modifier=0))
        ids.append(key)
    db.flush()
    actor=db.get(BattleElfState,f"state_review_{side}_elf_{side}")
    service._create_battle_skill_slots("review",side,actor.elf_id,ids)
    actor.confirmed_skill_ids_json=dumps_json(ids)
    db.commit()
    return actor


def test_confirmed_costs_are_frozen_and_nonnegative(session_factory):
    from app.battle_engine import tactical
    with session_factory() as db:
        battle,service,cast,_=_review_battle(db,tactical.DRILL+"。",
            "可以携带多个复写/借用/取念技能，非幻系技能能耗-2。")
        enemy=_review_four(db,service,"enemy")
        skill=db.get(SkillDefinition,"skill_attack")
        skill.raw_description=tactical.SWEEP
        db.commit()
        bonus=cast()["entry_damage_bonus"]
        assert bonus["target_skill_costs"]==[0,1,4,7]
        assert bonus["formation_power"]==bonus["trait_power_percent"]==120
        panel=next(
            s for s in service.get_state(battle).skill_slots if s["skill_id"]=="skill_attack"
        )
        assert panel["power_preview"]["base_power"]==120
        enemy.confirmed_skill_ids_json=dumps_json(["enemy_0","enemy_1","enemy_2"])
        db.commit()
        assert service._confirmed_costs(battle,enemy) is None
        panel=next(
            s for s in service.get_state(battle).skill_slots if s["skill_id"]=="skill_attack"
        )
        assert panel["damage_preview"]["current_target"]["status"]=="formula_unavailable"
        assert bonus["target_skill_costs"]==[0,1,4,7]


def test_loadout_is_refreshed_only_on_entry(session_factory):
    from app.services.formation_service import frozen_elements
    with session_factory() as db:
        battle,service,_,_=_review_battle(db,"每携带1个冰系技能进入战斗，地系技能威力+10%。")
        actor=_review_four(db,service,"self")
        assert frozen_elements(db,actor,1) is None
        def enter():
            service.switch_elf("review",SwitchElfInput(side="self",elf_id="elf_self"))
        def bonus():
            return next(s for s in service.get_state(battle).skill_slots
                        if s["skill_id"]=="self_2")["trait_power_percent"]
        enter()
        assert bonus()==20
        db.get(SkillDefinition,"self_0").element_type="water"
        db.commit()
        assert bonus()==20
        enter()
        assert bonus()==10


def test_mirror_power_stacks_on_skill_identity_until_actor_leaves(session_factory):
    """漫反射按施放时各系首槽选技能，叠加跟随技能身份并在离场时结束。"""
    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, "")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        skills = [
            SkillDefinition(
                skill_id="mirror_status", skill_name="漫反射", element_type="light",
                skill_category="status", base_power=None, base_energy_cost=0,
                priority_modifier=0,
                damage_rule_json=dumps_json({"future_hooks": [{
                    "hook_type": "skill_set_composition_power_modifier",
                    "target": "actor_side",
                    "select": "up_to_one_skill_per_element",
                    "power_add": 35,
                    "status": "executable",
                    "binding": "skill_id",
                    "stacking": "per_successful_use",
                    "duration": "until_actor_leaves",
                }]}),
            ),
            SkillDefinition(
                skill_id="fire_first", skill_name="火招甲", element_type="fire",
                skill_category="physical", base_power=50, base_energy_cost=1,
                priority_modifier=0,
            ),
            SkillDefinition(
                skill_id="fire_second", skill_name="火招乙", element_type="fire",
                skill_category="physical", base_power=60, base_energy_cost=1,
                priority_modifier=0,
            ),
            SkillDefinition(
                skill_id="water_skill", skill_name="水招", element_type="water",
                skill_category="magic", base_power=55, base_energy_cost=1,
                priority_modifier=0,
            ),
            SkillDefinition(
                skill_id="morphed_skill", skill_name="巧变招", element_type="fire",
                skill_category="physical", base_power=80, base_energy_cost=1,
                priority_modifier=0,
            ),
        ]
        db.add_all(skills)
        db.flush()
        skill_ids = [item.skill_id for item in skills[:4]]
        service._create_battle_skill_slots("review", "self", actor.elf_id, skill_ids)
        actor.confirmed_skill_ids_json = dumps_json(skill_ids)
        db.commit()

        def cast_mirror():
            event = service.create_event("review", BattleEventCreate(
                event_type=BattleEventType.SKILL_USE.value,
                turn_number=battle.turn_number,
                actor_side="self",
                actor_elf_id=actor.elf_id,
                skill_id="mirror_status",
                skill_confirmed=True,
            ))
            return loads_json(event.payload_json, {})

        first = cast_mirror()
        assert first["mirror_power_results"]
        assert {item["skill_id"] for item in first["mirror_power_results"]} == {
            "mirror_status", "fire_first", "water_skill",
        }
        assert service._mirror_power_for_skill(
            battle, actor, "fire_first",
        )["power_add"] == 35
        assert service._mirror_power_for_skill(
            battle, actor, "fire_second",
        )["power_add"] == 0
        assert service._mirror_power_for_skill(
            battle, actor, "water_skill",
        )["power_add"] == 35

        second = cast_mirror()
        assert {item["skill_id"] for item in second["mirror_power_results"]} == {
            "mirror_status", "fire_first", "water_skill",
        }
        assert service._mirror_power_for_skill(
            battle, actor, "fire_first",
        )["power_add"] == 70
        assert service._mirror_power_for_skill(
            battle, actor, "fire_second",
        )["power_add"] == 0
        assert service._mirror_power_for_skill(
            battle, actor, "water_skill",
        )["power_add"] == 70

        slots = list(db.scalars(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == "review",
            BattleSkillSlot.side == "self",
            BattleSkillSlot.elf_id == actor.elf_id,
            BattleSkillSlot.slot_index < 4,
        )).all())
        first_slot = next(item for item in slots if item.skill_id == "fire_first")
        second_slot = next(item for item in slots if item.skill_id == "fire_second")
        first_slot.slot_index, second_slot.slot_index = 2, 1
        db.commit()
        cast_mirror()
        assert service._mirror_power_for_skill(
            battle, actor, "fire_first",
        )["power_add"] == 70
        assert service._mirror_power_for_skill(
            battle, actor, "fire_second",
        )["power_add"] == 35
        fire_event = service.create_event("review", BattleEventCreate(
            event_type=BattleEventType.SKILL_USE.value,
            turn_number=battle.turn_number,
            actor_side="self",
            actor_elf_id=actor.elf_id,
            target_side="enemy",
            target_elf_id="elf_enemy",
            skill_id="fire_first",
            skill_confirmed=True,
        ))
        frozen = loads_json(fire_event.payload_json, {})["entry_damage_bonus"]
        assert frozen["mirror_power_add"] == 70
        assert frozen["power_add"] >= 70
        preview = next(
            item for item in service.get_state(battle).skill_slots
            if item["skill_id"] == "fire_first"
        )
        assert preview["mirror_power_add"] == 70
        assert preview["power_preview"]["mirror_power_add"] == 70
        EventReplayService(db).replay_from_event("review", fire_event.event_id, commit=False)
        assert service._mirror_power_for_skill(
            battle, actor, "fire_first",
        )["power_add"] == 70

        first_slot.skill_id = "morphed_skill"
        db.commit()
        assert service._mirror_power_for_skill(
            battle, actor, "morphed_skill",
        )["power_add"] == 0
        first_slot.skill_id = "fire_first"
        db.commit()
        assert service._mirror_power_for_skill(
            battle, actor, "fire_first",
        )["power_add"] == 70

        db.add(BattleEvent(
            event_id="mirror_reentry",
            battle_id="review",
            turn_number=battle.turn_number,
            event_type=BattleEventType.SWITCH_ELF.value,
            actor_side="self",
            actor_elf_id=actor.elf_id,
            target_side="self",
            target_elf_id=actor.elf_id,
            payload_json=dumps_json({"switch_mode": "return_to_field"}),
        ))
        db.flush()
        assert service._mirror_power_for_skill(
            battle, actor, "fire_first",
        )["power_add"] == 0


@pytest.mark.parametrize("description,field",[
    ("造成物伤，本技能能耗每+1，威力+50。","surcharge"),
    ("造成魔伤，本技能能耗每-1，威力+10。","discount"),
])
def test_cost_power_preview_matches_event_without_old_rule_duplication(
    session_factory, description, field,
):
    with session_factory() as db:
        battle,service,cast,_=_review_battle(db,"")
        skill=db.get(SkillDefinition,"skill_attack")
        skill.raw_description=description
        skill.base_power=50
        skill.base_energy_cost=3
        if field=="surcharge":
            skill.damage_rule_json=dumps_json({"dynamic_power_rule":{
                "source_skill_slot":"current_skill_cost_delta","power_add_per_cost_delta":50,
            }})
        slot,_=service._ensure_runtime_skill_slot(BattleEvent(
            battle_id="review",actor_side="self",actor_elf_id="elf_self",
            skill_id=skill.skill_id,skill_confirmed=True,
        ),skill)
        slot.current_energy_cost=5 if field=="surcharge" else 1
        db.commit()
        expected=100 if field=="surcharge" else 20
        view=next(s for s in service.get_state(battle).skill_slots if s["skill_id"]==skill.skill_id)
        assert view["power_preview"]["effective_display_power"]==(50+expected)*1.25
        event=cast()
        assert event["entry_damage_bonus"]["cost_power_add"]==expected
        assert event["entry_damage_bonus"]["power_add"]==expected
        assert event["skill_runtime"]["rule_input"]["conditions"]["unit_energy_cost"] in (1,5)


@pytest.mark.parametrize("description,expected", [
    ("使敌方获得冻结时，也会使其获得2层冻结。",3),
    ("自己入场时敌方获得2层冻结，使敌方获得冻结时，也会使其获得全技能能耗+1。",2),
])
def test_status_bonus_triggers_once_after_actual_gain(session_factory,description,expected):
    with session_factory() as db:
        _,service,_,_=_review_battle(db,description)
        _review_status(db,"effect_freeze")
        db.add(EffectDefinition(
            effect_id="effect_energy_cost_up_layered",effect_name="加费",category="stat_modifier",
            polarity="negative",owner_scope="elf",target_scope="single_elf",
            attach_target_type="elf",display_group="abnormal",stack_rule="add_layers",
        ))
        db.commit()
        _apply_review_layers(service,"effect_freeze",1 if expected==3 else 2)
        assert _enemy_layers(db,"effect_freeze")==expected
        if expected==2:
            assert _enemy_layers(db,"effect_energy_cost_up_layered")==1


@pytest.mark.parametrize("text,mode",[
    ("造成物伤，技能威力为两侧技能威力和的三分之一，传动1。","sum"),
    ("造成魔伤，威力额外增加两侧技能威力差的四分之一，传动1。","difference"),
])
def test_adjacent_power_real_slots_freeze_and_missing_information(session_factory,text,mode):
    with session_factory() as db:
        battle,service,_,_=_review_battle(db,"")
        _review_four(db,service,"self")
        skill=db.get(SkillDefinition,"self_0")
        skill.raw_description=text
        db.get(SkillDefinition,"self_1").skill_category="status"
        status_slot=db.scalar(select(BattleSkillSlot).where(BattleSkillSlot.skill_id=="self_1"))
        status_slot.current_power=999
        db.get(SkillDefinition,"self_3").base_power=133
        db.commit()
        def card():
            return next(s for s in service.get_state(battle).skill_slots if s["skill_id"]=="self_0")
        preview=card()["power_preview"]
        assert preview["effective_display_power"]==(44 if mode=="sum" else 73)
        slot=db.scalar(select(BattleSkillSlot).where(BattleSkillSlot.skill_id=="self_3"))
        slot.current_power=201
        db.commit()
        preview=card()["power_preview"]
        assert preview["effective_display_power"]==(67 if mode=="sum" else 90)
        from app.battle_engine.mechanisms import AdjacentPower
        from app.core.enums import Side
        from app.services.rule_preview_service import capture_current_use

        active_slot = next(s for s in service.get_state(battle).skill_slots
                           if s["skill_id"] == "self_0")
        use = capture_current_use(
            db, battle_id="review", side=Side.SELF, action_id="adjacent",
            used_slot=active_slot["slot_id"], confirmed=True,
        )
        assert len(use.slots) == 4
        used = next(s for s in use.slots if s.slot_id == use.used_slot)
        change = AdjacentPower(
            mode="sum_third" if mode == "sum" else "difference_quarter"
        ).propose(use, used)
        assert change.value == (67 if mode == "sum" else 50)


@pytest.mark.parametrize("ours,theirs,expected",[
    ("","",8),
    ("","造成物伤，若上回合双方有精灵使用萌系技能，自己回复7能量。",8),
])
def test_history_skill_base_and_bonus_are_completed_once(session_factory,ours,theirs,expected):
    with session_factory() as db:
        battle,service,cast,_=_review_battle(db,ours)
        _review_status(db,"effect_burn")
        skill=db.get(SkillDefinition,"skill_attack")
        skill.element_type="light"
        db.commit()
        cast()
        service.end_turn("review",EndTurnInput())
        skill.raw_description="敌方获得8层灼烧，若上回合双方有精灵使用光系技能，敌方额外获得12层灼烧。"
        skill.skill_category="status"
        skill.effect_operations_json=dumps_json([
            dict(op_type="apply_effect",target="enemy_side",effect_id="effect_burn",layers=8)
        ])
        db.commit()
        cast()
        assert _enemy_layers(db,"effect_burn")==20


def test_power_preview_retains_dynamic_rule_multiplier(session_factory):
    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, "")
        skill = db.get(SkillDefinition, "skill_attack")
        skill.damage_rule_json = dumps_json({"dynamic_power_rules": [{"power_multiplier": 1.5}]})
        db.commit()
        slot = service.preview_skill(battle.battle_id, SkillPreviewInput(
            side="self", elf_id="elf_self", skill_id=skill.skill_id,
        ))
        assert slot["power_preview"]["multipliers"]["skill_power"] == "1.5"
        layers = slot["damage_preview"]["current_target"]["damage_layers"]
        assert float(layers["power"]["effective"]) == 1.5 * skill.base_power


def _level_match(db: Session):
    from app.schemas.player_build import PlayerElfBuildCreate
    from app.services.player_build_service import PlayerElfBuildService

    _seed_static_rules(db)
    ensure_core_skills(db)
    db.flush()
    for side, name in (("self", "恶龙的奢望"), ("enemy", "圣龙的心愿")):
        db.get(ElfDefinition, f"elf_{side}").forms_json = dumps_json({"ability": {"name": name}})
    db.get(SkillDefinition, "skill_attack").base_energy_cost = 3
    db.add(NatureDefinition(
        nature_id="auto", nature_name="测试", positive_stat="physical_attack",
        negative_stat="magic_attack", positive_multiplier=1, neutral_multiplier=1,
        negative_multiplier=1,
    ))
    db.add(Battle(battle_id="levels", phase="preparation", turn_number=0))
    db.commit()
    builds = PlayerElfBuildService(db)
    saved = builds.create_build(PlayerElfBuildCreate(
        elf_id="elf_self", nature_id="nature_test", skill_ids=["skill_attack"],
        individual_talent_distribution={},
    ))
    assert builds.get_build(saved.build_id).level == 99
    service = BattleService(db)
    service.setup_lineup("levels", LineupInput(elves=[
        dict(side="self", elf_id="elf_self", build_id=saved.build_id, is_active_elf=True),
        dict(side="enemy", elf_id="elf_enemy", is_active_elf=True),
    ]))
    service.start_battle("levels")
    states = {s.side: s for s in db.scalars(select(BattleElfState))}
    return service, states["self"], states["enemy"]


def test_level_changes_and_replay(session_factory: sessionmaker[Session]) -> None:
    """配置实际等级、换级保持已损血量、临界承伤、自动降级、回放与力竭。"""
    from app.services.mana_service import points

    with session_factory() as db:
        service, own, enemy = _level_match(db)
        assert (own.level, enemy.level) == (99, 60)
        assert own.current_hp_value == 457
        own.current_hp_value -= 25
        own.current_hp_percent = own.current_hp_value * 100 / 457
        state = service.change_level("levels", own.state_id, 89)
        assert own.current_hp_value == 427 - 25
        assert db.get(PlayerElfBuild, own.source_build_id).level == 99
        attack = next(s for s in state.skill_slots if s["skill_id"] == "skill_attack")
        result = attack["damage_preview"]["current_target"]["damage_layers"]["settlement"]
        assert result["attacker_level"] == 89
        assert result["level_vulnerability"] == "1.3"
        updated = service.change_level("levels", enemy.state_id, 80)
        attack = next(s for s in updated.skill_slots if s["skill_id"] == "skill_attack")
        result = attack["damage_preview"]["current_target"]["damage_layers"]["settlement"]
        assert result["defender_level"] == 80 and result["level_vulnerability"] == "1"
        service.end_turn("levels", EndTurnInput())
        assert own.level == 79 and own.current_hp_value == 397 - 25
        last = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_end"))
        service.replay_from_event("levels", last.event_id)
        assert own.level == 79 and own.current_hp_value == 397 - 25 and enemy.level == 80
        own.current_hp_value = 10
        service.end_turn("levels", EndTurnInput())
        assert own.is_defeated and own.current_hp_value == 0
        assert points(db, "levels")["self"] == 3


def test_level_wish_delayed_once(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as db:
        service, own, _ = _level_match(db)
        db.get(ElfDefinition, own.elf_id).forms_json = dumps_json(
            {"ability": {"name": "圣龙的心愿"}}
        )
        db.commit()
        service.change_level("levels", own.state_id, 60)
        service.create_event("levels", BattleEventCreate(
            event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id=own.elf_id,
            target_side="enemy", target_elf_id="elf_enemy", skill_id="skill_attack",
            skill_confirmed=True,
        ))
        assert own.level == 60
        state = service.get_state(db.get(Battle, "levels"))
        assert next(s for s in state.elves if s["side"] == "self")["pending_level_gain"] == 2
        service.end_turn("levels", EndTurnInput())
        service.switch_elf("levels", SwitchElfInput(side="self", elf_id=own.elf_id))
        assert own.level == 62
        service.end_turn("levels", EndTurnInput())
        service.switch_elf("levels", SwitchElfInput(side="self", elf_id=own.elf_id))
        assert own.level == 62
        source = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "skill_use"))
        source.is_voided = True
        db.commit()
        service.replay_from_event("levels", source.event_id)
        assert own.level == 60


def test_level_guard_bonus_survives_drop(session_factory: sessionmaker[Session]) -> None:
    from app.services.standalone_damage_service import StandaloneDamageService

    with session_factory() as db:
        service, own, enemy = _level_match(db)
        service.change_level("levels", own.state_id, 80)
        db.get(ElfDefinition, own.elf_id).forms_json = dumps_json(
            {"ability": {"name": "圣龙的守护"}}
        )
        db.commit()
        after = service.change_level("levels", own.state_id, 79)
        attack = next(s for s in after.skill_slots if s["skill_id"] == "skill_attack")
        result = attack["damage_preview"]["current_target"]["damage_layers"]
        assert {"name": "圣龙的守护", "value": "1"} in result["attack"]["sources"]
        latest = StandaloneDamageService(db).bootstrap().latest_battle
        assert latest.self_lineup[0].level == 79
        assert latest.self_lineup[0].guard_peak == 80
        assert latest.enemy_lineup[0].level == enemy.level
        assert latest.enemy_lineup[0].panel_source == "enemy_estimated_panel"
        from app.schemas.damage_calculator import DamageCalculatorCalculateInput

        imported = StandaloneDamageService(db).calculate(DamageCalculatorCalculateInput(
            attacker=latest.self_lineup[0].model_dump(),
            defender=latest.enemy_lineup[0].model_dump(),
            skill_id="skill_attack",
        ))
        assert imported.damage_layers.power.stage == "2"
        assert imported.damage_layers.settlement.total == result["settlement"]["total"]
