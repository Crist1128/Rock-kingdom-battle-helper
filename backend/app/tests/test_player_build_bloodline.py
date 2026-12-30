"""配置血脉的保存、继承与对局隔离。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.session import get_db
from app.main import create_app
from app.models.battle import BattleElfState
from app.models.static import ElfDefinition, PlayerElfBuild, SkillDefinition
from app.schemas.battle import BattleCreate, LineupElfInput, LineupInput
from app.schemas.player_build import (
    IndividualTalentInput,
    PlayerElfBuildCreate,
    PlayerElfBuildUpdate,
)
from app.services.battle_service import BattleService
from app.services.player_build_service import PlayerElfBuildService
from app.tests import test_team_preset_service as presets

session_factory = presets.session_factory


def test_build_api_write_failure_is_visible_and_retry_is_atomic(session_factory, caplog):
    """模拟有读取权限、写入失败的配置页，解除限制后原请求可重试。"""
    app = create_app()

    def isolated_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = isolated_db
    client = TestClient(app)
    url = "/api/v1/player-builds"
    payload = dict(elf_id="elf_alpha", nature_id="nature_test", build_name="私人配置名",
                   individual_talent_distribution={"hp": 10}, notes="私有备注")
    with session_factory() as db:
        presets._seed_rules(db)
        db.connection().exec_driver_sql("PRAGMA query_only=ON")
        db.commit()
    try:
        assert client.get(url).status_code == 200
        failure = client.post(url, json=payload)
        assert failure.status_code == 503
        assert "SQLITE_READONLY" in failure.json()["detail"]
        assert "SQLITE_READONLY" in caplog.text
        assert "私有备注" not in caplog.text + failure.text
        assert "私人配置名" not in caplog.text + failure.text
    finally:
        with session_factory() as db:
            db.connection().exec_driver_sql("PRAGMA query_only=OFF")
            db.commit()
    created = client.post(url, json=payload)
    assert created.status_code == 201
    assert created.json()["bloodline"] == "火"
    assert len(client.get(url).json()) == 3


def test_save_rolls_back_if_output_cannot_be_assembled(session_factory, monkeypatch):
    with session_factory() as db:
        presets._seed_rules(db)
        service = PlayerElfBuildService(db)

        def fail_read(build):
            raise RuntimeError("模拟回读失败")

        monkeypatch.setattr(service, "_to_out", fail_read)
        with pytest.raises(RuntimeError, match="回读失败"):
            service.create_build(PlayerElfBuildCreate(
                elf_id="elf_alpha", nature_id="nature_test",
                individual_talent_distribution=IndividualTalentInput(),
            ))
    with session_factory() as db:
        assert len(PlayerElfBuildService(db).list_builds()) == 2


def test_player_build_bloodline_defaults_and_can_be_overridden(session_factory) -> None:
    with session_factory() as db:
        presets._seed_rules(db)
        db.get(ElfDefinition, "elf_alpha").element_types_json = '["未知", "火", "wing"]'
        service = PlayerElfBuildService(db)
        payload = PlayerElfBuildCreate(
            elf_id="elf_alpha", nature_id="nature_test",
            individual_talent_distribution=IndividualTalentInput(),
        )
        assert service.create_build(payload).bloodline == "火"
        chosen = service.create_build(payload.model_copy(update={"bloodline": "恶"}))
        assert service.get_build(chosen.build_id).bloodline == "恶"
        edit = PlayerElfBuildUpdate(**payload.model_dump())
        edit.bloodline = "首领"
        assert service.update_build(chosen.build_id, edit).bloodline == "首领"
        edit.elf_id, edit.bloodline = "elf_beta", None
        assert service.update_build(chosen.build_id, edit).bloodline == "水"


@pytest.mark.parametrize(("saved", "override", "expected", "element"), [
    (None, None, "火", "fire"), ("恶", None, "恶", "dark"), ("恶", "草", "草", "grass"),
])
def test_lineup_inherits_build_and_creates_matching_wish(
    session_factory, saved, override, expected, element,
) -> None:
    with session_factory() as db:
        presets._seed_rules(db)
        db.get(PlayerElfBuild, "build_alpha").bloodline = saved
        service = BattleService(db)
        battle = service.create_battle(BattleCreate())
        service.setup_lineup(battle.battle_id, LineupInput(self_resonance="wish", elves=[
            LineupElfInput(side="self", elf_id="elf_alpha", build_id="build_alpha",
                           is_active_elf=True, bloodline=override),
            LineupElfInput(side="enemy", elf_id="elf_beta", is_active_elf=True),
        ]))
        lines = {state.side: state.bloodline for state in db.scalars(select(BattleElfState))}
        assert lines == {"self": expected, "enemy": None}
        assert db.get(SkillDefinition, f"core_wish_team_{element}") is not None
        assert PlayerElfBuildService(db).get_build("build_alpha").bloodline == (saved or "火")


def test_legacy_panel_is_corrected_only_on_read_and_new_lineup(session_factory):
    from app.utils.json import dumps_json, loads_json

    with session_factory() as db:
        presets._seed_rules(db)
        db.get(ElfDefinition, "elf_alpha").base_magic_attack_talent = 105
        build = db.get(PlayerElfBuild, "build_alpha")
        old = dict(hp=340, physical_attack=158, physical_defense=170,
                   magic_attack=176, magic_defense=170, speed=194)
        build.final_stats_json = dumps_json(old)
        db.commit()
        service = BattleService(db)
        current = PlayerElfBuildService(db).get_build("build_alpha")
        assert loads_json(current.final_stats_json)["magic_attack"] == 175
        battle = service.create_battle(BattleCreate())
        service.setup_lineup(battle.battle_id, LineupInput(elves=[
            LineupElfInput(side="self", elf_id="elf_alpha", build_id="build_alpha",
                           is_active_elf=True),
            LineupElfInput(side="enemy", elf_id="elf_beta", is_active_elf=True),
        ]))
        state = db.scalar(select(BattleElfState).where(BattleElfState.side == "self"))
        assert loads_json(state.panel_stats_json)["magic_attack"] == 175
        assert loads_json(build.final_stats_json) == old
        build.final_stats_json = dumps_json(dict(old, hp=333))
        manual = PlayerElfBuildService(db).get_build("build_alpha")
        assert manual.final_stats_json == build.final_stats_json
