"""最小回合推进 API 测试。"""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.router import api_router
from app.core.enums import BattleEventType, BattlePhase
from app.db.base import Base
from app.db.session import get_db
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import estimate as _estimate_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.battle import Battle, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.estimate import EnemyPanelEstimate
from app.models.event import BattleEvent, DamageEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import (
    EffectDefinition,
    ElfDefinition,
    SkillDefinition,
    TypeEffectivenessRule,
)
from app.utils.json import dumps_json, loads_json


@pytest.fixture()
def api_client() -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    """创建隔离的回合 API 测试客户端。"""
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
    with session_factory() as session:
        session.add_all(
            [
                Battle(
                    battle_id="battle_1",
                    phase=BattlePhase.BATTLE.value,
                    turn_number=3,
                ),
                Battle(
                    battle_id="preparation_battle",
                    phase=BattlePhase.PREPARATION.value,
                    turn_number=0,
                ),
            ]
        )
        session.commit()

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


def test_mana_correction_is_current_turn_only(api_client):
    client, _ = api_client
    root = "/api/v1/battles/battle_1"
    data = dict(event_type="mana_set", target_side="self", turn_number=3)
    for invalid in (True, -1, 5, "1", 1.5):
        response = client.post(root + "/events", json={
            **data, "payload_json": dumps_json({"mana": invalid}),
        })
        assert response.status_code == 400
    data["payload_json"] = dumps_json({"mana": 1, "mana_losses": [{"side": "enemy", "amount": 4}]})
    assert client.post(root + "/events", json={**data, "turn_number": 2}).status_code == 400
    response = client.post(root + "/events", json=data)
    assert response.status_code == 201
    event = response.json()
    assert event["snapshot_id"] and loads_json(event["payload_json"]) == {"mana": 1}
    assert client.get(root + "/state").json()["mana"] == {"self": 1, "enemy": 4}
    assert client.post(root + "/events/" + event["event_id"] + "/void", json={}).is_success
    assert client.get(root + "/state").json()["mana"] == {"self": 4, "enemy": 4}


def test_end_turn_creates_event_snapshot_and_advances_turn(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """结束回合应写入 turn_end 事件、创建快照并推进回合号。"""
    client, session_factory = api_client

    response = client.post("/api/v1/battles/battle_1/turns/end", json={"notes": "结束第 3 回合"})

    assert response.status_code == 200
    body = response.json()
    assert body["ended_turn_number"] == 3
    assert body["next_turn_number"] == 4
    assert body["settlement_status"] == "settled"
    assert body["settlement_events"] == []
    assert body["battle"]["turn_number"] == 4
    assert body["battle_event"]["event_type"] == BattleEventType.TURN_END.value
    assert body["battle_event"]["turn_number"] == 3
    assert body["snapshot_id"]

    with session_factory() as session:
        battle = session.get(Battle, "battle_1")
        assert battle is not None
        assert battle.turn_number == 4
        assert battle.current_snapshot_id == body["snapshot_id"]
        event = session.scalar(
            select(BattleEvent).where(BattleEvent.event_type == BattleEventType.TURN_END.value)
        )
        assert event is not None
        assert event.snapshot_id == body["snapshot_id"]
        snapshot = session.get(BattleEffectSnapshot, body["snapshot_id"])
        assert snapshot is not None
        assert snapshot.turn_number == 4
        assert snapshot.source_event_id == event.event_id


@pytest.mark.parametrize("ended_turn,expected_status,defeat_voided", [
    (3, None, False), (4, "revived", False), (4, None, True),
])
def test_immortal_revives_after_fourth_end_turn_from_defeat(
    api_client: tuple[TestClient, sessionmaker[Session]],
    ended_turn: int,
    expected_status: str | None,
    defeat_voided: bool,
) -> None:
    """力竭回合的回合末计为第一次，第四次后满血满能量复活。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_immortal")
        battle = session.get(Battle, "battle_immortal")
        battle.turn_number = ended_turn
        self_elf = session.get(ElfDefinition, "elf_self")
        self_elf.forms_json = dumps_json({
            "ability": {"name": "不朽", "description": "力竭4回合后复活。"},
        })
        session.flush()
        state = session.scalar(select(_battle_models.BattleElfState).where(
            _battle_models.BattleElfState.battle_id == "battle_immortal",
            _battle_models.BattleElfState.elf_id == "elf_self",
        ))
        state.current_hp_value = 0
        state.current_hp_percent = 0
        state.energy = 2
        state.is_defeated = True
        session.add(BattleEvent(
            event_id="event_immortal_defeat",
            battle_id="battle_immortal",
            turn_number=1,
            event_type=BattleEventType.DAMAGE.value,
            actor_side="enemy",
            actor_elf_id="elf_enemy",
            target_side="self",
            target_elf_id="elf_self",
            is_voided=defeat_voided,
            payload_json=dumps_json({
                "mana_losses": [{"side": "self", "elf_id": "elf_self", "amount": 1}],
            }),
        ))
        session.add(ResourceChangeEvent(
            event_id="resource_immortal_defeat",
            battle_id="battle_immortal",
            battle_event_id="event_immortal_defeat",
            resource_type="hp",
            change_type="damage",
            source_side="enemy",
            source_elf_id="elf_enemy",
            target_side="self",
            target_elf_id="elf_self",
            value_type="value",
            value=500,
            before_value=500,
            after_value=0,
            confidence=1.0,
            manual_override=False,
        ))
        session.commit()

    response = client.post("/api/v1/battles/battle_immortal/turns/end", json={})
    assert response.status_code == 200
    with session_factory() as session:
        state = session.scalar(select(_battle_models.BattleElfState).where(
            _battle_models.BattleElfState.battle_id == "battle_immortal",
            _battle_models.BattleElfState.elf_id == "elf_self",
        ))
        end_event = session.scalar(select(BattleEvent).where(
            BattleEvent.battle_id == "battle_immortal",
            BattleEvent.event_type == BattleEventType.TURN_END.value,
        ))
        assert state is not None and end_event is not None
        payload = loads_json(end_event.payload_json, {})
        revivals = payload["immortal_revivals"]
        if expected_status:
            assert revivals == [{
                "status": "revived", "side": "self", "elf_id": "elf_self",
                "defeat_turn": 1, "turns_counted": 4,
                "hp_before": 0, "hp_after": 500,
                "energy_before": 2, "energy_after": 10,
                "is_active_elf": True,
            }]
            assert state.is_defeated is False
            assert state.current_hp_value == 500
            assert state.current_hp_percent == 100
            assert state.energy == 10
            resources = list(session.scalars(select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_event_id == end_event.event_id,
            )))
            assert {(row.resource_type, row.after_value) for row in resources} == {
                ("hp", 500), ("energy", 10),
            }
            from app.services.event_replay_service import EventReplayService

            EventReplayService(session).replay_from_event(
                "battle_immortal", end_event.event_id,
            )
            session.refresh(state)
            assert state.is_defeated is False
            assert state.current_hp_value == 500
            assert state.energy == 10
        else:
            assert revivals == []
            assert state.is_defeated is True
            assert state.current_hp_value == 0
            assert state.energy == 2


def test_star_land_goodness_switches_in_first_eligible_lineup_order(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """星地善良扫描阵容顺序，完整复用换入与离场事件路径。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_star_land_order")
        battle = session.get(Battle, "battle_star_land_order")
        battle.turn_number = 2
        session.flush()
        active = session.scalar(select(_battle_models.BattleElfState).where(
            _battle_models.BattleElfState.battle_id == battle.battle_id,
            _battle_models.BattleElfState.side == "self",
            _battle_models.BattleElfState.is_active_elf.is_(True),
        ))
        assert active is not None
        active.energy = 0
        active.last_switch_turn = 0
        active.lineup_order = 0
        session.add(_effect_definition(
            effect_id="effect_star_land_clear_on_switch",
            effect_name="引电",
            resource_rule={"settlement_type": "none"},
        ))
        session.flush()
        session.add(BattleEffectInstance(
            instance_id="instance_star_land_clear_on_switch",
            battle_id=battle.battle_id,
            effect_id="effect_star_land_clear_on_switch",
            category="abnormal",
            owner_scope="elf",
            owner_side="self",
            owner_elf_id="elf_self",
            layers=1,
            is_active=True,
            applied_turn=1,
            manual_override=True,
        ))
        session.add_all([
            ElfDefinition(
                elf_id="elf_star_land_late",
                elf_name="后位星地善良",
                avatar="",
                element_types_json=dumps_json(["光"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
                forms_json=dumps_json({"ability": {"name": "星地善良"}}),
            ),
            ElfDefinition(
                elf_id="elf_star_land_first",
                elf_name="先位星地善良",
                avatar="",
                element_types_json=dumps_json(["光"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
                forms_json=dumps_json({"ability": {"name": "星地善良"}}),
            ),
            ElfDefinition(
                elf_id="elf_star_land_defeated",
                elf_name="已战败的前位星地善良",
                avatar="",
                element_types_json=dumps_json(["光"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
                forms_json=dumps_json({"ability": {"name": "星地善良"}}),
            ),
        ])
        session.flush()
        late = _elf_state(
            battle_id=battle.battle_id, side="self", elf_id="elf_star_land_late",
            hp=500, is_active_elf=False,
        )
        late.lineup_order = 4
        first = _elf_state(
            battle_id=battle.battle_id, side="self", elf_id="elf_star_land_first",
            hp=500, is_active_elf=False,
        )
        first.lineup_order = 2
        defeated = _elf_state(
            battle_id=battle.battle_id, side="self", elf_id="elf_star_land_defeated",
            hp=0, is_active_elf=False,
        )
        defeated.is_defeated = True
        defeated.lineup_order = 1
        session.add_all([late, first, defeated])
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_star_land_order/turns/end", json={},
    )
    assert response.status_code == 200
    with session_factory() as session:
        battle = session.get(Battle, "battle_star_land_order")
        assert battle.self_active_elf_id == "elf_star_land_first"
        end = session.scalar(select(BattleEvent).where(
            BattleEvent.battle_id == battle.battle_id,
            BattleEvent.event_type == BattleEventType.TURN_END.value,
        ))
        assert end is not None
        summary = loads_json(end.payload_json, {})["star_land_switches"]
        assert len(summary) == 1
        assert summary[0]["status"] == "switched"
        assert summary[0]["leaving_elf_id"] == "elf_self"
        assert summary[0]["incoming_elf_id"] == "elf_star_land_first"
        assert summary[0]["lineup_order"] == 2
        switch = session.get(BattleEvent, summary[0]["switch_event_id"])
        assert switch is not None
        switch_payload = loads_json(switch.payload_json, {})
        assert switch_payload["trigger_trait"] == "星地善良"
        assert switch_payload["forced_switch"] is True
        assert switch_payload["trait_results"] is not None
        effect = session.get(BattleEffectInstance, "instance_star_land_clear_on_switch")
        assert effect is not None and effect.is_active is False
        from app.services.event_replay_service import EventReplayService

        EventReplayService(session).replay_from_event(battle.battle_id, end.event_id)
        session.refresh(battle)
        assert battle.self_active_elf_id == "elf_star_land_first"


def test_star_land_goodness_cannot_force_out_a_same_turn_entry(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """同回合手动换入的零能量精灵受全局强制离场保护。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_star_land_entry_protection")
        battle = session.get(Battle, "battle_star_land_entry_protection")
        battle.turn_number = 2
        session.add_all([
            ElfDefinition(
                elf_id="elf_zero_entry",
                elf_name="零能量新入场",
                avatar="",
                element_types_json=dumps_json(["光"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
            ElfDefinition(
                elf_id="elf_star_land_protector",
                elf_name="星地善良替补",
                avatar="",
                element_types_json=dumps_json(["光"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
                forms_json=dumps_json({"ability": {"name": "星地善良"}}),
            ),
        ])
        session.flush()
        zero = _elf_state(
            battle_id=battle.battle_id, side="self", elf_id="elf_zero_entry",
            hp=500, is_active_elf=False,
        )
        zero.energy = 0
        zero.lineup_order = 1
        protector = _elf_state(
            battle_id=battle.battle_id, side="self", elf_id="elf_star_land_protector",
            hp=500, is_active_elf=False,
        )
        protector.lineup_order = 2
        session.add_all([zero, protector])
        session.commit()

    switch_response = client.post(
        "/api/v1/battles/battle_star_land_entry_protection/switch",
        json={"side": "self", "elf_id": "elf_zero_entry"},
    )
    assert switch_response.status_code == 200
    response = client.post(
        "/api/v1/battles/battle_star_land_entry_protection/turns/end", json={},
    )
    assert response.status_code == 200
    with session_factory() as session:
        battle = session.get(Battle, "battle_star_land_entry_protection")
        assert battle.self_active_elf_id == "elf_zero_entry"
        event = session.scalar(select(BattleEvent).where(
            BattleEvent.battle_id == battle.battle_id,
            BattleEvent.event_type == BattleEventType.TURN_END.value,
        ))
        assert event is not None
        assert loads_json(event.payload_json, {})["star_land_switches"] == [{
            "status": "protected",
            "side": "self",
            "leaving_elf_id": "elf_zero_entry",
            "entry_turn": 2,
            "reason": "cannot_force_leave_on_entry_turn",
        }]


def test_refraction_damage_event_freezes_confirmed_skill_set_effects(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """折射伤害事件保留其图鉴效果来源，敌方未知槽不参与推断。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_refraction_preview")
        session.flush()
        actor = session.scalar(select(_battle_models.BattleElfState).where(
            _battle_models.BattleElfState.battle_id == "battle_refraction_preview",
            _battle_models.BattleElfState.side == "self",
        ))
        assert actor is not None
        skills = [
            ("skill_refraction", "折射", "光"),
            ("skill_fire", "火系招式", "火"),
            ("skill_grass", "草系招式", "草"),
            ("skill_dark", "恶系招式", "恶系"),
        ]
        session.add_all([
            SkillDefinition(
                skill_id=skill_id,
                skill_name=name,
                element_type=element,
                skill_category="magic",
                raw_description="造成魔伤。",
                base_power=50,
                base_energy_cost=1,
                priority_modifier=0,
            )
            for skill_id, name, element in skills
        ])
        session.flush()
        session.add_all([
            BattleSkillSlot(
                slot_id=f"slot_{skill_id}",
                battle_id="battle_refraction_preview",
                side="self",
                elf_id="elf_self",
                slot_index=index,
                skill_id=skill_id,
            )
            for index, (skill_id, _name, _element) in enumerate(skills)
        ])
        actor.confirmed_skill_ids_json = dumps_json([row[0] for row in skills])
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_refraction_preview/damage-events",
        json={
            "attacker_side": "self",
            "attacker_elf_id": "elf_self",
            "defender_side": "enemy",
            "defender_elf_id": "elf_enemy",
            "skill_id": "skill_refraction",
            "skill_confirmed": True,
            "damage_display_type": "single_damage",
            "damage_value": 20,
        },
    )
    assert response.status_code == 201
    event_payload = loads_json(response.json()["battle_event"]["payload_json"], {})
    effects = event_payload["entry_damage_bonus"]["skill_set_effects"]
    assert effects["status"] == "resolved"
    assert [row["element_type"] for row in effects["effects"]] == ["grass", "fire", "dark"]
    assert [row["effect"] for row in effects["effects"]] == [
        "回复生命 15%", "灼烧 4 层", "吸血 30%",
    ]


def test_turn_start_applies_transmission_and_records_order(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """开局自动应用技能/特性传动，并在 turn_start 事件中保留前后顺序。"""
    client, session_factory = api_client
    with session_factory() as session:
        session.add(
            Battle(
                battle_id="transmission_battle",
                phase=BattlePhase.PREPARATION.value,
                turn_number=1,
                self_active_elf_id="transmission_elf",
                enemy_active_elf_id="unknown_enemy",
            )
        )
        session.add_all(
            [
                ElfDefinition(
                    elf_id="transmission_elf",
                    elf_name="传动测试精灵",
                    avatar="",
                    element_types_json=dumps_json(["机械"]),
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                    forms_json=dumps_json(
                        {"ability": {"name": "向心力", "description": "1号位技能获得传动1。"}}
                    ),
                ),
                ElfDefinition(
                    elf_id="unknown_enemy",
                    elf_name="未知敌方",
                    avatar="",
                    element_types_json=dumps_json(["机械"]),
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                ),
            ]
        )
        session.add_all(
            [
                SkillDefinition(
                    skill_id=f"transmission_skill_{index}",
                    skill_name="主轴" if index == 3 else f"传动技能{index}",
                    element_type="机械",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=1,
                    priority_modifier=0,
                    raw_description="无传动",
                )
                for index in range(4)
            ]
        )
        session.flush()
        session.add_all(
            [
                BattleSkillSlot(
                    slot_id=f"transmission_slot_{index}",
                    battle_id="transmission_battle",
                    side="self",
                    elf_id="transmission_elf",
                    slot_index=index,
                    skill_id=f"transmission_skill_{index}",
                )
                for index in range(4)
            ]
        )
        session.commit()

    response = client.post("/api/v1/battles/transmission_battle/start", json={})

    assert response.status_code == 200
    with session_factory() as session:
        slots = list(
            session.scalars(
                select(BattleSkillSlot)
                .where(BattleSkillSlot.battle_id == "transmission_battle")
                .order_by(BattleSkillSlot.slot_index)
            ).all()
        )
        assert [slot.skill_id for slot in slots] == [
            "transmission_skill_1",
            "transmission_skill_0",
            "transmission_skill_2",
            "transmission_skill_3",
        ]
        event = session.scalar(
            select(BattleEvent).where(
                BattleEvent.battle_id == "transmission_battle",
                BattleEvent.event_type == BattleEventType.TURN_START.value,
            )
        )
        assert event is not None
        payload = loads_json(event.payload_json, {})
        self_report, enemy_report = payload["turn_start_transmission"]
        assert self_report["status"] == "applied"
        assert self_report["initial_order"] == [f"transmission_slot_{i}" for i in range(4)]
        assert self_report["final_order"] == [
            "transmission_slot_1",
            "transmission_slot_0",
            "transmission_slot_2",
            "transmission_slot_3",
        ]
        assert enemy_report["status"] == "skipped"


def test_end_turn_settles_burn_damage_and_layer_change(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """结束回合会自动结算 P0 灼烧伤害，并按规则把层数减半。"""
    client, session_factory = api_client
    with session_factory() as session:
        session.add(
            Battle(
                battle_id="battle_settle",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                self_active_elf_id="elf_self",
            )
        )
        session.add(
            ElfDefinition(
                elf_id="elf_self",
                elf_name="测试精灵",
                avatar="",
                element_types_json=dumps_json(["草"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        session.add(
            _effect_definition(
                effect_id="effect_burn",
                effect_name="灼烧",
                resource_rule={
                    "settlement_type": "end_turn",
                    "damage_kind": "status",
                    "percent_of": "target_max_hp",
                    "percent_per_layer": 0.02,
                    "element_type": "火",
                    "uses_type_effectiveness": True,
                    "after_settlement": {"layer_change": "halve_floor"},
                },
            )
        )
        session.flush()
        session.add(
            _elf_state(
                battle_id="battle_settle",
                side="self",
                elf_id="elf_self",
                hp=500,
            )
        )
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_burn",
                battle_id="battle_settle",
                effect_id="effect_burn",
                category="abnormal",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=10,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post("/api/v1/battles/battle_settle/turns/end", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["settlement_status"] == "settled"
    assert body["battle"]["turn_number"] == 2
    assert body["settlement_events"][0]["effect_id"] == "effect_burn"
    assert body["settlement_events"][0]["damage_value"] == 100
    assert body["settlement_events"][0]["layers_before"] == 10
    assert body["settlement_events"][0]["layers_after"] == 5

    with session_factory() as session:
        state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_settle",
                _battle_models.BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.current_hp_value == 400
        assert state.current_hp_percent == 80.0

        instance = session.get(BattleEffectInstance, "effect_instance_burn")
        assert instance is not None
        assert instance.layers == 5
        assert instance.is_active is True

        damage_event = session.scalar(
            select(DamageEvent).where(DamageEvent.battle_id == "battle_settle")
        )
        assert damage_event is not None
        assert damage_event.damage_value == 100
        assert damage_event.special_formula_id == "effect_burn"
        assert damage_event.formula_context_json is not None

        resource_event = session.scalar(
            select(ResourceChangeEvent).where(ResourceChangeEvent.battle_id == "battle_settle")
        )
        assert resource_event is not None
        assert resource_event.change_type == "damage"
        assert resource_event.value == 100

        effect_change = session.scalar(
            select(EffectChangeEvent).where(EffectChangeEvent.battle_id == "battle_settle")
        )
        assert effect_change is not None
        assert effect_change.change_type == "settlement_layer_change"


def test_end_turn_skips_status_damage_when_manual_status_damage_recorded(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """同回合已手动录入灼烧伤害时，结束回合只做层数衰减，不重复扣血。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_manual_status_then_end")
        session.add(
            _effect_definition(
                effect_id="effect_burn",
                effect_name="灼烧",
                resource_rule={
                    "settlement_type": "end_turn",
                    "damage_kind": "status",
                    "percent_of": "target_max_hp",
                    "percent_per_layer": 0.02,
                    "element_type": "火",
                    "uses_type_effectiveness": True,
                    "after_settlement": {"layer_change": "halve_floor"},
                },
            )
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_manual_burn",
                battle_id="battle_manual_status_then_end",
                effect_id="effect_burn",
                category="abnormal",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=10,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    manual_response = client.post(
        "/api/v1/battles/battle_manual_status_then_end/damage-events",
        json={
            "turn_number": 1,
            "attacker_side": "enemy",
            "attacker_elf_id": "elf_enemy",
            "defender_side": "self",
            "defender_elf_id": "elf_self",
            "formula_type": "status",
            "effect_id": "effect_burn",
            "effect_layers": 10,
            "damage_display_type": "single_damage",
            "damage_value": 100,
            "sync_observation": False,
        },
    )
    assert manual_response.status_code == 201

    response = client.post("/api/v1/battles/battle_manual_status_then_end/turns/end", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["battle"]["turn_number"] == 2
    assert body["settlement_events"][0]["effect_id"] == "effect_burn"
    assert body["settlement_events"][0]["status"] == "manual_damage_already_recorded"
    assert body["settlement_events"][0]["damage_skipped"] is True
    assert body["settlement_events"][0]["damage_value"] is None
    assert body["settlement_events"][0]["layers_before"] == 10
    assert body["settlement_events"][0]["layers_after"] == 5

    with session_factory() as session:
        state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_manual_status_then_end",
                _battle_models.BattleElfState.side == "self",
                _battle_models.BattleElfState.elf_id == "elf_self",
            )
        )
        assert state is not None
        assert state.current_hp_value == 400
        assert state.current_hp_percent == 80.0

        instance = session.get(BattleEffectInstance, "effect_instance_manual_burn")
        assert instance is not None
        assert instance.layers == 5

        damage_events = list(
            session.scalars(
                select(DamageEvent).where(
                    DamageEvent.battle_id == "battle_manual_status_then_end"
                )
            ).all()
        )
        assert len(damage_events) == 1
        assert damage_events[0].manual_override is True


@pytest.mark.parametrize(
    ("effect_id", "effect_name", "element_type", "percent_per_layer", "layers", "expected_delta"),
    [
        ("effect_burn", "灼烧", "火", 0.02, 1, 2.0),
        ("effect_poison", "中毒", "毒", 0.03, 2, 6.0),
    ],
)
def test_end_turn_settles_status_percent_when_enemy_max_hp_unknown(
    api_client: tuple[TestClient, sessionmaker[Session]],
    effect_id: str,
    effect_name: str,
    element_type: str,
    percent_per_layer: float,
    layers: int,
    expected_delta: float,
) -> None:
    """敌方最大生命未知时，灼烧/中毒仍应按百分比扣减当前生命百分比。"""
    client, session_factory = api_client
    with session_factory() as session:
        session.add(
            Battle(
                battle_id="battle_unknown_hp_status",
                phase=BattlePhase.BATTLE.value,
                turn_number=1,
                enemy_active_elf_id="elf_enemy",
            )
        )
        session.add(
            ElfDefinition(
                elf_id="elf_enemy",
                elf_name="敌方未知血量精灵",
                avatar="",
                element_types_json=dumps_json(["草"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        session.add(
            _effect_definition(
                effect_id=effect_id,
                effect_name=effect_name,
                resource_rule={
                    "settlement_type": "end_turn",
                    "damage_kind": "status",
                    "percent_of": "target_max_hp",
                    "percent_per_layer": percent_per_layer,
                    "element_type": element_type,
                    "uses_type_effectiveness": True,
                    "after_settlement": {"layer_change": "unchanged"},
                },
            )
        )
        session.flush()
        state = _elf_state(
            battle_id="battle_unknown_hp_status",
            side="enemy",
            elf_id="elf_enemy",
            hp=500,
        )
        state.panel_stats_json = dumps_json(
            {
                "hp": None,
                "physical_attack": None,
                "physical_defense": None,
                "magic_attack": None,
                "magic_defense": None,
                "speed": None,
            }
        )
        state.current_hp_value = None
        session.add(state)
        session.add(
            BattleEffectInstance(
                instance_id=f"effect_instance_unknown_{effect_id}",
                battle_id="battle_unknown_hp_status",
                effect_id=effect_id,
                category="abnormal",
                owner_scope="elf",
                owner_side="enemy",
                owner_elf_id="elf_enemy",
                layers=layers,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post("/api/v1/battles/battle_unknown_hp_status/turns/end", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["settlement_status"] == "settled"
    assert body["settlement_events"][0]["percent_only"] is True
    assert body["settlement_events"][0]["hp_percent_delta"] == expected_delta
    with session_factory() as session:
        state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_unknown_hp_status",
                _battle_models.BattleElfState.elf_id == "elf_enemy",
            )
        )
        assert state is not None
        assert state.current_hp_value is None
        assert state.current_hp_percent == 100.0 - expected_delta
        damage_event = session.scalar(
            select(DamageEvent).where(DamageEvent.battle_id == "battle_unknown_hp_status")
        )
        assert damage_event is not None
        assert damage_event.damage_value is None
        assert damage_event.hp_percent_delta == expected_delta
        resource_event = session.scalar(
            select(ResourceChangeEvent).where(
                ResourceChangeEvent.battle_id == "battle_unknown_hp_status"
            )
        )
        assert resource_event is not None
        assert resource_event.value_type == "percent"
        assert resource_event.value == expected_delta


def test_status_damage_event_records_effect_observation_and_type_multiplier(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """手动录入灼烧/中毒等状态结算伤害时，应按属性克制写入 HP 反推证据。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_status_damage_observation")
        session.add(
            _effect_definition(
                effect_id="effect_burn",
                effect_name="灼烧",
                resource_rule={
                    "settlement_type": "end_turn",
                    "damage_kind": "status",
                    "percent_of": "target_max_hp",
                    "percent_per_layer": 0.02,
                    "element_type": "火",
                    "uses_type_effectiveness": True,
                    "after_settlement": {"layer_change": "halve_floor"},
                },
            )
        )
        session.add(
            TypeEffectivenessRule(
                attack_element_type="火",
                defense_element_type="草",
                multiplier=2.0,
            )
        )
        session.flush()
        enemy_state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_status_damage_observation",
                _battle_models.BattleElfState.side == "enemy",
                _battle_models.BattleElfState.elf_id == "elf_enemy",
            )
        )
        assert enemy_state is not None
        enemy_state.panel_stats_json = dumps_json(
            {
                "hp": None,
                "physical_attack": None,
                "physical_defense": None,
                "magic_attack": None,
                "magic_defense": None,
                "speed": None,
            }
        )
        enemy_state.current_hp_value = None
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_status_damage_observation/damage-events",
        json={
            "turn_number": 1,
            "attacker_side": "self",
            "attacker_elf_id": "elf_self",
            "defender_side": "enemy",
            "defender_elf_id": "elf_enemy",
            "formula_type": "status",
            "effect_id": "effect_burn",
            "effect_layers": 1,
            "damage_display_type": "single_damage",
            "damage_value": 20,
            "hp_percent_before": 100,
            "hp_percent_after": 96,
            "sync_observation": True,
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["inference_result"]["estimate_updated"] is True
    context = loads_json(body["damage_event"]["formula_context_json"], {})
    assert context["formula_type"] == "status"
    assert context["effect_id"] == "effect_burn"
    assert context["skill_element_type"] == "火"
    assert context["type_multiplier"] == "2.0"
    with session_factory() as session:
        enemy_state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_status_damage_observation",
                _battle_models.BattleElfState.side == "enemy",
                _battle_models.BattleElfState.elf_id == "elf_enemy",
            )
        )
        assert enemy_state is not None
        assert enemy_state.current_hp_value is None
        assert enemy_state.current_hp_percent == 96
        estimate = session.scalar(
            select(EnemyPanelEstimate).where(
                EnemyPanelEstimate.battle_id == "battle_status_damage_observation",
                EnemyPanelEstimate.elf_id == "elf_enemy",
            )
        )
        assert estimate is not None
        constraints = loads_json(estimate.stat_constraints_json, {})
        assert constraints["hp"]["integer_min"] == 500
        assert constraints["hp"]["integer_max"] == 524


@pytest.mark.parametrize("layers,holder,remaining,damage", [
    (2, None, 0, 50), (5, "self", 3, 218), (5, "enemy", 0, 218),
])
def test_damage_event_triggers_starfall_and_estimate_observation(
    api_client: tuple[TestClient, sessionmaker[Session]],
    layers: int, holder: str | None, remaining: int, damage: int,
) -> None:
    """攻击后星陨会生成额外伤害事件，并把伤害写入实时估计。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_starfall", enemy_hp=500)
        if holder:
            from app.battle_engine.lifecycle import STARWATCH
            from app.models.static import ElfDefinition

            session.get(ElfDefinition, "elf_" + holder).forms_json = dumps_json({
                "ability": {"description": STARWATCH},
            })
        session.add(
            SkillDefinition(
                skill_id="skill_fire",
                skill_name="火系测试技能",
                element_type="火",
                skill_category="physical",
                base_power=50,
                base_energy_cost=0,
                priority_modifier=0,
            )
        )
        session.add(
            _effect_definition(
                effect_id="effect_starfall_mark",
                effect_name="星陨印记",
                category="mark",
                owner_scope="side",
                hooks=["post_attack_trigger_damage"],
                resource_rule={
                    "settlement_type": "post_attack",
                    "damage_kind": "attack",
                    "element_type": "幻",
                    "uses_type_effectiveness": True,
                    "affected_by_reduction": True,
                    "after_settlement": {"layer_change": "clear"},
                },
                special_rule_id="starfall_damage",
            )
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_starfall",
                battle_id="battle_starfall",
                effect_id="effect_starfall_mark",
                category="mark",
                owner_scope="side",
                owner_side="enemy",
                layers=layers,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_starfall/damage-events",
        json={
            "attacker_side": "self",
            "attacker_elf_id": "elf_self",
            "defender_side": "enemy",
            "defender_elf_id": "elf_enemy",
            "skill_id": "skill_fire",
            "skill_confirmed": True,
            "damage_display_type": "single_damage",
            "damage_value": 10,
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["post_settlement_events"][0]["effect_id"] == "effect_starfall_mark"
    assert body["post_settlement_events"][0]["damage_value"] == damage
    assert body["post_settlement_events"][0]["layers_after"] == remaining
    assert body["post_settlement_events"][0]["observation_result"]["status"] == "estimate_updated"

    with session_factory() as session:
        damage_events = list(
            session.scalars(
                select(DamageEvent)
                .where(DamageEvent.battle_id == "battle_starfall")
                .order_by(DamageEvent.created_at)
            ).all()
        )
        assert len(damage_events) == 2
        assert damage_events[1].damage_value == damage
        frozen = loads_json(damage_events[1].formula_context_json, {})
        assert frozen["effect_layers"] == layers
        if holder == "self":
            event = session.get(BattleEvent, damage_events[1].battle_event_id)
            assert loads_json(event.payload_json, {})["explanation"]["starfall_consumption"] == {
                "trait": "守望星", "damage_layers": 5, "consumed_layers": 2, "remaining_layers": 3,
            }
        assert damage_events[1].special_formula_id == "starfall_damage"

        state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_starfall",
                _battle_models.BattleElfState.elf_id == "elf_enemy",
            )
        )
        assert state is not None
        assert state.current_hp_value == 490 - damage

        instance = session.get(BattleEffectInstance, "effect_instance_starfall")
        assert instance is not None
        assert instance.is_active is bool(remaining)

        estimate = session.scalar(
            select(EnemyPanelEstimate).where(
                EnemyPanelEstimate.battle_id == "battle_starfall",
                EnemyPanelEstimate.elf_id == "elf_enemy",
            )
        )
        assert estimate is not None
        summary = loads_json(estimate.evidence_summary_json, [])
        assert summary[-1]["observation_type"] == "damage_value"


def test_gravity_deflect_response_triggers_all_starfall_layers_with_magic_attack(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """引力偏转应对成功用应对者魔攻触发星陨，并消费全部层数。"""
    from app.services.turn_settlement_service import TurnSettlementService

    _client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_gravity_deflect", enemy_hp=500)
        session.get(ElfDefinition, "elf_self").forms_json = dumps_json({
            "ability": {"description": "触发星陨印记时仅消耗一半层数，仍造成满层伤害。"},
        })
        session.add_all([
            SkillDefinition(
                skill_id="skill_gravity_deflect",
                skill_name="引力偏转",
                element_type="幻",
                skill_category="status",
                base_power=None,
                base_energy_cost=0,
                priority_modifier=0,
            ),
            _effect_definition(
                effect_id="effect_starfall_mark",
                effect_name="星陨印记",
                category="mark",
                owner_scope="side",
                hooks=["post_attack_trigger_damage"],
                resource_rule={
                    "settlement_type": "post_attack",
                    "damage_kind": "attack",
                    "element_type": "幻",
                    "uses_type_effectiveness": True,
                    "affected_by_reduction": True,
                    "after_settlement": {"layer_change": "clear"},
                },
                special_rule_id="starfall_damage",
            ),
        ])
        session.flush()
        session.add(BattleEffectInstance(
            instance_id="effect_instance_gravity_starfall",
            battle_id="battle_gravity_deflect",
            effect_id="effect_starfall_mark",
            category="mark",
            owner_scope="side",
            owner_side="enemy",
            layers=5,
            is_active=True,
            applied_turn=1,
            manual_override=True,
        ))
        session.flush()
        battle = session.get(Battle, "battle_gravity_deflect")
        result = TurnSettlementService(session).settle_response_starfall(
            battle=battle,
            turn_number=1,
            trigger_battle_event_id="event_gravity_response",
            actor_side="self",
            actor_elf_id="elf_self",
            target_side="enemy",
            target_elf_id="elf_enemy",
            trigger_skill_id="skill_gravity_deflect",
        )
        session.commit()

        assert len(result) == 1
        assert result[0]["status"] == "settled"
        assert result[0]["layers_after"] == 0
        damage = session.scalar(select(DamageEvent).where(
            DamageEvent.battle_id == "battle_gravity_deflect",
        ))
        assert damage is not None
        context = loads_json(damage.formula_context_json, {})
        assert context["trigger_skill_category"] == "magic"
        assert context["explicit_starfall_trigger"] is True
        assert context["effect_layers"] == 5
        instance = session.get(BattleEffectInstance, "effect_instance_gravity_starfall")
        assert instance is not None
        assert instance.layers == 0
        assert instance.is_active is False


def test_gravity_deflect_response_is_consumed_from_defense_event_api_flow(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """防御技能事件与后续攻击伤害事件联动时应自动结算引力偏转。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_gravity_api", enemy_hp=500)
        session.add_all([
            SkillDefinition(
                skill_id="skill_incoming",
                skill_name="敌方攻击",
                element_type="火",
                skill_category="physical",
                base_power=50,
                base_energy_cost=1,
                priority_modifier=0,
            ),
            SkillDefinition(
                skill_id="skill_gravity_api",
                skill_name="引力偏转",
                element_type="幻",
                skill_category="status",
                base_power=None,
                base_energy_cost=1,
                priority_modifier=0,
                raw_description="减伤80%，应对攻击：以魔法伤害触发敌方的星陨效果。",
                damage_rule_json=dumps_json({
                    "damage_type": "defense_modifier",
                    "damage_reduction": 0.8,
                    "active": True,
                    "response_rule": {"target": "attack"},
                }),
            ),
            _effect_definition(
                effect_id="effect_starfall_mark",
                effect_name="星陨印记",
                category="mark",
                owner_scope="side",
                hooks=["post_attack_trigger_damage"],
                resource_rule={
                    "settlement_type": "post_attack",
                    "damage_kind": "attack",
                    "element_type": "幻",
                    "uses_type_effectiveness": True,
                    "affected_by_reduction": True,
                    "after_settlement": {"layer_change": "clear"},
                },
                special_rule_id="starfall_damage",
            ),
        ])
        session.flush()
        session.add(BattleEvent(
            event_id="event_gravity_api_defense",
            battle_id="battle_gravity_api",
            turn_number=1,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side="self",
            actor_elf_id="elf_self",
            skill_id="skill_gravity_api",
            skill_confirmed=True,
            payload_json=dumps_json({"completed_use": {"element": "幻", "count": 1}}),
        ))
        session.add(BattleEffectInstance(
            instance_id="effect_instance_gravity_api_starfall",
            battle_id="battle_gravity_api",
            effect_id="effect_starfall_mark",
            category="mark",
            owner_scope="side",
            owner_side="enemy",
            layers=5,
            is_active=True,
            applied_turn=1,
            manual_override=True,
        ))
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_gravity_api/damage-events",
        json={
            "attacker_side": "enemy",
            "attacker_elf_id": "elf_enemy",
            "defender_side": "self",
            "defender_elf_id": "elf_self",
            "skill_id": "skill_incoming",
            "skill_confirmed": True,
            "damage_display_type": "single_damage",
            "damage_value": 10,
        },
    )

    assert response.status_code == 201
    body = response.json()
    effects = body["battle_event"]["payload_json"]
    effects = loads_json(effects, {})["post_damage_effect_operation_results"]
    starfall = next(row for row in effects if row.get("effect_id") == "effect_starfall_mark")
    assert starfall["status"] == "settled"
    assert starfall["layers_after"] == 0
    with session_factory() as session:
        instance = session.get(BattleEffectInstance, "effect_instance_gravity_api_starfall")
        assert instance is not None
        assert instance.layers == 0
        assert instance.is_active is False
        derived_damage = session.scalar(select(DamageEvent).where(
            DamageEvent.battle_id == "battle_gravity_api",
            DamageEvent.special_formula_id == "starfall_damage",
        ))
        assert derived_damage is not None
        context = loads_json(derived_damage.formula_context_json, {})
        assert context["trigger_skill_category"] == "magic"
        assert context["explicit_starfall_trigger"] is True


def test_damage_event_records_defense_skill_context(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """伤害事件应记录防御技能和应对结果，并把 defense_skill_id 接入规则解析。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_defense_context")
        session.add_all(
            [
                SkillDefinition(
                    skill_id="skill_fire",
                    skill_name="火系测试技能",
                    element_type="火",
                    skill_category="physical",
                    base_power=50,
                    base_energy_cost=0,
                    priority_modifier=0,
                ),
                SkillDefinition(
                    skill_id="skill_guard",
                    skill_name="防御测试技能",
                    element_type="普通",
                    skill_category="status",
                    base_power=None,
                    base_energy_cost=1,
                    priority_modifier=0,
                    damage_rule_json=dumps_json(
                        {
                            "damage_type": "defense_modifier",
                            "damage_reduction": 0.7,
                            "active": True,
                            "condition": "response_attack_success",
                        }
                    ),
                ),
            ]
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_defense_context/damage-events",
        json={
            "attacker_side": "self",
            "attacker_elf_id": "elf_self",
            "defender_side": "enemy",
            "defender_elf_id": "elf_enemy",
            "skill_id": "skill_fire",
            "skill_confirmed": True,
            "defense_skill_id": "skill_guard",
            "response_attack_success": True,
            "response_defense_success": False,
            "damage_display_type": "single_damage",
            "damage_value": 10,
        },
    )

    assert response.status_code == 201
    body = response.json()
    event_payload = loads_json(body["battle_event"]["payload_json"], {})
    assert event_payload["defense_skill_id"] == "skill_guard"
    assert event_payload["response_attack_success"] is True
    assert event_payload["response_defense_success"] is False

    context = loads_json(body["damage_event"]["formula_context_json"], {})
    assert context["defense_skill_id"] == "skill_guard"
    assert context["response_attack_success"] is True
    assert context["response_defense_success"] is False
    assert context["rule_resolution_enabled"] is True
    damage_reductions = context["rule_resolution_details"]["damage_reductions"]
    assert damage_reductions["items"][0]["source_id"] == "skill_guard"
    assert damage_reductions["items"][0]["reduction"] == "0.7"
    assert context["damage_reductions"] == ["0.7"]


def test_switch_in_settles_thorn_mark(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """切换入场会结算己方队伍侧棘刺印记。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_thorn", self_active_elf_id="elf_old")
        session.add(
            ElfDefinition(
                elf_id="elf_new",
                elf_name="新上场测试精灵",
                avatar="",
                element_types_json=dumps_json(["火"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        session.flush()
        session.add(
            _elf_state(
                battle_id="battle_thorn",
                side="self",
                elf_id="elf_new",
                hp=500,
                is_active_elf=False,
            )
        )
        session.add(
            _effect_definition(
                effect_id="effect_thorn_mark",
                effect_name="棘刺印记",
                category="mark",
                owner_scope="side",
                hooks=["switch_in_status_damage"],
                resource_rule={
                    "settlement_type": "switch_in",
                    "damage_kind": "true",
                    "percent_of": "target_max_hp",
                    "percent_per_layer": 0.06,
                    "uses_type_effectiveness": False,
                    "after_settlement": {"layer_change": "unchanged"},
                },
            )
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_thorn",
                battle_id="battle_thorn",
                effect_id="effect_thorn_mark",
                category="mark",
                owner_scope="side",
                owner_side="self",
                layers=2,
                is_active=True,
                applied_turn=1,
                manual_override=True,
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/battles/battle_thorn/switch",
        json={"side": "self", "elf_id": "elf_new"},
    )

    assert response.status_code == 200
    with session_factory() as session:
        new_state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_thorn",
                _battle_models.BattleElfState.elf_id == "elf_new",
            )
        )
        assert new_state is not None
        assert new_state.current_hp_value == 440
        damage_event = session.scalar(
            select(DamageEvent).where(DamageEvent.battle_id == "battle_thorn")
        )
        assert damage_event is not None
        assert damage_event.damage_value == 60


def test_switch_in_settles_thorn_mark_percent_when_max_hp_unknown(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """入场精灵最大生命未知时，棘刺印记仍应扣减生命百分比。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(
            session,
            battle_id="battle_thorn_unknown_hp",
            enemy_active_elf_id="elf_enemy_old",
        )
        session.add(
            ElfDefinition(
                elf_id="elf_enemy_new",
                elf_name="敌方新上场未知血量精灵",
                avatar="",
                element_types_json=dumps_json(["火"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        session.add(
            _effect_definition(
                effect_id="effect_thorn_mark",
                effect_name="棘刺印记",
                category="mark",
                owner_scope="side",
                hooks=["switch_in_status_damage"],
                resource_rule={
                    "settlement_type": "switch_in",
                    "damage_kind": "true",
                    "percent_of": "target_max_hp",
                    "percent_per_layer": 0.06,
                    "uses_type_effectiveness": False,
                    "after_settlement": {"layer_change": "unchanged"},
                },
            )
        )
        session.flush()
        unknown_state = _elf_state(
            battle_id="battle_thorn_unknown_hp",
            side="enemy",
            elf_id="elf_enemy_new",
            hp=500,
            is_active_elf=False,
        )
        unknown_state.panel_stats_json = dumps_json(
            {
                "hp": None,
                "physical_attack": None,
                "physical_defense": None,
                "magic_attack": None,
                "magic_defense": None,
                "speed": None,
            }
        )
        unknown_state.current_hp_value = None
        session.add(unknown_state)
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_thorn_unknown",
                battle_id="battle_thorn_unknown_hp",
                effect_id="effect_thorn_mark",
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
        "/api/v1/battles/battle_thorn_unknown_hp/switch",
        json={"side": "enemy", "elf_id": "elf_enemy_new"},
    )

    assert response.status_code == 200
    with session_factory() as session:
        new_state = session.scalar(
            select(_battle_models.BattleElfState).where(
                _battle_models.BattleElfState.battle_id == "battle_thorn_unknown_hp",
                _battle_models.BattleElfState.elf_id == "elf_enemy_new",
            )
        )
        assert new_state is not None
        assert new_state.current_hp_value is None
        assert new_state.current_hp_percent == 88.0
        damage_event = session.scalar(
            select(DamageEvent).where(DamageEvent.battle_id == "battle_thorn_unknown_hp")
        )
        assert damage_event is not None
        assert damage_event.damage_value is None
        assert damage_event.hp_percent_delta == 12.0


def test_end_turn_blizzard_applies_freeze_to_both_active_elves(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """暴风雪天气的回合末 apply_effect 会给双方当前上场精灵施加冻结。"""
    client, session_factory = api_client
    with session_factory() as session:
        _seed_two_active_elves(session, battle_id="battle_blizzard")
        session.add(
            _effect_definition(
                effect_id="effect_freeze",
                effect_name="冻结",
                resource_rule={
                    "settlement_type": "threshold",
                    "damage_kind": "threshold_defeat",
                    "threshold_percent_per_layer": 5,
                },
                hooks=["freeze_threshold_check"],
            )
        )
        session.add(
            _effect_definition(
                effect_id="weather_blizzard",
                effect_name="暴风雪",
                category="weather",
                owner_scope="field",
                hooks=["end_turn_apply_effect"],
                resource_rule={
                    "settlement_type": "end_turn",
                    "operation": "apply_effect",
                    "effect_id": "effect_freeze",
                    "target": "both_active_elves",
                    "layers": 2,
                },
            )
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="effect_instance_blizzard",
                battle_id="battle_blizzard",
                effect_id="weather_blizzard",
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

    response = client.post("/api/v1/battles/battle_blizzard/turns/end", json={})

    assert response.status_code == 200
    body = response.json()
    applied = [
        item for item in body["settlement_events"] if item.get("operation") == "apply_effect"
    ]
    assert len(applied) == 2
    assert {item["target_side"] for item in applied} == {"self", "enemy"}
    with session_factory() as session:
        freeze_instances = list(
            session.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == "battle_blizzard",
                    BattleEffectInstance.effect_id == "effect_freeze",
                )
            ).all()
        )
        assert len(freeze_instances) == 2
        assert {item.layers for item in freeze_instances} == {2}


def test_end_turn_rejects_non_battle_phase(
    api_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    """准备阶段不能结束回合。"""
    client, _session_factory = api_client

    response = client.post("/api/v1/battles/preparation_battle/turns/end", json={})

    assert response.status_code == 400


def _effect_definition(
    *,
    effect_id: str,
    effect_name: str,
    resource_rule: dict,
    category: str = "abnormal",
    owner_scope: str = "elf",
    hooks: list[str] | None = None,
    special_rule_id: str | None = None,
) -> EffectDefinition:
    """构造回合结算测试用的状态定义。"""
    return EffectDefinition(
        effect_id=effect_id,
        effect_name=effect_name,
        category=category,
        polarity="neutral" if category == "weather" else "negative",
        display_group=category,
        display_priority=100,
        owner_scope=owner_scope,
        target_scope="field" if owner_scope == "field" else "single_elf",
        attach_target_type=owner_scope,
        is_visible_icon=True,
        is_recognizable_by_icon=False,
        default_layers=1,
        stack_rule="replace" if owner_scope == "field" else "add_layers",
        duration_type="until_removed",
        clear_on_switch=owner_scope == "elf",
        formula_hooks_json=dumps_json(hooks or ["end_turn_status_damage"]),
        resource_modifier_json=dumps_json(resource_rule),
        special_rule_id=special_rule_id,
    )


def _elf_state(
    *,
    battle_id: str,
    side: str,
    elf_id: str,
    hp: int,
    is_active_elf: bool = True,
    physical_attack: int = 100,
    physical_defense: int = 100,
    magic_attack: int = 100,
    magic_defense: int = 100,
    speed: int = 100,
) -> _battle_models.BattleElfState:
    """构造测试精灵运行时状态。"""
    return _battle_models.BattleElfState(
        state_id=f"state_{battle_id}_{side}_{elf_id}",
        battle_id=battle_id,
        side=side,
        elf_id=elf_id,
        elf_name="测试精灵",
        avatar="",
        panel_stats_json=dumps_json(
            {
                "hp": hp,
                "physical_attack": physical_attack,
                "physical_defense": physical_defense,
                "magic_attack": magic_attack,
                "magic_defense": magic_defense,
                "speed": speed,
            }
        ),
        current_hp_value=hp,
        current_hp_percent=100.0,
        energy=0,
        active_effect_instance_ids_json=dumps_json([]),
        is_active_elf=is_active_elf,
        is_defeated=False,
        manual_override=True,
    )


def _seed_two_active_elves(
    session: Session,
    *,
    battle_id: str,
    self_active_elf_id: str = "elf_self",
    enemy_active_elf_id: str = "elf_enemy",
    self_hp: int = 500,
    enemy_hp: int = 500,
) -> None:
    """构造一场 battle 阶段、双方各一个上场精灵的测试战斗。"""
    session.add(
        Battle(
            battle_id=battle_id,
            phase=BattlePhase.BATTLE.value,
            turn_number=1,
            self_active_elf_id=self_active_elf_id,
            enemy_active_elf_id=enemy_active_elf_id,
        )
    )
    session.add_all(
        [
            ElfDefinition(
                elf_id=self_active_elf_id,
                elf_name="己方测试精灵",
                avatar="",
                element_types_json=dumps_json(["火"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
            ElfDefinition(
                elf_id=enemy_active_elf_id,
                elf_name="敌方测试精灵",
                avatar="",
                element_types_json=dumps_json(["草"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
        ]
    )
    session.flush()
    session.add(
        _elf_state(
            battle_id=battle_id,
            side="self",
            elf_id=self_active_elf_id,
            hp=self_hp,
            physical_attack=200,
        )
    )
    session.add(
        _elf_state(
            battle_id=battle_id,
            side="enemy",
            elf_id=enemy_active_elf_id,
            hp=enemy_hp,
            physical_defense=100,
            magic_defense=150,
        )
    )
