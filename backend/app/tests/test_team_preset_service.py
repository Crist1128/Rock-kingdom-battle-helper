"""配队预设服务测试。"""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models import static as _static_models  # noqa: F401
from app.models.battle import BattleElfState
from app.models.static import (
    ElfDefinition,
    NatureDefinition,
    PlayerElfBuild,
    PlayerElfBuildSkill,
    SkillDefinition,
)
from app.schemas.battle import BattleCreate, LineupInput
from app.schemas.team_preset import TeamPresetCreate, TeamPresetUpdate
from app.services.battle_service import BattleService
from app.services.player_build_service import PlayerElfBuildService
from app.services.team_preset_service import TeamPresetService
from app.utils.json import dumps_json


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


def test_create_self_team_preset_with_build_slots(
    session_factory: sessionmaker[Session],
) -> None:
    """己方配队保存 build_id，并在输出中冗余展示精灵名和配置名。"""
    with session_factory() as session:
        _seed_rules(session)

        result = TeamPresetService(session).create_preset(
            TeamPresetCreate(
                preset_name="己方测试队",
                side_usage="self",
                source_type="custom",
                slots=[
                    {"slot_index": 0, "elf_id": "elf_alpha", "build_id": "build_alpha",
                     "bloodline": "火"},
                    {"slot_index": 1, "elf_id": "elf_beta", "build_id": "build_beta"},
                ],
            )
        )

        assert result.preset_name == "己方测试队"
        assert result.side_usage == "self"
        assert [slot.slot_index for slot in result.slots] == [0, 1]
        assert result.slots[0].elf_name == "甲"
        assert result.slots[0].build_name == "甲配置"
        assert result.slots[0].bloodline == "火"


def test_create_enemy_popular_team_without_build_id(
    session_factory: sessionmaker[Session],
) -> None:
    """敌方热门阵容可以只保存 elf_id，不需要己方配置。"""
    with session_factory() as session:
        _seed_rules(session)

        result = TeamPresetService(session).create_preset(
            TeamPresetCreate(
                preset_name="敌方热门队",
                side_usage="enemy",
                source_type="popular",
                slots=[
                    {"slot_index": 0, "elf_id": "elf_alpha"},
                    {"slot_index": 1, "elf_id": "elf_beta"},
                ],
            )
        )

        assert result.source_type == "popular"
        assert [slot.build_id for slot in result.slots] == [None, None]


def test_self_team_requires_matching_build_elf(
    session_factory: sessionmaker[Session],
) -> None:
    """己方配队槽位中的 build_id 必须属于同一个 elf_id。"""
    with session_factory() as session:
        _seed_rules(session)

        with pytest.raises(ValueError, match="build_id 与 elf_id 不一致"):
            TeamPresetService(session).create_preset(
                TeamPresetCreate(
                    preset_name="错误配队",
                    side_usage="self",
                    source_type="custom",
                    slots=[{"slot_index": 0, "elf_id": "elf_beta", "build_id": "build_alpha"}],
                )
            )


def test_deleted_build_stays_playable_only_through_original_preset(
    session_factory: sessionmaker[Session],
) -> None:
    """旧配队保留删除前的培养与技能，不能用裸 ID 或无关配队重新引用。"""
    with session_factory() as session:
        _seed_rules(session)
        teams = TeamPresetService(session)
        builds = PlayerElfBuildService(session)
        battles = BattleService(session)
        slot = {"slot_index": 0, "elf_id": "elf_alpha", "build_id": "build_alpha"}
        session.get(PlayerElfBuild, "build_alpha").final_stats_json = dumps_json({"hp": 321})
        session.add(SkillDefinition(
            skill_id="s1", skill_name="测试", element_type="fire", skill_category="physical"
        ))
        session.flush()
        session.add(PlayerElfBuildSkill(build_id="build_alpha", slot_index=0, skill_id="s1"))
        payload = TeamPresetCreate(preset_name="保留队", slots=[slot])
        original = teams.create_preset(payload)
        other = teams.create_preset(TeamPresetCreate(preset_name="其他队"))
        builds.delete_build("build_alpha")
        assert builds.list_builds("elf_alpha") == []
        with pytest.raises(ValueError, match="己方配置不存在"):
            teams.create_preset(payload)
        update = TeamPresetUpdate(preset_name="调整顺序", slots=[dict(slot, slot_index=3)])
        with pytest.raises(ValueError, match="己方配置不存在"):
            teams.update_preset(other.preset_id, update)
        saved = teams.update_preset(original.preset_id, update).slots[0]
        assert saved.build_retained and saved.build_bloodline == "火"
        assert saved.build_name == "甲配置"

        battle_id = battles.create_battle(BattleCreate()).battle_id
        lineup = LineupInput(elves=[
            {"side": "self", "elf_id": "elf_alpha", "build_id": "build_alpha",
             "is_active_elf": True},
            {"side": "enemy", "elf_id": "elf_beta", "is_active_elf": True},
        ])
        for source in (None, other.preset_id):
            lineup.elves[0].source_preset_id = source
            with pytest.raises(ValueError, match="己方配置不存在"):
                battles.setup_lineup(battle_id, lineup)
            session.rollback()
        lineup.elves[0].source_preset_id = original.preset_id
        battles.setup_lineup(battle_id, lineup)
        battles.start_battle(battle_id)
        state = session.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert state.current_hp_value == 321 and state.bloodline == "火"
        assert state.nature_id == "nature_test" and '"s1"' in state.skill_ids_json
        assert state.source_build_id == "build_alpha"
        teams.delete_preset(original.preset_id)
        assert not teams.references_build(original.preset_id, "elf_alpha", "build_alpha")


def _seed_rules(session: Session) -> None:
    session.add_all(
        [
            ElfDefinition(
                elf_id="elf_alpha",
                elf_name="甲",
                avatar="",
                element_types_json=dumps_json(["fire"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
            ElfDefinition(
                elf_id="elf_beta",
                elf_name="乙",
                avatar="",
                element_types_json=dumps_json(["water"]),
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            ),
            NatureDefinition(
                nature_id="nature_test",
                nature_name="测试",
                positive_stat="speed",
                positive_multiplier=1.2,
                negative_stat="physical_attack",
                negative_multiplier=0.9,
                neutral_multiplier=1.0,
            ),
            PlayerElfBuild(
                build_id="build_alpha",
                build_name="甲配置",
                elf_id="elf_alpha",
                nature_id="nature_test",
                individual_talent_distribution_json=dumps_json({}),
                final_stats_json=dumps_json({}),
            ),
            PlayerElfBuild(
                build_id="build_beta",
                build_name="乙配置",
                elf_id="elf_beta",
                nature_id="nature_test",
                individual_talent_distribution_json=dumps_json({}),
                final_stats_json=dumps_json({}),
            ),
        ]
    )
    session.commit()
