"""在独立迁移库验证 ZIP 交换、个人历史和文件回滚。"""

from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.api.router import api_router
from app.core.config import settings
from app.core.evolution import EVOLUTION_SOURCE
from app.db.init_db import ensure_database_schema_current
from app.services.data_packages import service, storage
from app.services.data_packages.archive import image_module
from app.services.data_packages.database import connect, restore, snapshot
from app.services.data_packages.integrity import ATTRIBUTES
from app.services.data_packages.service import PackageService


@pytest.fixture()
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PackageService:
    path = tmp_path / "app.db"
    root = tmp_path / "rocom"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{path.as_posix()}")
    monkeypatch.setattr(settings, "rocom_data_dir", str(root))
    ensure_database_schema_current()
    with closing(connect(path, "rw")) as db, db:
        db.executescript("""
            INSERT INTO elf_definition(elf_id,elf_name,avatar,element_types_json,
                base_hp_talent,base_physical_attack_talent,base_physical_defense_talent,
                base_magic_attack_talent,base_magic_defense_talent,base_speed_talent,
                created_at,updated_at,common_skill_sets_json)
            VALUES ('a','测试','/api/v1/assets/rocom/raw/images/nrc_avatars/a.png','["火"]',
                1,2,3,4,5,6,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,'[]');
            INSERT INTO team_preset
                (preset_id,preset_name,side_usage,source_type,created_at,updated_at)
            VALUES ('p','私人队伍','self','manual',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP);
            """)
        for source in ("project_seed_evolution_chains", EVOLUTION_SOURCE):
            db.execute(
                """INSERT INTO elf_evolution_chain
                       (chain_id,chain_key,source,created_at,updated_at)
                       VALUES(?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
                (source, source, source),
            )
            db.execute(
                """INSERT INTO elf_evolution_stage(chain_id,elf_id,stage_index,stage_name)
                        VALUES (?,'a',1,'测试')""",
                (source,),
            )
    folder = root / "raw/images/nrc_avatars"
    folder.mkdir(parents=True)
    for name in ["a", "b"]:
        Image.new("RGBA", (12, 12), "red").save(folder / f"{name}.png")
    (root / "debug").mkdir()
    (root / "debug/secret.png").write_bytes(b"private")
    return PackageService(path, root)


def test_public_preserves_private_and_single_module(catalog: PackageService) -> None:
    output = catalog.export(modules=["elves", "evolution", "season", "assets"])
    path = catalog.history_file(output["package"]["package_id"])
    with ZipFile(path) as archive:
        assert not any("private" in n or "secret" in n or "sqlite" in n for n in archive.namelist())
        content = b"".join(archive.read(n) for n in archive.namelist())
        assert "私人队伍".encode() not in content and b"project_seed" not in content
        assert EVOLUTION_SOURCE.encode() in content
        assert b"common_skill_sets_json" not in archive.read("modules/elves/elves.json")
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("UPDATE elf_definition SET elf_name='其它', common_skill_sets_json=NULL")
    trial = catalog.process(path, ["season"])
    assert trial["diff"]["season"]["added"] == 1
    assert catalog.status()["counts"]["season"] == 0
    with pytest.raises(ValueError, match="重新预览"):
        catalog.process(path, ["elves"], trial["preview_token"])
    applied = catalog.process(path, ["season"], trial["preview_token"])
    assert applied["backup_id"]
    with closing(connect(catalog.db_path)) as db:
        assert db.execute("SELECT elf_name FROM elf_definition").fetchone()[0] == "其它"
        assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "私人队伍"
    repeat = catalog.process(path, ["season"])
    assert not repeat["changed"]
    catalog.process(path, ["season"], repeat["preview_token"])
    assert len(catalog.status()["history"]) == 2


def test_personal_restore_and_rollback(catalog: PackageService) -> None:
    path = catalog.history_file(catalog.export("personal")["package"]["package_id"])
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("DELETE FROM team_preset")
    extra = catalog.root / "raw/images/nrc_avatars/new.png"
    Image.new("RGB", (4, 4), "gray").save(extra)
    trial = catalog.process(path)
    assert trial["diff"]["team_preset"]["added"] == 1
    assert extra.exists()
    restored = catalog.process(path, preview_token=trial["preview_token"])
    assert not extra.exists()
    assert not catalog.process(path)["changed"]
    undo = catalog.history_file(restored["backup_id"])
    catalog.process(undo, preview_token=catalog.process(undo)["preview_token"])
    assert extra.exists()
    with closing(connect(catalog.db_path)) as db:
        assert db.execute("SELECT count(*) FROM team_preset").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM elf_evolution_chain").fetchone()[0] == 2


def test_failed_image_write_and_stale_preview(
    catalog: PackageService, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = catalog.history_file(
        catalog.export(modules=["assets", "elves"])["package"]["package_id"]
    )
    trial = catalog.process(path)
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("UPDATE elf_definition SET elf_name='保留'")
    with pytest.raises(ValueError, match="重新预览"):
        catalog.process(path, preview_token=trial["preview_token"])
    folder = catalog.root / "raw/images/nrc_avatars"
    for name in ["a", "b"]:
        Image.new("RGBA", (10, 10), "blue").save(folder / f"{name}.png")
    first = (folder / "a.png").read_bytes()
    put = service._put

    def fail(root: Path, name: str, raw: bytes | None) -> None:
        if name.endswith("/b.png"):
            raise OSError("写入中断")
        put(root, name, raw)

    monkeypatch.setattr(service, "_put", fail)
    with pytest.raises(OSError, match="写入中断"):
        catalog.process(path, preview_token=catalog.process(path)["preview_token"])
    assert (folder / "a.png").read_bytes() == first
    with closing(connect(catalog.db_path)) as db:
        assert db.execute("SELECT elf_name FROM elf_definition").fetchone()[0] == "保留"


def test_damaged_zip_and_missing_dependency(catalog: PackageService) -> None:
    path = catalog.history_file(catalog.export(modules=["season"])["package"]["package_id"])
    broken = path.with_name("broken.zip")
    with ZipFile(path) as source, ZipFile(broken, "w") as dest:
        for name in source.namelist():
            dest.writestr(name, b"[]" if name.endswith("/season.json") else source.read(name))
    with pytest.raises(ValueError, match="校验失败"):
        catalog.process(broken)
    with pytest.raises(ValueError):
        image_module("raw/images/skills/../../../outside.png")
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("UPDATE elf_definition SET deleted_at=CURRENT_TIMESTAMP")
    with pytest.raises(ValueError, match="进化阶段引用无效"):
        catalog.process(path)
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("UPDATE elf_evolution_chain SET deleted_at=CURRENT_TIMESTAMP")
    with pytest.raises(ValueError, match="预设缺少精灵"):
        catalog.process(path)


def test_package_api(catalog: PackageService, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "admin_update_token", "test")
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    client = TestClient(app)
    base = "/api/v1/admin/data-packages"
    assert client.get(base + "/status").status_code == 403
    monkeypatch.setattr(settings, "admin_update_token", None)
    assert client.get(base + "/status", headers={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
    monkeypatch.setattr(settings, "admin_update_token", "test")
    client.headers["X-Admin-Token"] = "test"
    assert client.get(base + "/status").json()["counts"]["chains"] == 1
    remote = {"X-Forwarded-For": "192.0.2.1"}
    local = client.get(base + "/storage").json()
    assert local["database"] == str(catalog.db_path)
    assert local["asset_bytes"] > 0 and not local["issues"]
    assert client.get(base + "/storage", headers=remote).status_code == 403
    assert client.post(base + "/storage/open", headers=remote).status_code == 403
    assert client.post(base + "/storage/open").status_code == 400
    assert client.post(base + "/storage/legacy", headers=remote, json={}).status_code == 403
    assert client.post(base + "/storage/legacy", json={}).status_code == 400
    guard = {"X-Legacy-Cleanup": "1"}
    assert client.post(base + "/storage/legacy", headers=guard, json={}).status_code == 409
    for payload in ({"path": "../"}, {"groups": ["../app.db"]}):
        assert client.post(base + "/storage/legacy", headers=guard, json=payload).status_code == 422
    legacy = "/api/v1/admin/data-updates"
    assert client.get(base + "/status", headers=remote).status_code == 200
    assert client.get(legacy + "/bootstrap/status", headers=remote).status_code == 403
    assert client.get(legacy + "/rocom/jobs", headers=remote).status_code == 403
    assert client.get(legacy + "/rocom/jobs").status_code == 200
    for action in (
        "rocom/check",
        "rocom/sync",
        "rocom/import-local",
        "bootstrap/import-local",
        "static-rules/skill-reviews/sync",
        "static-rules/evolution-chains/sync",
    ):
        assert client.post(f"{legacy}/{action}", headers=remote, json={}).status_code == 403
    assert legacy + "/rocom/sync" not in app.openapi()["paths"]
    job = client.post(base + "/export", json={"modules": ["evolution"]}).json()
    jobs = "/api/v1/admin/data-updates/rocom/jobs/"
    result = client.get(jobs + job["job_id"]).json()
    assert result["status"] == "succeeded"
    assert client.get(jobs + job["job_id"], headers=remote).status_code == 200
    key = result["result"]["package"]["package_id"]
    response = client.get(base + "/" + key + "/download")
    assert response.content == catalog.history_file(key).read_bytes()
    assert (
        client.post(base + "/import", data={"history_id": key, "confirm": True}).status_code == 400
    )
    resp = client.post(base + "/import", files={"file": ("test.zip", response.content)})
    preview = client.get(jobs + resp.json()["job_id"]).json()["result"]
    assert not preview["changed"] and preview["preview_token"]
    assert client.post(base + "/cleanup", json={"keep": 0}).status_code == 422
    assert client.post(base + "/cleanup", json={"keep": 2, "confirm": True}).status_code == 400
    assert (
        client.post(base + "/import", data={"history_id": key, "season_mode": "other"}).status_code
        == 422
    )
    request = {"ids": [key]}
    resp = client.post(base + "/cleanup", json=request)
    plan = client.get(jobs + resp.json()["job_id"]).json()["result"]
    assert plan["cleanup_bytes"] == len(response.content) and catalog.history_file(key).exists()
    resp = client.post(
        base + "/cleanup", json={**request, "preview_token": plan["cleanup_token"], "confirm": True}
    )
    assert client.get(jobs + resp.json()["job_id"]).json()["result"]["cleaned"] == 1
    assert not catalog.status()["history"]


def add_battles(catalog: PackageService) -> None:
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.executemany(
            """INSERT INTO battle(battle_id, phase, turn_number, created_at, updated_at)
                VALUES (?, ?, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
            [(k, k) for k in ("battle", "preparation", "finished")],
        )


@pytest.fixture()
def complete_public(catalog: PackageService) -> Path:
    """独立构造九模块最小公共包，避免测试依赖开发者的数据库或发布附件。"""
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.executescript("""
            INSERT INTO nature_definition(nature_id,nature_name,positive_stat,positive_multiplier,
                negative_stat,negative_multiplier,neutral_multiplier,created_at,updated_at)
            VALUES ('n','测试','hp',1,'speed',1,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP);
            INSERT INTO type_effectiveness_rule(attack_element_type,defense_element_type,
                multiplier,created_at,updated_at)
            VALUES ('水','火',2,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP);
            INSERT INTO skill_definition(skill_id,skill_name,element_type,skill_category,
                base_energy_cost,priority_modifier,created_at,updated_at)
            VALUES ('core_skill_focus_energy','聚能','普通','status',0,0,
                    CURRENT_TIMESTAMP,CURRENT_TIMESTAMP);
            INSERT INTO elf_learnable_skill(elf_id,skill_id) VALUES ('a','core_skill_focus_energy');
            INSERT INTO effect_definition(effect_id,effect_name,category,polarity,display_group,
                display_priority,owner_scope,target_scope,attach_target_type,is_visible_icon,
                is_recognizable_by_icon,default_layers,stack_rule,duration_type,clear_on_switch,
                clear_by_abnormal_cleanse,clear_by_stat_clear,clear_by_mark_clear,
                clear_by_weather_replace,clear_by_skill_specific,can_be_transferred,
                can_be_converted,can_be_inherited,can_be_stolen,can_be_doubled,created_at,updated_at)
            VALUES ('e','测试','status','positive','test',1,'elf','elf','elf',0,0,1,'add',
                    'permanent',0,0,0,0,0,0,0,0,0,0,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP);
        """)
    icon = Image.new("RGB", (4, 4), "green")
    directory = catalog.root / "raw/images/attributes"
    directory.mkdir(parents=True)
    for name in ATTRIBUTES:
        icon.save(directory / f"{name}.png")
    for name in service.FOLDERS["recognition"]:
        (catalog.root / name).mkdir(parents=True)
        icon.save(catalog.root / name / "a.png")
    return catalog.history_file(catalog.export()["package"]["package_id"])


def test_reset_form_requires_matching_preview_and_phrase(
    catalog: PackageService, complete_public: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "admin_update_token", "test")
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    client = TestClient(app, headers={"X-Admin-Token": "test"})

    def submit(**options):
        response = client.post(
            "/api/v1/admin/data-packages/import",
            data={"history_id": complete_public.stem, "reset": "true", **options},
        )
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        return client.get(f"/api/v1/admin/data-updates/rocom/jobs/{job_id}").json()

    preview = submit()["result"]
    assert preview["reset"] and not preview["committed"]
    proof = {"preview_token": preview["preview_token"], "confirm": "true"}
    assert submit(**proof, reset_confirmation="清空")["status"] == "failed"
    with closing(connect(catalog.db_path)) as db:
        assert db.execute("SELECT 1 FROM team_preset").fetchone()
    result = submit(**proof, reset_confirmation="清空并重新开始")["result"]
    assert result["committed"] and catalog.history_file(result["backup_id"]).exists()


def test_reset_requires_independent_confirmation_and_recovers_history(
    catalog: PackageService, complete_public: Path,
) -> None:
    add_battles(catalog)
    extra = catalog.root / "raw/images/nrc_avatars/old.png"
    Image.new("RGB", (4, 4), "blue").save(extra)
    with pytest.raises(ValueError, match="完整公共包"):
        catalog.process(complete_public, ["elves"], reset=True)
    with pytest.raises(ValueError, match="完整公共包"):
        catalog.process(catalog.history_file(catalog.export("personal")["package"]["package_id"]),
                        reset=True)
    preview = catalog.process(complete_public, reset=True)
    assert preview["reset"] and preview["diff"]["battle"]["removed"] == 3
    assert preview["diff"]["team_preset"]["removed"] == 1
    assert len(preview["active_battles"]) == 2 and extra.exists()
    proof = preview["preview_token"]
    assert proof != catalog.process(complete_public)["preview_token"]
    with pytest.raises(ValueError, match="重新预览"):
        catalog.process(complete_public, preview_token=proof)
    with pytest.raises(ValueError, match="准确输入"):
        catalog.process(complete_public, reset=True, preview_token=proof)
    options = dict(reset=True, reset_confirmation="清空并重新开始", preview_token=proof)
    with pytest.raises(ValueError, match="对战斗的影响"):
        catalog.process(complete_public, **options)
    applied = catalog.process(complete_public, acknowledge_battles=True, **options)
    assert not extra.exists() and (catalog.root / "debug/secret.png").read_bytes() == b"private"
    assert catalog.status()["history"][0]["kind"] == "personal"
    assert len(catalog.status()["versions"]) == len(service.MODULES)
    with closing(connect(catalog.db_path)) as db:
        assert not db.execute("SELECT 1 FROM team_preset").fetchone()
        assert not db.execute("SELECT 1 FROM battle").fetchone()
        assert db.execute("SELECT count(*) FROM elf_evolution_chain").fetchone()[0] == 1
    undo = catalog.history_file(applied["backup_id"])
    catalog.process(undo, preview_token=catalog.process(undo)["preview_token"])
    assert extra.exists()
    with closing(connect(catalog.db_path)) as db:
        assert db.execute("SELECT count(*) FROM battle").fetchone()[0] == 3
        assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "私人队伍"


@pytest.mark.parametrize("failure", ["backup", "image"])
def test_failed_reset_keeps_old_data(
    catalog: PackageService, complete_public: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    folder = catalog.root / "raw/images/nrc_avatars"
    extra = folder / "old.png"
    extra.write_bytes((folder / "b.png").read_bytes())
    (folder / "a.png").unlink()
    proof = catalog.process(complete_public, reset=True)["preview_token"]
    put, read = service._put, service.read_archive

    def fail_image(root, name, raw):
        if name.endswith("nrc_avatars/a.png"):
            raise OSError("模拟写入失败")
        put(root, name, raw)

    def fail_backup(path, progress):
        if path != complete_public:
            raise OSError("模拟备份校验失败")
        return read(path, progress)

    if failure == "backup":
        monkeypatch.setattr(service, "read_archive", fail_backup)
    else:
        monkeypatch.setattr(service, "_put", fail_image)
    with pytest.raises(OSError, match="模拟"):
        catalog.process(complete_public, reset=True, preview_token=proof,
                        reset_confirmation="清空并重新开始")
    assert extra.exists() and not (folder / "a.png").exists()
    with closing(connect(catalog.db_path)) as db:
        assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "私人队伍"
        assert not db.execute("SELECT 1 FROM package_module_version").fetchone()


def test_recognition_template_coverage(catalog: PackageService) -> None:
    for name in service.FOLDERS["recognition"]:
        directory = catalog.root / name
        directory.mkdir(parents=True)
        Image.new("RGBA", (10, 10), "blue").save(directory / "a.png")
    Image.new("RGBA", (10, 10), "red").save(directory / "b.png")
    result = catalog.export(modules=["recognition"])
    assert not result["issues"]
    assert any("仅敌方镜像目录有 1 个识屏模板：b" in w for w in result["warnings"])


def test_repair_damaged_image_and_protect_backup(catalog: PackageService) -> None:
    add_battles(catalog)
    source = catalog.history_file(catalog.export(modules=["assets"])["package"]["package_id"])
    name = "raw/images/nrc_avatars/a.png"
    target = catalog.root / name
    original = target.read_bytes()
    target.unlink()
    assert catalog.audit()["issues"]["缺少精灵头像"] == ["测试"]
    with pytest.raises(ValueError, match="缺少精灵头像"):
        catalog.export(modules=["assets"])
    target.write_bytes(b"corrupt")
    assert catalog.audit()["issues"]["损坏图片"] == [name]
    with pytest.raises(ValueError, match="图片损坏"):
        catalog.export(modules=["assets"])
    trial = catalog.process(source)
    assert not trial["active_battles"] and "损坏图片" not in trial["issues"]
    repaired = catalog.process(source, preview_token=trial["preview_token"])
    assert target.read_bytes() == original
    backup = catalog.history_file(repaired["backup_id"])
    with ZipFile(backup) as z:
        assert name not in z.namelist()
        assert z.read(next(n for n in z.namelist() if n.endswith(".bin"))) == b"corrupt"
    undo = catalog.process(backup)
    assert any("隔离" in w for w in undo["warnings"])
    catalog.process(backup, preview_token=undo["preview_token"])
    assert target.read_bytes() == original


def test_version_downgrade_and_battle_protection(catalog: PackageService) -> None:
    add_battles(catalog)

    def pack(version: str) -> Path:
        data = catalog.export(modules=["elves"], version=version, season="S" + version[1:])
        return catalog.history_file(data["package"]["package_id"])

    current = pack("v10")
    first = catalog.process(current)
    assert not first["changed"] and not first["active_battles"]
    assert first["version_changes"][0]["before"] is None
    assert not catalog.status()["versions"]
    catalog.process(current, preview_token=first["preview_token"])
    registered = catalog.status()["versions"]
    assert registered["elves"]["season_id"] == "S10"
    assert not catalog.process(current)["version_changes"]
    lower = pack("v2")
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("UPDATE elf_definition SET base_speed_talent=9")
    trial = catalog.process(lower)
    assert trial["version_changes"][0]["older"]
    assert {r["phase"] for r in trial["active_battles"]} == {"battle", "preparation"}
    assert trial["details"] == [
        dict(module="elves", name="测试", field="速度", before="9", after="6")
    ]
    proof = trial["preview_token"]
    with pytest.raises(ValueError, match="战斗"):
        catalog.process(lower, preview_token=proof, acknowledge_downgrade=True)
    with pytest.raises(ValueError, match="回退"):
        catalog.process(lower, preview_token=proof, acknowledge_battles=True)
    assert catalog.status()["versions"] == registered
    result = catalog.process(
        lower, preview_token=proof, acknowledge_battles=True, acknowledge_downgrade=True
    )
    assert catalog.status()["versions"]["elves"]["package_version"] == "v2"
    undo = catalog.history_file(result["backup_id"])
    rollback = catalog.process(undo)
    assert len(rollback["active_battles"]) == 2
    catalog.process(
        undo,
        preview_token=rollback["preview_token"],
        acknowledge_battles=True,
        acknowledge_downgrade=True,
    )
    assert catalog.status()["versions"] == registered


def test_season_replace_requires_fresh_plan_and_explicit_consent(catalog: PackageService) -> None:
    path = catalog.history_file(catalog.export(modules=["season"])["package"]["package_id"])
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("""INSERT INTO elf_definition(elf_id,elf_name,avatar,element_types_json,
                base_hp_talent,base_physical_attack_talent,base_physical_defense_talent,
                base_magic_attack_talent,base_magic_defense_talent,base_speed_talent,
                created_at,updated_at,common_skill_sets_json,common_natures_json,
                common_individual_talent_patterns_json)
            VALUES ('b','新形态','/api/v1/assets/rocom/raw/images/nrc_avatars/b.png','["火"]',
                1,2,3,4,5,6,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,'[]','[]','{}')""")
    merge = catalog.process(path)
    assert not merge["removed_presets"]
    with pytest.raises(ValueError, match="重新预览"):
        catalog.process(path, preview_token=merge["preview_token"], season_mode="replace")
    catalog.process(path, preview_token=merge["preview_token"])
    assert catalog.status()["counts"]["season"] == 2
    preview = catalog.process(path, season_mode="replace")
    assert preview["removed_presets"] == [{"elf_id": "b", "elf_name": "新形态"}]
    assert preview["diff"]["season"]["removed"] == 1
    proof = preview["preview_token"]
    with pytest.raises(ValueError, match="清空"):
        catalog.process(path, preview_token=proof, season_mode="replace")
    catalog.process(path, preview_token=proof, season_mode="replace", acknowledge_removal=True)
    assert catalog.status()["versions"]["season"]["strategy"] == "replace"
    with closing(connect(catalog.db_path)) as db:
        row = db.execute("""SELECT base_speed_talent,common_skill_sets_json,common_natures_json,
            common_individual_talent_patterns_json FROM elf_definition
            WHERE elf_id='b'""").fetchone()
        assert tuple(row) == (6, None, None, None)
        assert db.execute("SELECT count(*) FROM team_preset").fetchone()[0] == 1


def test_archive_retention_is_opt_in_and_protects_latest(catalog: PackageService) -> None:
    private = catalog.history_file(catalog.export("personal")["package"]["package_id"])
    other = private.with_name("unmanaged.zip")
    other.write_bytes(b"unknown")

    def update(version: str) -> str:
        public = catalog.export(modules=["elves"], version=version)
        path = catalog.history_file(public["package"]["package_id"])
        return catalog.process(path, preview_token=catalog.process(path)["preview_token"])[
            "backup_id"
        ]

    one = update("v1")
    two = update("v2")
    usage = catalog.status()["storage"]
    assert usage["protected_id"] == two and usage["auto_keep"] is None
    assert usage["unmanaged_bytes"] == len(b"unknown")
    assert usage["total_bytes"] == sum(usage["by_kind"].values()) + len(b"unknown")
    with pytest.raises(ValueError, match="最新"):
        storage.cleanup(catalog.directory, ids=[two], keep=None, save_policy=False)
    plan = dict(ids=[], keep=1, save_policy=True)
    trial = storage.cleanup(catalog.directory, **plan)
    assert [r["package_id"] for r in trial["cleanup_items"]] == [one]
    assert trial["cleanup_bytes"] == catalog.history_file(one).stat().st_size
    assert storage.retention(catalog.directory) is None
    three = update("v3")
    with pytest.raises(ValueError, match="重新预览"):
        storage.cleanup(catalog.directory, **plan, preview_token=trial["cleanup_token"])
    trial = storage.cleanup(catalog.directory, **plan)
    result = storage.cleanup(catalog.directory, **plan, preview_token=trial["cleanup_token"])
    assert result["cleaned"] == 2 and storage.retention(catalog.directory) == 1
    fourth = update("v4")
    assert not (catalog.directory / f"{three}.zip").exists()
    assert private.exists() and catalog.history_file(fourth).exists() and other.exists()
    assert len([r for r in catalog.status()["history"] if r["kind"] == "public"]) == 4
    plan["keep"] = None
    trial = storage.cleanup(catalog.directory, **plan)
    storage.cleanup(catalog.directory, **plan, preview_token=trial["cleanup_token"])
    update("v5")
    assert catalog.history_file(fourth).exists() and storage.retention(catalog.directory) is None


@pytest.mark.parametrize("version", [
    "0010_elf_source_identity", "0011_package_versions", "0012_self_build_source",
    "0013_resonance", "0014_lineup_order", "0015_player_build_bloodline",
])
def test_restore_before_build_source(catalog: PackageService, version: str) -> None:
    """旧库仅补缺失列，保留已有的阵容顺序和本机迁移版本。"""
    old = catalog.db_path.with_name("previous.db")
    snapshot(catalog.db_path, old)
    with closing(connect(old, "rw")) as source, source:
        if version not in {"0013_resonance", "0014_lineup_order", "0015_player_build_bloodline"}:
            for table, names in {
                "battle": ("self_resonance", "enemy_resonance"),
                "battle_elf_state": ("bloodline", "leader_form_id"),
                "team_preset": ("resonance",), "team_preset_slot": ("bloodline",),
            }.items():
                for name in names:
                    source.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
        if version in {"0010_elf_source_identity", "0011_package_versions"}:
            source.execute("ALTER TABLE battle_elf_state DROP COLUMN source_build_id")
        has_order = version in {"0014_lineup_order", "0015_player_build_bloodline"}
        if not has_order:
            source.execute("ALTER TABLE battle_elf_state DROP COLUMN lineup_order")
        if version != "0015_player_build_bloodline":
            source.execute("ALTER TABLE player_elf_build DROP COLUMN bloodline")
        source.execute("ALTER TABLE player_elf_build DROP COLUMN level")
        source.execute("ALTER TABLE battle_elf_state DROP COLUMN level")
        source.execute("""INSERT INTO nature_definition(
            nature_id,nature_name,positive_stat,negative_stat,positive_multiplier,
            negative_multiplier,neutral_multiplier,created_at,updated_at)
            VALUES('n','测试','speed','magic_attack',1.2,0.9,1,CURRENT_TIMESTAMP,
                   CURRENT_TIMESTAMP)""")
        source.execute("""INSERT INTO player_elf_build(
            build_id,elf_id,nature_id,individual_talent_distribution_json,is_default,
            created_at,updated_at)
            VALUES('build','a','n','{}',0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        if version == "0010_elf_source_identity":
            source.execute("DROP TABLE package_module_version")
        source.execute("UPDATE alembic_version SET version_num=?", (version,))
        source.execute("""INSERT INTO battle(battle_id,phase,turn_number,created_at,updated_at)
            VALUES('b','battle',1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        source.execute("""INSERT INTO battle_elf_state(
            state_id,battle_id,side,elf_id,elf_name,avatar,panel_stats_json,
            is_active_elf,is_defeated,manual_override,created_at,updated_at)
            VALUES('s','b','self','a','测试','','{}',1,0,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        if has_order:
            source.execute("UPDATE battle_elf_state SET lineup_order=3")
    with closing(connect(catalog.db_path, "rw")) as db, db:
        db.execute("BEGIN")
        diff = restore(db, old)
        assert diff["battle_elf_state"]["added"] == 1
        for table in ("battle_elf_state", "player_elf_build"):
            assert db.execute(f"SELECT level FROM {table}").fetchone()[0] == 60
        assert db.execute("SELECT bloodline FROM player_elf_build").fetchone()[0] is None
        order = db.execute("SELECT lineup_order FROM battle_elf_state").fetchone()[0]
        assert order == (3 if has_order else 0)
        assert db.execute("SELECT source_build_id FROM battle_elf_state").fetchone()[0] is None
        assert (
            db.execute("SELECT * FROM alembic_version").fetchone()[0]
            == "0016_elf_level"
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
