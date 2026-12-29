"""数据库启动初始化测试。"""

import logging
import sqlite3

from app.core.config import BACKEND_DIR, Settings, settings
from app.db.init_db import ensure_database_schema_current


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
