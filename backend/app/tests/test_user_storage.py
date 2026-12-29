"""在隔离目录验证用户库选择、数据迁移和中途失败。"""

import os
import sqlite3
import stat
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from app.core import config
from app.db import init_db, user_storage
from app.schemas.data_package import LegacyCleanupRequest
from app.services.data_packages import legacy_cleanup
from app.services.data_packages.database import connect


@pytest.fixture()
def locations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    legacy = tmp_path / "项目 旧版" / "data"
    root = tmp_path / "本地 用户" / "RockPVPHelper"
    for name in ("DATABASE_URL", "ROCOM_DATA_DIR", "ROCK_PVP_STORAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", legacy)
    monkeypatch.setattr(config, "user_data_dir", lambda: root)
    monkeypatch.setattr(init_db, "settings", config.Settings(_env_file=None))
    return legacy, root


def seed(legacy: Path) -> Path:
    legacy.mkdir(parents=True)
    path = legacy / "app.db"
    init_db._upgrade_database(path)
    with closing(connect(path, "rw")) as db, db:
        db.execute("""INSERT INTO team_preset
            (preset_id,preset_name,side_usage,source_type,created_at,updated_at)
            VALUES ('p','旧版队伍','self','custom',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
    return path


@pytest.mark.skipif(os.name != "nt", reason="Windows 目录联接")
def test_storage_without_path_is_junction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Python 3.11 无 Path.is_junction，也必须识别并拒绝跨目录复制。"""
    monkeypatch.delattr(Path, "is_junction", raising=False)
    real = tmp_path / "实际资源"
    real.mkdir()
    (real / "image.png").write_bytes(b"image")
    link = tmp_path / "目录联接"
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "New-Item -ItemType Junction -Path $env:TEST_LINK -Target $env:TEST_REAL "
         "-ErrorAction Stop | Out-Null"],
        env={**os.environ, "TEST_LINK": str(link), "TEST_REAL": str(real)},
        check=True,
    )
    try:
        assert user_storage._size(real) == 5
        assert user_storage._size(link) == 0
        with pytest.raises(RuntimeError, match="目录联接"):
            user_storage._copy_tree(link, tmp_path / "副本")
    finally:
        link.rmdir()
    assert (real / "image.png").is_file()


def test_new_install_and_explicit_paths(locations):
    legacy, root = locations
    assert not root.exists()
    init_db.ensure_database_schema_current()
    assert init_db.settings.sqlite_file_path == root / "app.db"
    assert Path(init_db.settings.rocom_data_dir) == root / "rocom"
    assert (root / "app.db").is_file() and not legacy.exists()
    assert not user_storage.has_legacy_source(root)
    custom = config.Settings(_env_file=None, database_url="sqlite:///custom.db")
    assert custom.managed_root is None
    assert custom.sqlite_file_path == config.BACKEND_DIR / "custom.db"
    assert Path(custom.rocom_data_dir) == legacy / "rocom"
    project = config.Settings(_env_file=None, rock_pvp_storage="project")
    assert project.sqlite_file_path == legacy / "app.db"


def test_migration_preserves_readonly_files_and_does_not_repeat(locations):
    legacy, root = locations
    source = seed(legacy)
    for name in ("rocom/raw/images/avatar.png", "packages/v1/test.zip", "rule-candidates/a.json"):
        path = legacy / name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"contents")
    source.chmod(stat.S_IREAD)
    try:
        init_db.ensure_database_schema_current()
        for db_path in [root / "app.db", root / user_storage.BACKUP, source]:
            with closing(connect(db_path)) as db:
                assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "旧版队伍"
        with closing(connect(root / "app.db", "rw")) as db, db:
            db.execute("UPDATE team_preset SET preset_name='新队伍'")
        init_db.ensure_database_schema_current()
        with closing(connect(root / "app.db")) as db:
            assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "新队伍"
        if os.name == "nt":
            assert not os.access(source, os.W_OK)
        for path in legacy.rglob("*"):
            if path.is_file() and path.suffix in {".png", ".zip", ".json"}:
                assert (root / path.relative_to(legacy)).read_bytes() == b"contents"
    finally:
        source.chmod(stat.S_IWRITE)


def test_wal_and_independent_assets(locations, monkeypatch):
    legacy, root = locations
    source = seed(legacy)
    (legacy / "rocom").mkdir()
    custom = config.Settings(_env_file=None, rocom_data_dir=str(legacy / "rocom"))
    monkeypatch.setattr(init_db, "settings", custom)
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE team_preset SET preset_name='日志内的队伍'")
        writer.commit()
        init_db.ensure_database_schema_current()
    with closing(connect(root / "app.db")) as db:
        assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "日志内的队伍"
    assert not (root / "rocom").exists()
    assert Path(custom.rocom_data_dir) == legacy / "rocom"
    init_db.ensure_database_schema_current()
    with closing(connect(source, "rw")) as db, db:
        db.execute("UPDATE team_preset SET preset_name='旧程序又写入'")
    with pytest.raises(RuntimeError, match="两份数据"):
        init_db.ensure_database_schema_current()


@pytest.mark.skipif(os.name != "nt", reason="Windows 文件只读属性")
def test_managed_readonly_repaired_only_after_backup(locations, monkeypatch):
    _, root = locations
    path = seed(root)
    path.chmod(stat.S_IREAD)
    try:
        def no_space(*args):
            raise OSError("磁盘已满")

        with monkeypatch.context() as patch:
            patch.setattr(user_storage, "snapshot", no_space)
            with pytest.raises(RuntimeError, match="磁盘已满"):
                init_db.ensure_database_schema_current()
            assert not os.access(path, os.W_OK)
        init_db.ensure_database_schema_current()
        assert os.access(path, os.W_OK)
        backup, = (root / "backups").glob("before-repair-*.db")
        with closing(connect(backup)) as db:
            assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "旧版队伍"
    finally:
        path.chmod(stat.S_IWRITE)


def test_conflict_never_overwrites_either_database(locations, monkeypatch):
    legacy, root = locations
    seed(legacy)
    seed(root)
    with pytest.raises(RuntimeError, match="两份数据"):
        init_db.ensure_database_schema_current()
    chosen = config.Settings(_env_file=None, rock_pvp_storage="user")
    monkeypatch.setattr(init_db, "settings", chosen)
    init_db.ensure_database_schema_current()
    assert not (root / user_storage.MARKER).exists()


def test_failed_upgrade_does_not_publish_or_overwrite(locations):
    legacy, root = locations
    source = seed(legacy)

    def fail(path):
        assert path != source
        raise RuntimeError("模拟升级失败")

    with pytest.raises(RuntimeError, match="模拟升级失败"):
        user_storage.prepare_storage(init_db.settings, fail)
    assert source.is_file() and not root.exists()
    init_db.ensure_database_schema_current()
    assert (root / "app.db").is_file()


def test_unwritable_legacy_directory_copies_committed_wal(locations, monkeypatch):
    """模拟源目录不允许 SQLite 建立共享内存，确认副本恢复已提交的日志。"""
    legacy, root = locations
    source = seed(legacy)
    snapshot = user_storage.snapshot

    def restricted(path, target):
        if path == source:
            error = sqlite3.OperationalError("readonly")
            error.sqlite_errorcode = sqlite3.SQLITE_READONLY_DIRECTORY
            raise error
        snapshot(path, target)

    monkeypatch.setattr(user_storage, "snapshot", restricted)
    with closing(sqlite3.connect(source)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("UPDATE team_preset SET preset_name='待合并'")
        db.commit()
        init_db.ensure_database_schema_current()
    with closing(connect(root / "app.db")) as db:
        assert db.execute("SELECT preset_name FROM team_preset").fetchone()[0] == "待合并"


@pytest.mark.skipif(os.name != "nt", reason="仅支持 Windows 回收站")
def test_preview_and_recycle_only_matching_migrated_files(locations, monkeypatch, tmp_path):
    legacy, root = locations
    source = seed(legacy)
    for file in ("rocom/a", "rocom/b", "packages/v1/c", "rule-candidates/d", "capture_agent/e"):
        path = legacy / file
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"original")
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE team_preset SET preset_name='旧版队伍2'")
        writer.commit()
        init_db.ensure_database_schema_current()
    assert user_storage.has_legacy_source(root)
    settings = init_db.settings
    (root / "rocom/b").write_bytes(b"modified")
    (legacy / "rocom/new").write_text("extra")
    (legacy / "other.db").write_text("extra")
    backup = (root / user_storage.BACKUP).read_bytes()

    def clean(**kwargs):
        return legacy_cleanup.cleanup_legacy(settings, LegacyCleanupRequest(**kwargs))

    with pytest.raises(ValueError, match="先预览"):
        clean(confirm=True, groups=["database"])
    plan = clean()
    groups = {item.group: item for item in plan.groups}
    assert groups["database"].files[0] == "app.db"
    assert groups["rocom"].files == ["rocom/a"] and groups["rocom"].skipped == 2
    assert "rule-candidates" not in groups
    assert source.exists() and (legacy / "rocom/a").exists()
    params = dict(groups=["database", "rocom", "packages"], confirm=True)
    (root / "rocom/a").write_bytes(b"altered!")
    with pytest.raises(ValueError, match="预览失效"):
        clean(**params, preview_token=plan.preview_token)
    (root / "rocom/a").write_bytes(b"original")

    def fail(folder):
        raise OSError("模拟回收失败")

    monkeypatch.setattr(legacy_cleanup, "_recycle_handler", lambda _: fail)
    with pytest.raises(ValueError, match="回收失败"):
        clean(**params, preview_token=clean().preview_token)
    assert source.exists() and (legacy / "packages/v1/c").exists()
    trash = tmp_path / "模拟回收站"
    monkeypatch.setattr(legacy_cleanup, "_recycle_handler", lambda _: lambda p: p.rename(trash))
    token = clean().preview_token
    assert clean(**params, preview_token=token).recycled
    assert (trash / "app.db").exists() and not source.exists()
    assert (trash / "rocom/a").is_file() and (trash / "packages/v1/c").is_file()
    for name in ("rocom/b", "rocom/new", "other.db", "rule-candidates/d", "capture_agent/e"):
        assert (legacy / name).is_file()
    assert (root / user_storage.BACKUP).read_bytes() == backup
    init_db.ensure_database_schema_current()
    with pytest.raises(ValueError, match="预览失效"):
        clean(**params, preview_token=token)


@pytest.mark.skipif(os.name != "nt", reason="仅支持 Windows 回收站")
def test_cleanup_rejects_unrelated_source_changes_and_links(locations):
    legacy, root = locations
    source = seed(legacy)
    (legacy / "rocom").mkdir()
    (legacy / "rocom/a").write_text("same")
    init_db.ensure_database_schema_current()
    settings = init_db.settings
    os.link(legacy / "rocom/a", legacy / "also-used")
    with closing(connect(source, "rw")) as db, db:
        db.execute("UPDATE team_preset SET preset_name='改动过'")
    plan = legacy_cleanup.cleanup_legacy(settings, LegacyCleanupRequest())
    assert len(plan.groups) == 2 and all(not item.files for item in plan.groups)
    custom = config.Settings(_env_file=None, rocom_data_dir=str(legacy / "rocom"))
    with pytest.raises(ValueError, match="资源仍在使用"):
        legacy_cleanup.cleanup_legacy(custom, LegacyCleanupRequest())
    (root / user_storage.MARKER).write_text('{"source":"C:/other/app.db"}')
    with pytest.raises(ValueError, match="迁移记录"):
        legacy_cleanup.cleanup_legacy(settings, LegacyCleanupRequest())

def test_snapshot_comparison_ignores_only_writer_version(locations):
    old, root = locations
    seed(old)
    init_db.ensure_database_schema_current()
    original = root / user_storage.BACKUP
    data = bytearray(original.read_bytes())
    data[96:100] = (3045003 if data[96:100] != (3045003).to_bytes(4, "big")
                    else 3051002).to_bytes(4, "big")
    copy = old / "test-copy.db"
    copy.write_bytes(data)
    assert user_storage.same_snapshot(original, copy)
    for offset in (95, 100, len(data) - 1):
        data[offset] ^= 1
        copy.write_bytes(data)
        assert not user_storage.same_snapshot(original, copy)
        data[offset] ^= 1

@pytest.mark.skipif(os.name != "nt", reason="仅支持 Windows 回收站")
def test_local_recycle_api_serializes_with_import(locations, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.v1.endpoints import data_packages
    from app.services import rocom_data_update_service as jobs

    legacy, root = locations
    source = seed(legacy)
    init_db.ensure_database_schema_current()
    monkeypatch.setattr(data_packages, "settings", init_db.settings)
    monkeypatch.setattr(jobs, "_jobs", {})
    app = FastAPI()
    app.include_router(data_packages.router)
    client = TestClient(app)
    client.headers["X-Legacy-Cleanup"] = "1"
    path = "/storage/legacy"
    preview = client.post(path, json={}).json()
    payload = {"confirm": True, "groups": ["database"], "preview_token": preview["preview_token"]}
    import_job = jobs._create_job({}, job_type="package_import")
    assert client.post(path, json=payload).status_code == 409
    assert source.exists()
    jobs._finish_job_success(import_job["job_id"], {})

    def validate_and_recycle(folder):
        with pytest.raises(RuntimeError, match="已有数据更新"):
            jobs._create_job({}, job_type="package_import")
        folder.rename(tmp_path / "模拟回收站")

    monkeypatch.setattr(legacy_cleanup, "_recycle_handler", lambda _: validate_and_recycle)
    assert client.post(path, json=payload).json()["recycled"]
    assert (root / "app.db").exists() and not source.exists()
    assert client.post(path, json=payload).status_code == 409
    assert all(job.status in {"succeeded", "failed"} for job in jobs._jobs.values())
