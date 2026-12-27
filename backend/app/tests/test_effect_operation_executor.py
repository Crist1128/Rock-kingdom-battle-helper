"""阶段 D 技能效果操作执行器测试。"""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.router import api_router
from app.core.enums import BattleEventType, BattlePhase
from app.data_pipeline.skill_operations.importer import import_skill_effect_operations
from app.db.base import Base
from app.db.session import get_db
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.services.effect_operation_executor import EffectOperationExecutor
from app.utils.json import dumps_json, loads_json


@pytest.fixture()
def api_client() -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    """创建隔离的执行器测试客户端。"""
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )
    Base.metadata.create_all(engine)

    app = FastAPI()
    app.include_router(api_router, prefix="/api")

    def override_get_db() -> Iterator[Session]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app), session_factory
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_skill_use_applies_starfall_mark_to_enemy_side(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """skill_use 会执行 effect_operations_json 并把星陨挂到敌方 side。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_projection", layers=4)
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_projection",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    body = response.json()
    payload = loads_json(body["payload_json"], {})
    results = payload["effect_operation_results"]
    assert results[0]["status"] == "executed"
    assert results[0]["owner_scope"] == "side"
    assert results[0]["owner_side"] == "enemy"
    assert results[0]["layers_after"] == 4
    assert body["snapshot_id"]

    with session_factory() as session:
        instance = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_starfall_mark",
            )
        )
        assert instance is not None
        assert instance.owner_scope == "side"
        assert instance.owner_side == "enemy"
        assert instance.owner_elf_id is None
        assert instance.layers == 4

        change = session.scalar(
            select(EffectChangeEvent).where(
                EffectChangeEvent.battle_id == "battle_ops",
                EffectChangeEvent.effect_id == "effect_starfall_mark",
            )
        )
        assert change is not None
        assert change.battle_event_id == body["event_id"]
        assert change.source == "system_calculated"

        snapshot = session.get(BattleEffectSnapshot, body["snapshot_id"])
        assert snapshot is not None
        snapshot_items = loads_json(snapshot.full_snapshot_json, [])
        assert snapshot_items[0]["effect_id"] == "effect_starfall_mark"


def test_next_attack_power_is_persisted_as_one_shot_skill_modifier(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """下一次攻击威力修正进入统一状态表，并带有一次性消费次数。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_next_attack", layers=1)
        skill = session.get(SkillDefinition, "skill_next_attack")
        assert skill is not None
        skill.effect_operations_json = dumps_json([
            {
                "op_type": "next_attack_power",
                "target": "actor_side",
                "mode": "add",
                "value": 20,
            }
        ])
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_next_attack",
            "skill_confirmed": True,
            "skill_completion": "completed",
        },
    )
    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["operation"] == "next_attack_power"
    with session_factory() as session:
        instance = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_skill_next_attack_power_add_once",
            )
        )
        assert instance is not None
        assert instance.layers == 20
        assert instance.remaining_uses == 1


def test_self_leave_battlefield_records_manual_replacement(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """自身离场只记录待处理事实，不替玩家猜测替补。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_self_leave", layers=1)
        skill = session.get(SkillDefinition, "skill_self_leave")
        assert skill is not None
        skill.effect_operations_json = dumps_json([{"op_type": "self_leave_battlefield"}])
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_self_leave",
            "skill_confirmed": True,
            "skill_completion": "completed",
        },
    )
    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["self_leave_battlefield"]["replacement_selection"] == "manual"


def test_heal_from_damage_reduced_uses_actual_segment_value(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """减伤转治疗只读取当前伤害段的实测减免值，并向下取整。"""
    _, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_reduced_heal", layers=1)
        event = BattleEvent(
            event_id="event_reduced_heal",
            battle_id="battle_ops",
            turn_number=1,
            event_type=BattleEventType.DAMAGE.value,
            actor_side="enemy",
            actor_elf_id="elf_enemy",
            target_side="self",
            target_elf_id="elf_self",
            payload_json=dumps_json({"damage_reduced": 37}),
        )
        session.add(event)
        session.flush()
        session.get(BattleElfState, "state_self").current_hp_value = 400
        result = EffectOperationExecutor(session).execute_operations_for_event(
            event,
            [{"op_type": "heal_from_damage_reduced", "target": "target_side", "percent": 50}],
        )
        assert result[0]["status"] == "executed"
        assert result[0]["heal_value"] == 18
        assert session.get(BattleElfState, "state_self").current_hp_value == 418
        assert session.get(BattleElfState, "state_enemy").current_hp_value == 500


def test_strength_amplification_applies_ten_physical_attack_layers(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """力量增效的 cleaned operation/actor_side 写法应给行动方上场精灵施加 10 层物攻。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_projection", layers=4)
        session.add(_physical_attack_up_definition())
        session.add(
            _skill(
                "rocom_skill_5656feeb59",
                "力量增效",
                operations=[
                    {
                        "operation": "apply_effect",
                        "effect_id": "effect_physical_attack_up_layered",
                        "target": "actor_side",
                        "layers": 10,
                        "timing": "on_skill_use",
                    }
                ],
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "rocom_skill_5656feeb59",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    result = payload["effect_operation_results"][0]
    assert result["status"] == "executed"
    assert result["owner_scope"] == "elf"
    assert result["owner_side"] == "self"
    assert result["owner_elf_id"] == "elf_self"
    assert result["layers_after"] == 10

    with session_factory() as session:
        instance = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_physical_attack_up_layered",
            )
        )
        assert instance is not None
        assert instance.owner_side == "self"
        assert instance.owner_elf_id == "elf_self"
        assert instance.layers == 10


def test_status_skill_effect_layers_can_follow_current_hit_count(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """状态技能可按当前连击数计算最终施加层数。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_projection", layers=4)
        session.add(_physical_attack_up_definition())
        skill = _skill(
            "skill_triple_break",
            "三连破",
            operations=[
                {
                    "op_type": "apply_effect",
                    "effect_id": "effect_physical_attack_up_layered",
                    "target": "actor_side",
                    "layers_from": "current_hit_count",
                    "layers_per_hit": 3,
                    "timing": "on_skill_use",
                }
            ],
        )
        skill.hit_rule_json = dumps_json(
            {
                "damage_display_type": "combo_repeated_damage",
                "runtime_record_strategy": "per_hit_status_effect",
                "hit_count": 3,
            }
        )
        session.add(skill)
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_triple_break",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["skill_runtime"]["effective_hit_count"] == 3
    result = payload["effect_operation_results"][0]
    assert result["status"] == "executed"
    assert result["layers_after"] == 9
    assert result["layers_resolution"] == {
        "layers_from": "current_hit_count",
        "hit_count": 3,
        "hit_count_source": "skill_runtime",
        "layers_per_hit": 3,
        "base_layers": 0,
    }


def test_dedicated_skill_event_endpoint_executes_operations(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """专用 skill-events 接口会生成 skill_use 并传递条件旗标。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(
            session,
            skill_id="skill_projection",
            layers=4,
            condition="response_defense_success",
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_projection",
            "condition_flags": {"response_defense_success": True},
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["turn_number"] == 1
    assert body["event_type"] == BattleEventType.SKILL_USE.value
    payload = loads_json(body["payload_json"], {})
    assert payload["condition_flags"]["response_defense_success"] is True
    assert payload["condition_flags"]["burst_active"] is False
    assert payload["condition_flags"]["burst_triggered"] is False
    assert payload["effect_operation_results"][0]["status"] == "executed"
    assert body["snapshot_id"]

    with session_factory() as session:
        instance = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_starfall_mark",
            )
        )
        assert instance is not None
        assert instance.owner_side == "enemy"
        assert instance.layers == 4


def test_dedicated_skill_event_captures_completion_and_poison_immunity_facts(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """工作台提交的整招完成和目标免疫事实应进入事件载荷并绑定快照。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_projection", layers=1)
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_projection",
            "skill_confirmed": True,
            "skill_completion": "completed",
            "target_poison_immunity": False,
            "hit_count": 1,
            "hit_index": 1,
            "hit_result": "connected",
            "hit_damage": 23,
        },
    )

    assert response.status_code == 201
    body = response.json()
    payload = loads_json(body["payload_json"], {})
    assert payload["skill_completion"] == "completed"
    assert payload["target_poison_immunity"] is False
    assert payload["hit_damage"] == 23
    assert body["snapshot_id"]


def test_damage_event_captures_completion_and_poison_immunity_facts(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """伤害录入也要保留整招事实，方便后续按快照解释预演。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_projection", layers=1)
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/damage-events",
        json={
            "attacker_side": "self",
            "attacker_elf_id": "elf_self",
            "defender_side": "enemy",
            "defender_elf_id": "elf_enemy",
            "skill_id": "skill_projection",
            "skill_confirmed": True,
            "skill_completion": "interrupted",
            "target_poison_immunity": True,
            "damage_display_type": "single_damage",
            "damage_value": 10,
            "sync_observation": False,
        },
    )

    assert response.status_code == 201
    body = response.json()
    payload = loads_json(body["battle_event"]["payload_json"], {})
    assert payload["skill_completion"] == "interrupted"
    assert payload["target_poison_immunity"] is True
    assert body["snapshot_id"]


def test_skill_use_adds_layers_to_existing_starfall_mark(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """重复施加星陨时按 add_layers 累加层数。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_projection", layers=4)
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="existing_starfall",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=2,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_projection",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["layers_before"] == 2
    assert payload["effect_operation_results"][0]["layers_after"] == 6

    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "existing_starfall")
        assert instance is not None
        assert instance.layers == 6
        change = session.scalar(
            select(EffectChangeEvent).where(EffectChangeEvent.battle_id == "battle_ops")
        )
        assert change is not None
        assert change.change_type == "stack"


def test_conditional_operation_is_skipped_when_condition_unknown(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """应对分支未确认时只返回 unknown，不写入状态。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(
            session,
            skill_id="skill_meditation",
            layers=2,
            condition="response_attack_success",
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_meditation",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["status"] == "unknown"
    assert payload["effect_operation_results"][0]["reason"] == "unknown"
    with session_factory() as session:
        instance_count = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_starfall_mark",
            )
        )
        assert instance_count is None


def test_multiply_layers_executes_only_when_condition_is_true(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """二律背反这类应对成功翻倍分支可由 payload 显式触发。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_double", layers=1)
        skill = session.get(SkillDefinition, "skill_double")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "multiply_layers",
                    "effect_id": "effect_starfall_mark",
                    "target": "enemy_side",
                    "multiplier": 2,
                    "condition": "response_defense_success",
                }
            ]
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="existing_starfall",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=3,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_double",
            "skill_confirmed": True,
            "payload_json": dumps_json(
                {"condition_flags": {"response_defense_success": True}}
            ),
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["operation"] == "multiply_layers"
    assert payload["effect_operation_results"][0]["layers_before"] == 3
    assert payload["effect_operation_results"][0]["layers_after"] == 6
    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "existing_starfall")
        assert instance is not None
        assert instance.layers == 6


def test_dynamic_apply_effect_uses_existing_layers(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """动态层数可读取目标已有状态层数，缺失时不会假造。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_dynamic", layers=1)
        skill = session.get(SkillDefinition, "skill_dynamic")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "dynamic_apply_effect",
                    "effect_id": "effect_starfall_mark",
                    "target": "enemy_side",
                    "layers_from": "existing_effect_layers",
                }
            ]
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="existing_starfall",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=2,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_dynamic",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["layers_before"] == 2
    assert payload["effect_operation_results"][0]["layers_after"] == 4


def test_dynamic_apply_effect_reads_opponent_effect_layers(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """以毒攻毒可读取敌方中毒层数，并按倍率转成己方魔攻增益层数。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_poison_power", layers=1)
        session.add_all([_poison_definition(), _magic_attack_up_definition()])
        session.flush()
        skill = session.get(SkillDefinition, "skill_poison_power")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "dynamic_apply_effect",
                    "effect_id": "effect_magic_attack_up_layered",
                    "target": "self",
                    "layers_from": "opponent_existing_effect_layers",
                    "source_effect_id": "effect_poison",
                    "layers_multiplier": 3,
                    "timing": "on_skill_use",
                }
            ]
        )
        session.add(
            BattleEffectInstance(
                instance_id="enemy_poison",
                battle_id="battle_ops",
                effect_id="effect_poison",
                category="abnormal",
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=2,
                is_active=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_poison_power",
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    result = payload["effect_operation_results"][0]
    assert result["status"] == "executed"
    assert result["layers_after"] == 6
    with session_factory() as session:
        instance = session.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_magic_attack_up_layered",
                BattleEffectInstance.owner_side == "self",
                BattleEffectInstance.owner_elf_id == "elf_self",
                BattleEffectInstance.is_active.is_(True),
            )
        ).first()
        assert instance is not None
        assert instance.layers == 6


def test_resource_change_from_effect_layers_gains_energy(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """冰封这类分支可按敌方当前异常层数回复能量。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_freeze_energy", layers=1)
        session.get(BattleElfState, "state_self").energy = 1
        session.add(
            EffectDefinition(
                effect_id="effect_freeze",
                effect_name="冻结",
                category="abnormal",
                polarity="negative",
                display_group="abnormal",
                display_priority=1,
                owner_scope="elf",
                target_scope="single_elf",
                attach_target_type="elf",
                stack_rule="add_layers",
            )
        )
        session.flush()
        skill = session.get(SkillDefinition, "skill_freeze_energy")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "resource_change_from_effect_layers",
                    "source_effect_id": "effect_freeze",
                    "source_target": "enemy_side",
                    "resource_type": "energy",
                    "change_type": "gain",
                    "value_per_layer": 1,
                    "target": "actor_side",
                }
            ]
        )
        session.add(
            BattleEffectInstance(
                instance_id="enemy_freeze",
                battle_id="battle_ops",
                effect_id="effect_freeze",
                category="abnormal",
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=3,
                is_active=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_freeze_energy",
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    result = payload["effect_operation_results"][0]
    assert result["operation"] == "resource_change_from_effect_layers"
    assert result["source_layers"] == 3
    assert result["value"] == 3
    with session_factory() as session:
        state = session.get(BattleElfState, "state_self")
        assert state is not None
        assert state.energy == 4
        resource_event = session.scalar(
            select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_id == "battle_ops",
                ResourceChangeEvent.resource_type == "energy",
            )
        )
        assert resource_event is not None
        assert resource_event.value == 3


def test_clear_effects_supports_failed_response_condition(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """倾泻可用 response_defense_success=false 触发防御应对失败分支。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_clear_marks", layers=1)
        skill = session.get(SkillDefinition, "skill_clear_marks")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "clear_effects",
                    "target": "field",
                    "categories": ["mark"],
                    "condition": "response_defense_failed",
                }
            ]
        )
        session.add(
            BattleEffectInstance(
                instance_id="self_mark",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=1,
                is_active=True,
            )
        )
        session.add(
            BattleEffectInstance(
                instance_id="enemy_mark",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=2,
                is_active=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_clear_marks",
            "payload_json": dumps_json(
                {"condition_flags": {"response_defense_success": False}}
            ),
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    result = payload["effect_operation_results"][0]
    assert result["operation"] == "clear_effects"
    assert result["status"] == "executed"
    assert len(result["removed_effects"]) == 2
    with session_factory() as session:
        assert session.get(BattleEffectInstance, "self_mark").is_active is False
        assert session.get(BattleEffectInstance, "enemy_mark").is_active is False


def test_change_weather_replaces_existing_weather(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """change_weather 会清掉旧天气并施加新天气。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_weather", layers=1)
        session.add(_weather_definition("weather_rain", "雨天"))
        session.add(_weather_definition("weather_blizzard", "暴风雪"))
        skill = session.get(SkillDefinition, "skill_weather")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "change_weather",
                    "effect_id": "weather_blizzard",
                    "target": "field",
                    "layers": 1,
                }
            ]
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="existing_rain",
                battle_id="battle_ops",
                effect_id="weather_rain",
                category="weather",
                owner_scope="field",
                field_id="main",
                layers=1,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "skill_id": "skill_weather",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["operation"] == "change_weather"
    assert payload["effect_operation_results"][0]["removed_effects"][0]["effect_id"] == (
        "weather_rain"
    )
    with session_factory() as session:
        rain = session.get(BattleEffectInstance, "existing_rain")
        assert rain is not None
        assert rain.is_active is False
        blizzard = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "weather_blizzard",
            )
        )
        assert blizzard is not None
        assert blizzard.is_active is True


def test_resource_change_and_remove_effect_share_skill_event(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """资源变化和移除状态都挂在同一个 skill_use 主事件下。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_cleanup", layers=1)
        skill = session.get(SkillDefinition, "skill_cleanup")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "resource_change",
                    "target": "enemy_side",
                    "resource_type": "hp",
                    "change_type": "damage",
                    "value_type": "value",
                    "value": 50,
                },
                {
                    "op_type": "remove_effect",
                    "effect_id": "effect_starfall_mark",
                    "target": "enemy_side",
                },
            ]
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="existing_starfall",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=2,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_cleanup",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    body = response.json()
    payload = loads_json(body["payload_json"], {})
    assert [item["operation"] for item in payload["effect_operation_results"]] == [
        "resource_change",
        "remove_effect",
    ]
    with session_factory() as session:
        enemy = session.get(BattleElfState, "state_enemy")
        assert enemy is not None
        assert enemy.current_hp_value == 450
        resource_event = session.scalar(
            select(ResourceChangeEvent).where(ResourceChangeEvent.battle_id == "battle_ops")
        )
        assert resource_event is not None
        assert resource_event.battle_event_id == body["event_id"]
        instance = session.get(BattleEffectInstance, "existing_starfall")
        assert instance is not None
        assert instance.is_active is False


def test_manual_clear_effect_layers_requires_selected_instances(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """手动消层只按玩家指定的状态实例扣层，不由后端自动挑选。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_unused", layers=1)
        session.add(
            BattleEffectInstance(
                instance_id="existing_starfall",
                battle_id="battle_ops",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=5,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.EFFECT_DISPEL.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "payload_json": dumps_json(
                {
                    "manual_effect_operations": [
                        {
                            "op_type": "clear_effect_layers",
                            "target": "enemy_side",
                            "selected_effect_instance_layers": [
                                {"instance_id": "existing_starfall", "layers": 3}
                            ],
                        }
                    ]
                }
            ),
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    result = payload["effect_operation_results"][0]
    assert result["operation"] == "clear_effect_layers"
    assert result["changed_effects"][0]["layers_before"] == 5
    assert result["changed_effects"][0]["layers_after"] == 2
    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "existing_starfall")
        assert instance is not None
        assert instance.layers == 2
        assert instance.is_active is True


def test_clear_effects_by_polarity_and_multiply_positive_layers(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """可按极性清除状态，也可对正面状态执行层数翻倍。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_polarity", layers=1)
        session.add(_positive_definition("effect_power_up", "威力增加", max_layers=5))
        skill = session.get(SkillDefinition, "skill_polarity")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "multiply_layers_by_polarity",
                    "target": "actor_side",
                    "polarity": "positive",
                    "multiplier": 2,
                }
            ]
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="existing_power_up",
                battle_id="battle_ops",
                effect_id="effect_power_up",
                category="skill_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=3,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_polarity",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "existing_power_up")
        assert instance is not None
        assert instance.layers == 5

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.EFFECT_DISPEL.value,
            "actor_side": "enemy",
            "actor_elf_id": "elf_enemy",
            "target_side": "self",
            "target_elf_id": "elf_self",
            "payload_json": dumps_json(
                {
                    "manual_effect_operations": [
                        {"op_type": "clear_effects", "target": "self", "polarity": "positive"}
                    ]
                }
            ),
        },
    )

    assert response.status_code == 201
    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "existing_power_up")
        assert instance is not None
        assert instance.is_active is False


def test_heal_from_damage_dealt_rounds_down(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """按伤害吸血时，回复值向下取整。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_lifesteal", layers=1)
        self_state = session.get(BattleElfState, "state_self")
        assert self_state is not None
        self_state.current_hp_value = 100
        self_state.current_hp_percent = 20
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.EFFECT_TRIGGER.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "payload_json": dumps_json(
                {
                    "damage_value": 33,
                    "manual_effect_operations": [
                        {
                            "op_type": "heal_from_damage_dealt",
                            "target": "actor_side",
                            "ratio": 0.5,
                        }
                    ],
                }
            ),
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    result = payload["effect_operation_results"][0]
    assert result["heal_value"] == 16
    assert result["rounding"] == "floor"
    with session_factory() as session:
        self_state = session.get(BattleElfState, "state_self")
        assert self_state is not None
        assert self_state.current_hp_value == 116


def test_convert_effect_transfers_layers_to_target_effect(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """convert_effect should remove the source effect and apply target layers."""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_convert", layers=1)
        session.add(_poison_definition())
        session.add(_poison_mark_definition())
        session.flush()
        skill = session.get(SkillDefinition, "skill_convert")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "convert_effect",
                    "from_effect_id": "effect_poison",
                    "to_effect_id": "effect_poison_mark",
                    "target": "enemy_side",
                }
            ]
        )
        session.add(
            BattleEffectInstance(
                instance_id="poison_enemy",
                battle_id="battle_ops",
                effect_id="effect_poison",
                category="abnormal",
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=3,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_convert",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    with session_factory() as session:
        poison = session.get(BattleEffectInstance, "poison_enemy")
        assert poison is not None
        assert poison.is_active is False
        mark = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_poison_mark",
            )
        )
        assert mark is not None
        assert mark.layers == 3


def test_trigger_status_damage_now_settles_burn_once(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """trigger_status_damage_now should create immediate status damage."""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_burn_now", layers=1)
        session.add(_burn_definition())
        session.flush()
        skill = session.get(SkillDefinition, "skill_burn_now")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "trigger_status_damage_now",
                    "effect_id": "effect_burn",
                    "target": "enemy_side",
                }
            ]
        )
        session.add(
            BattleEffectInstance(
                instance_id="burn_enemy",
                battle_id="battle_ops",
                effect_id="effect_burn",
                category="abnormal",
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=2,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_burn_now",
            "skill_confirmed": True,
        },
    )

    assert response.status_code == 201
    with session_factory() as session:
        damage_events = session.scalars(
            select(BattleEvent).where(
                BattleEvent.battle_id == "battle_ops",
                BattleEvent.event_type == BattleEventType.DAMAGE.value,
            )
        ).all()
        assert len(damage_events) == 1
        enemy = session.get(BattleElfState, "state_enemy")
        assert enemy is not None
        assert enemy.current_hp_value == 480


def test_switch_lock_records_conflict_without_blocking_switch(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """换宠锁定只写入规则冲突提示，不阻止 switch 接口执行。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_unused", layers=1)
        session.add(_elf("elf_self_2", "己方后备", ["水"]))
        session.flush()
        session.add(
            BattleElfState(
                state_id="state_self_2",
                battle_id="battle_ops",
                side="self",
                elf_id="elf_self_2",
                elf_name="己方后备",
                avatar="",
                panel_stats_json=dumps_json({"hp": 500}),
                current_hp_value=500,
                current_hp_percent=100.0,
                energy=0,
                is_active_elf=False,
                is_defeated=False,
                manual_override=True,
            )
        )
        session.add(_switch_lock_definition())
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="switch_lock_self",
                battle_id="battle_ops",
                effect_id="effect_switch_lock",
                category="action_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=1,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/switch",
        json={"side": "self", "elf_id": "elf_self_2", "turn_number": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["self_active_elf_id"] == "elf_self_2"
    with session_factory() as session:
        event = session.scalar(
            select(BattleEvent).where(
                BattleEvent.battle_id == "battle_ops",
                BattleEvent.event_type == BattleEventType.SWITCH_ELF.value,
            )
        )
        assert event is not None
        payload = loads_json(event.payload_json, {})
        assert payload["rule_conflicts"][0]["conflict_type"] == "switch_lock"


def test_conditional_branch_executes_child_operations(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """conditional_branch 满足条件时会执行子操作。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_branch", layers=1)
        skill = session.get(SkillDefinition, "skill_branch")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "conditional_branch",
                    "condition": "response_attack_success",
                    "operations": [
                        {
                            "op_type": "apply_effect",
                            "effect_id": "effect_starfall_mark",
                            "target": "enemy_side",
                            "layers": 2,
                        }
                    ],
                }
            ]
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/events",
        json={
            "turn_number": 1,
            "event_type": BattleEventType.SKILL_USE.value,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_branch",
            "skill_confirmed": True,
            "payload_json": dumps_json({"response_attack_success": True}),
        },
    )

    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    branch_result = payload["effect_operation_results"][0]
    assert branch_result["operation"] == "conditional_branch"
    assert branch_result["child_results"][0]["status"] == "executed"
    with session_factory() as session:
        instance = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_starfall_mark",
            )
        )
        assert instance is not None
        assert instance.layers == 2


def test_prepare_next_switch_in_resource_change_gives_new_elf_energy(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """下次切换入场效果可让新上场精灵获得能量，并只消费一次。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_power_up_next", layers=1)
        session.add(_elf("elf_self_2", "己方后备", ["水"]))
        session.flush()
        session.add(
            BattleElfState(
                state_id="state_self_2",
                battle_id="battle_ops",
                side="self",
                elf_id="elf_self_2",
                elf_name="己方后备",
                avatar="",
                panel_stats_json=dumps_json({"hp": 500}),
                current_hp_value=500,
                current_hp_percent=100.0,
                energy=0,
                is_active_elf=False,
                is_defeated=False,
                manual_override=True,
            )
        )
        skill = session.get(SkillDefinition, "skill_power_up_next")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "prepare_next_switch_in_effect",
                    "effect_type": "resource_change",
                    "target": "actor_side",
                    "resource_type": "energy",
                    "change_type": "gain",
                    "value": 8,
                    "max_value": 10,
                }
            ]
        )
        session.commit()

    skill_response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_power_up_next",
            "skill_confirmed": True,
        },
    )
    assert skill_response.status_code == 201

    switch_response = client.post(
        "/api/v1/battles/battle_ops/switch",
        json={"side": "self", "elf_id": "elf_self_2", "turn_number": 1},
    )
    assert switch_response.status_code == 200

    with session_factory() as session:
        new_state = session.get(BattleElfState, "state_self_2")
        assert new_state is not None
        assert new_state.energy == 8
        switch_event = session.scalar(
            select(BattleEvent).where(
                BattleEvent.battle_id == "battle_ops",
                BattleEvent.event_type == BattleEventType.SWITCH_ELF.value,
            )
        )
        assert switch_event is not None
        payload = loads_json(switch_event.payload_json, {})
        assert payload["pending_next_switch_in_results"][0]["status"] == "executed"


def test_resource_change_multi_target_restores_bench_allies(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """多目标资源变化只作用于场下队友。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_bench_energy", layers=1)
        session.add(_elf("elf_self_2", "己方后备", ["水"]))
        session.flush()
        session.add(
            BattleElfState(
                state_id="state_self_2",
                battle_id="battle_ops",
                side="self",
                elf_id="elf_self_2",
                elf_name="己方后备",
                avatar="",
                panel_stats_json=dumps_json({"hp": 500}),
                current_hp_value=500,
                current_hp_percent=100.0,
                energy=1,
                is_active_elf=False,
                is_defeated=False,
                manual_override=True,
            )
        )
        skill = session.get(SkillDefinition, "skill_bench_energy")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "resource_change_multi_target",
                    "target": "bench_allies",
                    "resource_type": "energy",
                    "change_type": "gain",
                    "value": 2,
                    "max_value": 10,
                }
            ]
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_bench_energy",
            "skill_confirmed": True,
        },
    )
    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["effect_operation_results"][0]["changed"][0]["after_value"] == 3
    with session_factory() as session:
        active_state = session.get(BattleElfState, "state_self")
        bench_state = session.get(BattleElfState, "state_self_2")
        assert active_state is not None and active_state.energy == 0
        assert bench_state is not None and bench_state.energy == 3


def test_swap_hp_percent_exchanges_life_ratios(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """生命比例互换会按双方最大生命重算当前 HP。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_swap_hp", layers=1)
        self_state = session.get(BattleElfState, "state_self")
        enemy_state = session.get(BattleElfState, "state_enemy")
        assert self_state is not None and enemy_state is not None
        self_state.current_hp_value = 100
        self_state.current_hp_percent = 20
        enemy_state.current_hp_value = 400
        enemy_state.current_hp_percent = 80
        skill = session.get(SkillDefinition, "skill_swap_hp")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [{"op_type": "swap_hp_percent", "target": "enemy_side"}]
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_swap_hp",
            "skill_confirmed": True,
        },
    )
    assert response.status_code == 201
    with session_factory() as session:
        self_state = session.get(BattleElfState, "state_self")
        enemy_state = session.get(BattleElfState, "state_enemy")
        assert self_state is not None and self_state.current_hp_percent == 80
        assert self_state.current_hp_value == 400
        assert enemy_state is not None and enemy_state.current_hp_percent == 20
        assert enemy_state.current_hp_value == 100


def test_convert_effects_by_polarity_turns_positive_layers_into_poison(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """按极性转换会统计目标当前精灵正面状态总层数并转换成中毒。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_convert_positive", layers=1)
        session.add_all([_physical_attack_up_definition(), _poison_definition()])
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="positive_enemy",
                battle_id="battle_ops",
                effect_id="effect_physical_attack_up_layered",
                category="stat_modifier",
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=3,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        skill = session.get(SkillDefinition, "skill_convert_positive")
        assert skill is not None
        skill.effect_operations_json = dumps_json(
            [
                {
                    "op_type": "convert_effects_by_polarity",
                    "target": "enemy_side",
                    "from_polarity": "positive",
                    "to_effect_id": "effect_poison",
                }
            ]
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_convert_positive",
            "skill_confirmed": True,
        },
    )
    assert response.status_code == 201
    with session_factory() as session:
        source = session.get(BattleEffectInstance, "positive_enemy")
        assert source is not None and source.is_active is False
        poison = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_poison",
            )
        )
        assert poison is not None and poison.layers == 3


def test_elf_skill_use_count_state_multiplies_next_skill_energy_and_is_consumed(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """精灵侧“技能使用次数”状态会让下次任意技能等效多使用一次，并在使用后消耗。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_use_count", layers=1)
        session.add(_skill_use_count_definition())
        skill = session.get(SkillDefinition, "skill_use_count")
        assert skill is not None
        skill.skill_category = "magic"
        skill.base_energy_cost = 2
        session.add(
            BattleSkillSlot(
                slot_id="slot_use_count",
                battle_id="battle_ops",
                side="self",
                elf_id="elf_self",
                slot_index=0,
                skill_id="skill_use_count",
                current_energy_cost=2,
                current_power=50,
                manual_override=True,
            )
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="effect_use_count_next_skill",
                battle_id="battle_ops",
                effect_id="effect_skill_use_count_up_switch_clear",
                category="skill_modifier",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=1,
                remaining_uses=1,
                is_active=True,
                applied_turn=1,
                last_updated_turn=1,
                recognition_source="manual_input",
                recognition_confidence=1.0,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_use_count",
            "skill_confirmed": True,
        },
    )
    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["skill_runtime"]["effective_use_count"] == 2
    assert payload["skill_runtime"]["effective_energy_cost"] == 4
    assert payload["skill_runtime"]["consumed_skill_modifier_effects"][0]["effect_instance_id"] == (
        "effect_use_count_next_skill"
    )
    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "effect_use_count_next_skill")
        assert instance is not None
        assert instance.is_active is False
        assert instance.remaining_uses == 0


def test_persistent_skill_slot_use_count_modifier_multiplies_that_skill_energy(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """“本技能使用次数永久+1”应挂在技能槽上，只影响该技能。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_battle_with_starfall_skill(session, skill_id="skill_use_count", layers=1)
        session.add(_skill_slot_use_count_definition())
        session.add(_elf("elf_self_2", "己方后备", ["水"]))
        session.flush()
        session.add(
            BattleElfState(
                state_id="state_self_2",
                battle_id="battle_ops",
                side="self",
                elf_id="elf_self_2",
                elf_name="己方后备",
                avatar="",
                panel_stats_json=dumps_json({"hp": 500}),
                current_hp_value=500,
                current_hp_percent=100.0,
                energy=0,
                is_active_elf=False,
                is_defeated=False,
                manual_override=True,
            )
        )
        skill = session.get(SkillDefinition, "skill_use_count")
        assert skill is not None
        skill.skill_category = "magic"
        skill.base_energy_cost = 2
        skill.damage_rule_json = dumps_json(
            {
                "manual_review": {
                    "future_hooks": [
                        {
                            "status": "executable",
                            "trigger": "switch_out",
                            "hook_type": "persistent_skill_use_count_modifier",
                            "target": "source_skill",
                            "use_count_delta": 1,
                        }
                    ]
                }
            }
        )
        session.add(
            BattleSkillSlot(
                slot_id="slot_use_count",
                battle_id="battle_ops",
                side="self",
                elf_id="elf_self",
                slot_index=0,
                skill_id="skill_use_count",
                current_energy_cost=2,
                current_power=50,
                manual_override=True,
            )
        )
        session.commit()

    switch_out = client.post(
        "/api/v1/battles/battle_ops/switch",
        json={"side": "self", "elf_id": "elf_self_2", "turn_number": 1},
    )
    assert switch_out.status_code == 200
    with session_factory() as session:
        use_count = session.scalar(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == "battle_ops",
                BattleEffectInstance.effect_id == "effect_skill_slot_use_count_up_persistent",
                BattleEffectInstance.owner_skill_slot_id == "slot_use_count",
                BattleEffectInstance.is_active.is_(True),
            )
        )
        assert use_count is not None and use_count.layers == 1

    switch_back = client.post(
        "/api/v1/battles/battle_ops/switch",
        json={"side": "self", "elf_id": "elf_self", "turn_number": 1},
    )
    assert switch_back.status_code == 200
    state_response = client.get("/api/v1/battles/battle_ops/state")
    assert state_response.status_code == 200
    skill_slots = state_response.json()["skill_slots"]
    slot_payload = next(item for item in skill_slots if item["slot_id"] == "slot_use_count")
    assert slot_payload["skill_slot_effects"][0]["effect_id"] == (
        "effect_skill_slot_use_count_up_persistent"
    )
    assert slot_payload["skill_slot_effects"][0]["layers"] == 1

    response = client.post(
        "/api/v1/battles/battle_ops/skill-events",
        json={
            "turn_number": 1,
            "actor_side": "self",
            "actor_elf_id": "elf_self",
            "target_side": "enemy",
            "target_elf_id": "elf_enemy",
            "skill_id": "skill_use_count",
            "skill_confirmed": True,
        },
    )
    assert response.status_code == 201
    payload = loads_json(response.json()["payload_json"], {})
    assert payload["skill_runtime"]["effective_use_count"] == 2
    assert payload["skill_runtime"]["effective_energy_cost"] == 4

def test_skill_operation_importer_updates_by_skill_name_and_can_rollback(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """技能操作导入器按 skill_name 更新，调用方 rollback 时不会落库。"""
    _client, session_factory = api_client
    rows = [
        {
            "skill_name": "超维投射",
            "operations": [
                {
                    "op_type": "apply_effect",
                    "effect_id": "effect_starfall_mark",
                    "target": "enemy_side",
                    "layers": 4,
                }
            ],
        },
        {
            "skill_name": "星轨裂变",
            "operations": [
                {
                    "op_type": "apply_effect",
                    "effect_id": "effect_starfall_mark",
                    "target": "enemy_side",
                    "layers": 2,
                }
            ],
        },
    ]
    with session_factory() as session:
        session.add(_skill("skill_projection", "超维投射"))
        session.add(_skill("skill_split", "星轨裂变"))
        session.commit()

    with session_factory() as session:
        summary = import_skill_effect_operations(session, rows)
        assert summary["updated"] == 2
        assert session.get(SkillDefinition, "skill_projection").effect_operations_json is not None
        session.rollback()

    with session_factory() as session:
        assert session.get(SkillDefinition, "skill_projection").effect_operations_json is None
        summary = import_skill_effect_operations(session, rows)
        session.commit()
        assert summary["updated"] == 2

    with session_factory() as session:
        operations = loads_json(
            session.get(SkillDefinition, "skill_split").effect_operations_json,
            [],
        )
        assert operations[0]["layers"] == 2


def _seed_battle_with_starfall_skill(
    session: Session,
    *,
    skill_id: str,
    layers: int,
    condition: str = "always",
) -> None:
    """构造一场带星陨技能操作的测试战斗。"""
    session.add(
        Battle(
            battle_id="battle_ops",
            phase=BattlePhase.BATTLE.value,
            turn_number=1,
            self_active_elf_id="elf_self",
            enemy_active_elf_id="elf_enemy",
        )
    )
    session.add_all(
        [
            _elf("elf_self", "己方测试精灵", ["火"]),
            _elf("elf_enemy", "敌方测试精灵", ["草"]),
        ]
    )
    session.flush()
    session.add(
        BattleElfState(
            state_id="state_self",
            battle_id="battle_ops",
            side="self",
            elf_id="elf_self",
            elf_name="己方测试精灵",
            avatar="",
            panel_stats_json=dumps_json({"hp": 500}),
            current_hp_value=500,
            current_hp_percent=100.0,
            energy=0,
            is_active_elf=True,
            is_defeated=False,
            manual_override=True,
        )
    )
    session.add(
        BattleElfState(
            state_id="state_enemy",
            battle_id="battle_ops",
            side="enemy",
            elf_id="elf_enemy",
            elf_name="敌方测试精灵",
            avatar="",
            panel_stats_json=dumps_json({"hp": 500}),
            current_hp_value=500,
            current_hp_percent=100.0,
            energy=0,
            is_active_elf=True,
            is_defeated=False,
            manual_override=True,
        )
    )
    session.add(_starfall_definition())
    session.add(
        _skill(
            skill_id,
            "星陨测试技能",
            operations=[
                {
                    "op_type": "apply_effect",
                    "effect_id": "effect_starfall_mark",
                    "target": "enemy_side",
                    "layers": layers,
                    "condition": condition,
                    "timing": "on_skill_use",
                }
            ],
        )
    )
    session.flush()


def _elf(elf_id: str, elf_name: str, element_types: list[str]) -> ElfDefinition:
    """构造精灵定义。"""
    return ElfDefinition(
        elf_id=elf_id,
        elf_name=elf_name,
        avatar="",
        element_types_json=dumps_json(element_types),
        base_hp_talent=100,
        base_physical_attack_talent=100,
        base_physical_defense_talent=100,
        base_magic_attack_talent=100,
        base_magic_defense_talent=100,
        base_speed_talent=100,
    )


def _skill(
    skill_id: str,
    skill_name: str,
    operations: list[dict] | None = None,
) -> SkillDefinition:
    """构造技能定义。"""
    return SkillDefinition(
        skill_id=skill_id,
        skill_name=skill_name,
        element_type="幻",
        skill_category="status",
        base_power=None,
        base_energy_cost=0,
        priority_modifier=0,
        effect_operations_json=dumps_json(operations) if operations is not None else None,
    )


def _starfall_definition() -> EffectDefinition:
    """构造星陨印记定义。"""
    return EffectDefinition(
        effect_id="effect_starfall_mark",
        effect_name="星陨印记",
        category="mark",
        polarity="negative",
        display_group="mark",
        display_priority=220,
        owner_scope="side",
        target_scope="side",
        attach_target_type="side",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_removed",
        clear_on_switch=False,
        formula_hooks_json=dumps_json(["post_attack_trigger_damage"]),
        resource_modifier_json=dumps_json(
            {
                "settlement_type": "post_attack",
                "damage_kind": "attack",
                "element_type": "幻",
                "uses_type_effectiveness": True,
            }
        ),
        special_rule_id="starfall_damage",
    )


def _physical_attack_up_definition() -> EffectDefinition:
    """构造力量增效使用的物攻层数状态。"""
    return EffectDefinition(
        effect_id="effect_physical_attack_up_layered",
        effect_name="物攻增加",
        category="stat_modifier",
        polarity="positive",
        display_group="stat_modifier_layered",
        display_priority=300,
        owner_scope="elf",
        target_scope="single",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=True,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_switch_or_cleanse",
        clear_on_switch=True,
        clear_by_stat_clear=True,
        stat_modifier_json=dumps_json(
            {
                "modifier_type": "stat_stage",
                "modifiers": [
                    {
                        "modifier_type": "stat_stage",
                        "stat": "physical_attack",
                        "value_type": "percent_add",
                        "value_per_layer": 0.1,
                    }
                ],
            }
        ),
    )


def _poison_definition() -> EffectDefinition:
    """构造中毒状态定义。"""
    return EffectDefinition(
        effect_id="effect_poison",
        effect_name="中毒",
        category="abnormal",
        polarity="negative",
        display_group="abnormal",
        display_priority=110,
        owner_scope="elf",
        target_scope="single_elf",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_removed",
        clear_on_switch=True,
    )


def _poison_mark_definition() -> EffectDefinition:
    """构造中毒印记状态定义。"""
    return EffectDefinition(
        effect_id="effect_poison_mark",
        effect_name="中毒印记",
        category="mark",
        polarity="negative",
        display_group="mark",
        display_priority=120,
        owner_scope="side",
        target_scope="side",
        attach_target_type="side",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_removed",
        clear_on_switch=False,
    )


def _burn_definition() -> EffectDefinition:
    """构造灼烧状态定义。"""
    return EffectDefinition(
        effect_id="effect_burn",
        effect_name="灼烧",
        category="abnormal",
        polarity="negative",
        display_group="abnormal",
        display_priority=100,
        owner_scope="elf",
        target_scope="single_elf",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_removed",
        clear_on_switch=True,
        formula_hooks_json=dumps_json(["end_turn_status_damage"]),
        resource_modifier_json=dumps_json(
            {
                "settlement_type": "end_turn",
                "damage_kind": "percent_max_hp",
                "percent_per_layer": 0.02,
                "element_type": "火",
                "uses_type_effectiveness": True,
            }
        ),
        special_rule_id="burn_status_damage",
    )


def _magic_attack_up_definition() -> EffectDefinition:
    """构造以毒攻毒使用的魔攻层数状态。"""
    return EffectDefinition(
        effect_id="effect_magic_attack_up_layered",
        effect_name="魔攻增加",
        category="stat_modifier",
        polarity="positive",
        display_group="stat_modifier_layered",
        display_priority=300,
        owner_scope="elf",
        target_scope="single",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=True,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_switch_or_cleanse",
        clear_on_switch=True,
        clear_by_stat_clear=True,
        stat_modifier_json=dumps_json(
            {
                "modifier_type": "stat_stage",
                "modifiers": [
                    {
                        "modifier_type": "stat_stage",
                        "stat": "magic_attack",
                        "value_type": "percent_add",
                        "value_per_layer": 0.1,
                    }
                ],
            }
        ),
    )


def _weather_definition(effect_id: str, effect_name: str) -> EffectDefinition:
    """构造天气定义。"""
    return EffectDefinition(
        effect_id=effect_id,
        effect_name=effect_name,
        category="weather",
        polarity="neutral",
        display_group="weather",
        display_priority=300,
        owner_scope="field",
        target_scope="field",
        attach_target_type="field",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=1,
        stack_rule="replace",
        duration_type="turns",
        default_duration_turns=7,
        clear_on_switch=False,
        clear_by_weather_replace=True,
        conflict_group="weather",
        conflict_policy="replace_old",
    )


def _positive_definition(
    effect_id: str,
    effect_name: str,
    *,
    max_layers: int | None = None,
) -> EffectDefinition:
    """构造可叠层正面状态定义。"""
    return EffectDefinition(
        effect_id=effect_id,
        effect_name=effect_name,
        category="skill_modifier",
        polarity="positive",
        display_group="skill_modifier",
        display_priority=410,
        owner_scope="elf",
        target_scope="single_elf",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=max_layers,
        stack_rule="add_layers",
        duration_type="until_removed",
        clear_on_switch=True,
        clear_by_stat_clear=True,
    )


def _switch_lock_definition() -> EffectDefinition:
    """构造换宠锁定状态定义。"""
    return EffectDefinition(
        effect_id="effect_switch_lock",
        effect_name="换宠锁定",
        category="action_modifier",
        polarity="negative",
        display_group="action_modifier",
        display_priority=500,
        owner_scope="elf",
        target_scope="single_elf",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=1,
        stack_rule="replace",
        duration_type="until_removed",
        clear_on_switch=True,
        action_modifier_json=dumps_json({"switch_lock": True}),
        special_rule_id="switch_lock",
    )


def _skill_use_count_definition() -> EffectDefinition:
    """构造技能使用次数状态定义。"""
    return EffectDefinition(
        effect_id="effect_skill_use_count_up_switch_clear",
        effect_name="技能使用次数",
        category="skill_modifier",
        polarity="positive",
        display_group="skill_modifier",
        display_priority=502,
        owner_scope="elf",
        target_scope="single_elf",
        attach_target_type="elf",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_switch_or_removed",
        default_duration_uses=1,
        clear_on_switch=True,
        clear_by_skill_specific=True,
        formula_hooks_json=dumps_json(["skill_modifier"]),
        skill_modifier_json=dumps_json(
            {
                "modifier_type": "use_count_delta",
                "use_count_delta_per_layer": 1,
            }
        ),
    )


def _skill_slot_use_count_definition() -> EffectDefinition:
    """构造本技能使用次数持久修正状态定义。"""
    return EffectDefinition(
        effect_id="effect_skill_slot_use_count_up_persistent",
        effect_name="本技能使用次数增加",
        category="skill_modifier",
        polarity="positive",
        display_group="skill_modifier",
        display_priority=503,
        owner_scope="skill_slot",
        target_scope="single_skill_slot",
        attach_target_type="skill_slot",
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        max_layers=None,
        stack_rule="add_layers",
        duration_type="until_removed",
        clear_on_switch=False,
        clear_by_skill_specific=True,
        formula_hooks_json=dumps_json(["skill_modifier"]),
        skill_modifier_json=dumps_json(
            {
                "modifier_type": "use_count_delta",
                "use_count_delta_per_layer": 1,
            }
        ),
    )
