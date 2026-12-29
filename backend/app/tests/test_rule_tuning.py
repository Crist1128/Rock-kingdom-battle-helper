"""临时规则库验证赛季调参的鉴权、版本隔离和预演结果。"""

import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.router import api_router
from app.battle_engine.attack import preview_attack
from app.battle_engine.catalog import load_version, stage
from app.battle_engine.planner import plan
from app.core.config import settings
from app.data_pipeline.rocom.season_rules import infer
from app.services.data_packages.archive import encode
from app.tests.test_season_rules import _attack, _context, _use

ROOT = "/api/v1/admin/rule-tuning"


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE skill_definition(skill_id,skill_name,deleted_at);
        CREATE TABLE elf_definition(elf_id,forms_json,deleted_at);
        CREATE TABLE effect_definition(effect_id,effect_name,owner_scope,deleted_at);
        INSERT INTO skill_definition VALUES('attack','物攻技能',NULL),('frost','冰点',NULL);
        INSERT INTO effect_definition VALUES('effect_freeze','冻结','elf',NULL);
        """)
    data = _attack("造成物伤，每次使用后，本技能威力永久+20。").rules.payload()
    frost = "敌方获得5层冻结，应对防御：额外获得5层。"
    branches, pending, _ = infer(frost, "skill", {"冻结": ("effect_freeze", "elf")}, "status")
    data["definitions"].append(
        dict(
            kind="skill",
            id="frost",
            name="冰点",
            source="test",
            branches=branches,
            pending=pending,
            provenance=dict(
                source_key="frost",
                description=frost,
                basis=dict(
                    category="status",
                    element="ice",
                    energy=2,
                    power=None,
                    hits=None,
                    reduction=None,
                ),
            ),
        )
    )
    folder = tmp_path / "rule-candidates"
    result = stage(encode(data), path, folder, commit=True)
    assert result["created"]
    monkeypatch.setattr(settings, "database_url", "sqlite:///" + path.as_posix())
    monkeypatch.setattr(settings, "admin_update_token", "local")
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    client = TestClient(app, headers={"X-Admin-Token": "local"})
    request = dict(
        base_season="T",
        base_version="1",
        base_fingerprint=result["fingerprint"],
        season="S6",
        version="patch.1",
        note="赛季平衡",
        changes=[
            dict(skill_id="attack", field="power", before=30, after=50),
            dict(skill_id="attack", branch="slot_power", field="value", before=20, after=35),
            dict(
                skill_id="frost",
                branch="response_layers",
                field="response_layers",
                before=5,
                after=8,
            ),
        ],
    )
    return client, request, path, folder


def test_tuning_preview_save_replay(setup):
    client, request, path, folder = setup
    before = path.read_bytes()
    versions = client.get(ROOT + "/versions").json()
    assert len(versions) == 1 and versions[0]["skill_count"] == 2
    catalog = client.get(ROOT + "/skills", params=versions[0]).json()
    assert catalog["tuning"] is None
    assert "冻结" in catalog["skills"][1]["parameters"][-1]["label"]
    preview = client.post(ROOT + "/preview", json=request).json()
    assert len(preview["differences"]) == 3 and not preview["created"]
    assert client.post(ROOT + "/save", json=request).status_code == 422
    commit = dict(**request, preview_token=preview["preview_token"])
    assert client.post(ROOT + "/save", json={**commit, "note": "变更"}).status_code == 409
    assert len(list(folder.glob("*.json"))) == 1
    saved = client.post(ROOT + "/save", json=commit).json()
    assert saved["created"] and saved["fingerprint"] == preview["fingerprint"]
    assert client.post(ROOT + "/save", json=commit).json()["already_staged"]
    assert client.post(ROOT + "/preview", json={**request, "note": "变更"}).status_code == 409
    new = load_version(folder, "S6", "patch.1", saved["fingerprint"])
    old = load_version(folder, "T", "1", request["base_fingerprint"])
    assert new.rules.tuning.note == request["note"]
    assert "tuning" not in old.rules.payload()
    assert preview_attack(new, _use(), _context()).explanation["display_power"] == "50"
    assert preview_attack(old, _use(), _context()).explanation["display_power"] == "30"
    assert plan(new, _use()).proposed[0].growth == ("power", "add", 35)
    use = _use("frost", response="defense").model_copy(update={"opponent_id": "other"})
    assert plan(new, use).proposed[0].change.value == 13
    assert plan(old, use).proposed[0].change.value == 10
    assert not plan(new, use.model_copy(update={"response": None})).proposed
    assert plan(new, use.model_copy(update={"response": "failed"})).proposed[0].change.value == 5
    assert path.read_bytes() == before


def test_tune_negative_burst_without_reversing_direction(setup):
    client, request, path, folder = setup
    data = _attack("造成魔伤，迸发：本技能能耗-2。").rules.payload()
    data["version"] = "burst"
    result = stage(encode(data), path, folder, commit=True)
    request.update(
        base_version="burst", base_fingerprint=result["fingerprint"],
        changes=[dict(skill_id="attack", branch="burst_energy", field="delta",
                      before=-2, after=-1)],
    )
    preview = client.post(ROOT + "/preview", json=request).json()
    assert preview["differences"][0]["label"] == "迸发 · 能耗修正"
    saved = client.post(ROOT + "/save", json={
        **request, "preview_token": preview["preview_token"],
    }).json()
    new = load_version(folder, "S6", "patch.1", saved["fingerprint"])
    assert new.branches[0].mechanism.delta == -1
    for invalid in (0, 1, -100):
        request["changes"][0]["after"] = invalid
        assert client.post(ROOT + "/preview", json=request).status_code == 409


def test_tuning_maintenance_is_local(setup):
    client, request, _, _ = setup
    for headers in ({"X-Admin-Token": "wrong"}, {"X-Forwarded-For": "192.0.2.1"}):
        assert client.get(ROOT + "/versions", headers=headers).status_code == 403
        assert client.post(ROOT + "/preview", headers=headers, json=request).status_code == 403


def test_invalid_edits_and_changed_references(setup):
    client, request, path, folder = setup
    first = request["changes"][0]
    for changes in (
        [first, first],
        *(
            [{**first, **bad}]
            for bad in (
                dict(field="unknown"),
                dict(skill_id="frost"),
                dict(branch="invalid"),
                dict(before=32),
                dict(after=0),
                dict(after=30),
                dict(after=10000),
            )
        ),
    ):
        assert (
            client.post(ROOT + "/preview", json={**request, "changes": changes}).status_code == 409
        )
    for value in (True, "42", 1.5, -1):
        invalid = {**request, "changes": [{**first, "after": value}]}
        assert client.post(ROOT + "/preview", json=invalid).status_code == 422
    for patch in (dict(base_fingerprint="0" * 64), dict(season="T", version="1")):
        assert client.post(ROOT + "/preview", json={**request, **patch}).status_code == 409
    preview = client.post(ROOT + "/preview", json=request).json()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE effect_definition SET deleted_at=1")
    request.update(preview_token=preview["preview_token"])
    assert client.post(ROOT + "/save", json=request).status_code == 409
    assert len(list(folder.glob("*.json"))) == 1


def test_response_replaces_instead_of_adding():
    branches, pending, _ = infer(
        "敌方获得10层灼烧，应对防御：改为获得30层。", "skill", {"灼烧": ("burn", "elf")}, "status"
    )
    assert not pending
    from app.battle_engine.mechanisms import ResponseLayers

    op = ResponseLayers.model_validate(branches[0]["params"])
    assert op.propose(_use(response="defense"), None).value == 30
    assert op.propose(_use(response="failed"), None).value == 10


@pytest.mark.parametrize(
    "operation,params,expected",
    [
        ("formation_modifier", {"mode": "sweep", "amount": 10}, ["amount"]),
        ("formation_modifier", {"mode": "mist"}, []),
        ("applied_status", {"layers": 2}, ["layers"]),
        ("random_dedication", {"layers": 3}, ["layers"]),
        ("cute_growth", {"layers": 13}, ["layers"]),
        ("timed_cost", {"amount": 2, "turns": 3}, ["amount", "turns"]),
        ("mark_healing", {"percent": 10}, ["percent"]),
        ("turn_reward", {"layers": 5}, ["layers"]),
        ("conditional_modifier", {"field": "power", "mode": "subtract", "value": 5}, ["value"]),
        ("current_attack", {"field": "power", "mode": "set", "value": 140}, ["value"]),
        ("burst_use_count", {"delta": 1}, ["delta"]),
    ],
)
def test_extended_tuning_only_exposes_declared_numeric_fields(operation, params, expected):
    from app.battle_engine.schema import Branch
    from app.services.rule_tuning_service import _branch_fields

    branch = Branch(
        key="adjust",
        operation=operation,
        revision=1,
        phase="after_use",
        target="actor",
        params=params,
    )
    fields = _branch_fields(branch, {})
    assert [item.field for item in fields] == expected
    assert all(item.value == params[item.field] and item.minimum == 1 for item in fields)
    assert all(item.value <= item.maximum for item in fields)
    assert _branch_fields(branch.model_copy(update={"revision": 2}), {}) == []
