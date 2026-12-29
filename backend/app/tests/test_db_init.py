"""数据库启动初始化测试。"""

import logging
import os
import runpy
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing

import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import BACKEND_DIR, Settings, settings
from app.db.init_db import ensure_database_schema_current


@pytest.mark.skipif(os.name != "nt", reason="仅 Windows 文件只读属性")
def test_readonly_upgrade_requires_explicit_repair_and_backup(tmp_path, monkeypatch) -> None:
    """用真实的 0014 库验证默认诊断、显式修复、自动升级及备份可读。"""
    path = tmp_path / "旧版 数据库.db"
    url = f"sqlite:///{path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(settings, "database_url", url)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "0014_lineup_order"],
        cwd=BACKEND_DIR, check=True,
    )
    script = BACKEND_DIR.parent / "scripts" / "diagnose_player_build.py"
    cmd = [sys.executable, "-X", "utf8", str(script)]
    path.chmod(stat.S_IREAD)
    try:
        with pytest.raises(RuntimeError, match="SQLITE_READONLY.*diagnose_player_build"):
            ensure_database_schema_current()
        preview = subprocess.run(cmd, capture_output=True, encoding="utf-8", check=False)
        assert preview.returncode == 1 and "--fix-readonly" in preview.stdout
        assert not os.access(path, os.W_OK)
        assert not list(tmp_path.glob("before-readonly-fix-*.db"))
        subprocess.run([*cmd, "--fix-readonly"], check=True)
        assert os.access(path, os.W_OK)
        ensure_database_schema_current()
        backup, = tmp_path.glob("before-readonly-fix-*.db")
        for db, expected in ((path, "0015_player_build_bloodline"), (backup, "0014_lineup_order")):
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
                assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
                    expected,
                )
    finally:
        path.chmod(stat.S_IWRITE)


@pytest.mark.skipif(os.name != "nt", reason="仅 Windows 文件只读属性")
def test_readonly_repair_stops_on_failed_backup(tmp_path, monkeypatch) -> None:
    """备份失败时不应取消原库只读属性。"""
    path = tmp_path / "app.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{path.as_posix()}")
    ensure_database_schema_current()
    script = BACKEND_DIR.parent / "scripts" / "diagnose_player_build.py"
    check_access = runpy.run_path(str(script))["check_access"]

    def fail_backup(*args):
        raise OSError("备份失败")

    monkeypatch.setattr("app.services.data_packages.database.snapshot", fail_backup)
    path.chmod(stat.S_IREAD)
    try:
        with pytest.raises(OSError, match="备份失败"):
            check_access(path, fix_readonly=True)
        assert not os.access(path, os.W_OK)
    finally:
        path.chmod(stat.S_IWRITE)


def test_readonly_extended_error_does_not_mask_lock_errors(tmp_path, monkeypatch) -> None:
    """区分目录只读和数据库忙，保留驱动原始异常。"""
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp_path.as_posix()}/test.db")
    error = sqlite3.OperationalError()
    error.sqlite_errorcode = sqlite3.SQLITE_READONLY_DIRECTORY
    error.sqlite_errorname = "SQLITE_READONLY_DIRECTORY"

    def fail_upgrade():
        raise OperationalError(None, None, error)

    monkeypatch.setattr("app.db.init_db._upgrade_database", fail_upgrade)
    with pytest.raises(RuntimeError, match="SQLITE_READONLY_DIRECTORY.*diagnose_player_build"):
        ensure_database_schema_current()
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    with pytest.raises(OperationalError):
        ensure_database_schema_current()


def test_startup_accepts_example_and_json_cors(monkeypatch) -> None:
    """示例文件直接复制即可用，已有 JSON 配置仍可正常读取。"""
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    config = Settings(_env_file=BACKEND_DIR / ".env.example")
    assert config.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5174"]')
    assert Settings(_env_file=None).cors_origins == ["http://localhost:5174"]


def test_ensure_database_schema_current_creates_empty_sqlite_db(tmp_path, monkeypatch) -> None:
    """空 SQLite 库应能在后端启动前自动执行 Alembic 建表。"""
    original_database_url = settings.database_url
    logger = logging.getLogger("uvicorn.error")
    monkeypatch.setattr(logger, "disabled", False)
    db_path = tmp_path / "empty_app.db"
    settings.database_url = f"sqlite:///{db_path.as_posix()}"
    try:
        ensure_database_schema_current()
        assert not logger.disabled

        connection = sqlite3.connect(db_path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "select name from sqlite_master where type='table'"
                ).fetchall()
            }
            version = connection.execute("select version_num from alembic_version").fetchone()[0]
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(battle_elf_state)")
            }
            build_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(player_elf_build)")
            }
        finally:
            connection.close()
    finally:
        settings.database_url = original_database_url

    assert "nature_definition" in tables
    assert "skill_definition" in tables
    assert "elf_evolution_chain" in tables
    assert "elf_evolution_stage" in tables
    assert "package_module_version" in tables
    assert "lineup_order" in columns
    assert "bloodline" in build_columns
    assert version == "0015_player_build_bloodline"


def test_ensure_database_schema_current_rejects_unversioned_non_empty_db(tmp_path) -> None:
    """已有表但缺迁移版本的异常库不能静默当作最新库。"""
    original_database_url = settings.database_url
    db_path = tmp_path / "partial_app.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("create table legacy_table (id integer primary key)")
        connection.commit()
    finally:
        connection.close()

    settings.database_url = f"sqlite:///{db_path.as_posix()}"
    try:
        try:
            ensure_database_schema_current()
        except RuntimeError as exc:
            assert "缺少 alembic_version" in str(exc)
        else:
            raise AssertionError("应拒绝已有表但无 alembic_version 的异常库")
    finally:
        settings.database_url = original_database_url
