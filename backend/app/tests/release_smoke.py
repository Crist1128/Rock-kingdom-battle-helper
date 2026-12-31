"""第八阶段本地公共包验收。显式运行，库、资源和自动备份只写入 pytest 临时目录。"""

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.router import api_router
from app.core.config import settings
from app.db.init_db import ensure_database_schema_current
from app.db.session import get_db
from app.services.data_packages.service import PackageService
from app.utils.json import loads_json

FIRE = "rocom_elf_0007_b0a0cb"
SQUIRREL = "rocom_elf_0051_a63c9d"
OVERLOAD = "rocom_skill_bd84f8e483"
STRIKE = "rocom_skill_1e5c273495"
COUNTER = "rocom_skill_68c4b49175"


def _import(catalog, path):
    preview = catalog.process(path)
    assert preview["package"]["kind"] == "public"
    assert preview["changed"] and not preview["issues"], preview["issues"]
    applied = catalog.process(path, preview_token=preview["preview_token"],
                              acknowledge_battles=True)
    backup = catalog.history_file(applied["backup_id"])
    assert applied["committed"] and backup.is_file()
    return backup


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "upgrade"])
def test_release(tmp_path, monkeypatch, upgrade):
    """用真实公共包检查升级保留、工作台及不模拟返场的两次攻击闭环。"""
    current = Path(os.environ["S5_PUBLIC_PACKAGE"])
    db_path, assets = tmp_path / "app.db", tmp_path / "rocom"
    monkeypatch.setattr(settings, "database_url", "sqlite:///" + db_path.as_posix())
    monkeypatch.setattr(settings, "rocom_data_dir", str(assets))
    assert settings.sqlite_file_path == db_path and not settings.managed_root
    ensure_database_schema_current()
    catalog = PackageService(db_path, assets)
    _import(catalog, Path(os.environ["S5_PREVIOUS_PACKAGE"]) if upgrade else current)
    engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})
    factory = sessionmaker(bind=engine, autoflush=False)

    def isolated():
        with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.dependency_overrides[get_db] = isolated
    try:
        with TestClient(app) as client:
            _journey(client, catalog, current if upgrade else None)
    finally:
        engine.dispose()


def _journey(client, catalog, update):
    def call(route, body=None):
        response = client.request("GET" if body is None else "POST", "/api/v1/" + route, json=body)
        assert response.is_success, (route, response.text[:450])
        return response.json()

    build = call("player-builds", dict(
        build_name="联调配置", elf_id=FIRE, level=60, nature_id="hp_plus_magic_attack_minus",
        individual_talent_distribution={"hp": 10}, skill_ids=[OVERLOAD, STRIKE],
    ))
    assert build["bloodline"] == "火"
    member = dict(elf_id=FIRE, build_id=build["build_id"])
    team = call("team-presets", dict(preset_name="联调队", slots=[dict(member, slot_index=0)]))
    root = "battles/" + call("battles", {})["battle_id"] + "/"
    call(root + "lineup", dict(elves=[
        dict(member, side="self", is_active_elf=True),
        dict(elf_id=SQUIRREL, side="enemy", is_active_elf=True),
    ]))
    call(root + "start", {})
    action = dict(actor_side="self", actor_elf_id=FIRE, target_side="enemy",
                  target_elf_id=SQUIRREL, skill_completion="completed")
    call(root + "skill-events", dict(action, skill_id=OVERLOAD))
    call(root + "turns/end", {})
    if update:
        before = catalog.status()["counts"]
        original_events = call(root + "events")
        backup = _import(catalog, update)
        assert call("player-builds/" + build["build_id"])["skill_ids"] == [OVERLOAD, STRIKE]
        saved = call("team-presets/" + team["preset_id"])
        assert saved["slots"][0]["build_id"] == build["build_id"]
    call(root + "resource-events", dict(target_side="self", target_elf_id=FIRE,
                                        change_type="manual_set", resource_type="energy", value=8))
    state = call(root + "state")
    assert state["battle"]["turn_number"] == 2
    assert state["return_bonuses"]["self"]["next_use_count"] == 1
    slot = next(s for s in state["skill_slots"] if s["skill_id"] == STRIKE)
    target = slot["damage_preview"]["current_target"]
    uses = target["damage_by_use"]
    assert [int(row["layers"]["power"]["effective"]) for row in uses] == [95, 215]
    assert target["effective_total_damage"] == sum(row["damage"] for row in uses)
    for skill_id in (STRIKE, COUNTER):
        preview = call(root + "skill-preview", dict(side="self", elf_id=FIRE, skill_id=skill_id))
        temp = preview["damage_preview"]["current_target"]
        if skill_id == STRIKE:
            assert temp["damage_by_use"] == uses
        else:
            assert int(temp["damage_layers"]["power"]["flat"]) == 55
    assert call(root + "state")["skill_slots"] == state["skill_slots"]
    event = call(root + "skill-events", dict(action, skill_id=STRIKE))
    for i in (1, 2):
        recorded = call(root + "damage-events", dict(
            attacker_side="self", attacker_elf_id=FIRE, defender_side="enemy",
            defender_elf_id=SQUIRREL, skill_id=STRIKE, skill_confirmed=True,
            action_event_id=event["event_id"], skill_use_index=i,
            damage_display_type="single_damage", damage_value=10, sync_observation=False,
        ))
        context = loads_json(recorded["damage_event"]["formula_context_json"], {})
        assert int(context["flat_power_bonus"]) == (120 if i == 2 else 0)

    def energy():
        return next(e["energy"] for e in call(root + "state")["elves"] if e["side"] == "self")

    assert energy() == 0
    call(root + "replay-from/" + event["event_id"], {})
    assert energy() == 0
    call(root + "events/" + event["event_id"] + "/void", {})
    call(root + "replay-from/" + event["event_id"], {})
    assert energy() == 8
    if update:
        # 在临时库恢复升级前备份。回到第二回合手动校准能量之前，不应残留后录伤害。
        preview = catalog.process(backup)
        assert preview["changed"]
        catalog.process(backup, preview_token=preview["preview_token"],
                        acknowledge_battles=True, acknowledge_downgrade=True)
        assert catalog.status()["counts"] == before
        assert call("player-builds/" + build["build_id"])["skill_ids"] == [OVERLOAD, STRIKE]
        assert call(root + "state")["return_bonuses"]["self"]["next_use_count"] == 1
        assert call(root + "events") == original_events
    else:
        _check_return_costs(call, member)


def _check_return_costs(call, member):
    """重启首次返场清理单体加费，第二次返场保留阵营加费，三回合后到期。"""
    root = "battles/" + call("battles", {})["battle_id"] + "/"
    call(root + "lineup", dict(elves=[
        dict(member, side="self", is_active_elf=True),
        dict(elf_id=SQUIRREL, side="enemy", is_active_elf=True),
    ]))
    call(root + "start", {})

    def cast(skill, enemy=False):
        side, target = ("enemy", "self") if enemy else ("self", "enemy")
        return call(root + "skill-events", dict(
            actor_side=side, actor_elf_id=SQUIRREL if enemy else FIRE, target_side=target,
            target_elf_id=FIRE if enemy else SQUIRREL, skill_completion="completed", skill_id=skill,
        ))

    def cost(skill):
        return call(root + "skill-preview", dict(
            side="self", elf_id=FIRE, skill_id=skill,
        ))["effective_energy_cost"]

    reboot = cast("rocom_skill_385c272e35")
    cast("rocom_skill_b1031554ca", enemy=True)  # 冰捆缚，单只全技能 +2
    assert cost(STRIKE) == 6 and cost(OVERLOAD) == 3
    call(root + "turns/end", {})
    assert cost(STRIKE) == 4 and cost(OVERLOAD) == 1
    cast("rocom_skill_180eb99ab5", enemy=True)  # 聒噪，阵营仅攻击技能 +2
    assert cost(STRIKE) == 6 and cost(OVERLOAD) == 1
    for expected in (6, 6, 4):
        call(root + "turns/end", {})
        assert cost(STRIKE) == expected
    switches = [
        e for e in call(root + "events") if e["event_type"] == "switch_elf"
        and reboot["event_id"] in loads_json(e["payload_json"], {}).get("return_sources", [])
    ]
    assert len(switches) == 2
