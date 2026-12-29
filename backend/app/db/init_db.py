"""
数据库初始化模块。

本模块提供数据库初始化功能，包括：
- 创建数据库文件目录（如果不存在）
- 通过 Alembic 创建或迁移所有定义的数据表
- 拒绝自动处理已有业务表但缺少迁移版本的异常库，避免误判结构

可作为独立脚本运行，也可作为应用启动流程的一部分调用。
"""

import os
import sqlite3
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError

from alembic import command
from app.core.config import BACKEND_DIR, settings
from app.core.startup import report
from app.db.user_storage import check_access, prepare_storage
from app.services.data_packages.database import snapshot


def ensure_database_schema_current() -> None:
    """先处理旧库迁移，仅对托管的用户库执行备份后的只读属性修复。"""
    path = settings.sqlite_file_path
    if path is None:
        _upgrade_database()
        return
    hint = (
        "请停止后端，在项目根目录用同一 Python 环境运行 "
        r"python -X utf8 .\scripts\diagnose_player_build.py。"
        "保留原库及 WAL 文件，不要清空数据。"
    )
    try:
        if prepare_storage(settings, _upgrade_database):
            return
        managed = settings.managed_root is not None
        if not managed and path.is_file() and not os.access(path, os.W_OK):
            raise RuntimeError(f"[SQLITE_READONLY] 数据库文件不可写：{path}。{hint}")
        path.parent.mkdir(parents=True, exist_ok=True)
        check_access(path, repair_managed=managed)
        report(32, "正在检查数据库版本")
        _upgrade_database()
    except PermissionError as exc:
        raise RuntimeError(f"数据库文件或目录访问被拒绝：{exc.filename or path}。{hint}") from exc
    except OSError as exc:
        raise RuntimeError(f"数据目录准备失败：{exc}。请检查剩余空间与访问权限。") from exc
    except (OperationalError, sqlite3.OperationalError) as exc:
        original = getattr(exc, "orig", exc)
        code = getattr(original, "sqlite_errorcode", None)
        if code is None or (code & 0xFF) != sqlite3.SQLITE_READONLY:
            raise
        name = getattr(original, "sqlite_errorname", "SQLITE_READONLY")
        raise RuntimeError(
            f"[{name}] SQLite 无法写入 {path}。请检查数据库和所在目录的修改权限。{hint}"
        ) from exc


def _upgrade_database(staged: Path | None = None) -> None:
    """确保数据库结构已迁移到 Alembic 最新版本。

    该函数用于后端启动前置检查：如果默认 SQLite 文件不存在或是空库，直接执行
    ``alembic upgrade head`` 自动建表；如果已有 ``alembic_version``，也会继续补齐未执行
    的迁移。这样新电脑或空库不会在核心规则自检时因为缺表而启动失败。

    对于“已有业务表但没有 alembic_version”的历史/异常库，不自动猜测版本，避免把不明
    结构误当成最新库处理。
    """
    url = f"sqlite:///{staged.as_posix()}" if staged else settings.database_url
    db_engine = create_engine(url)
    current = None
    try:
        inspector = inspect(db_engine)
        table_names = set(inspector.get_table_names())
        if "alembic_version" in table_names:
            with db_engine.connect() as connection:
                current = connection.scalar(text("SELECT version_num FROM alembic_version"))
    finally:
        db_engine.dispose()

    has_version_table = "alembic_version" in table_names
    if not has_version_table and table_names:
        raise RuntimeError(
            "数据库已有表但缺少 alembic_version，无法安全自动迁移；"
            "请先备份数据库，并手动确认迁移版本或重建空库。"
        )

    alembic_config = Config(str(BACKEND_DIR / "alembic.ini"))
    # 应用内运行迁移时沿用宿主日志配置，避免 fileConfig 禁用 uvicorn.error。
    alembic_config.attributes["configure_logger"] = False
    location = str(BACKEND_DIR / "alembic").replace("%", "%%")
    alembic_config.set_main_option("script_location", location)
    alembic_config.attributes["prepared_url"] = url
    if current and current == ScriptDirectory.from_config(alembic_config).get_current_head():
        return
    if current and not staged and settings.managed_root:
        report(45, "正在备份升级前的数据库")
        folder = settings.managed_root / "backups"
        folder.mkdir(exist_ok=True)
        snapshot(settings.managed_root / "app.db", folder / f"before-upgrade-{uuid4().hex}.db")
    if not staged:
        report(65, "正在升级数据库结构" if current else "正在创建数据库")
    command.upgrade(alembic_config, "head")


def init_db() -> None:
    """
    初始化数据库。

    执行以下操作：
    1. 如果配置的是 SQLite 数据库，确保数据库文件所在目录存在
    2. 使用 Alembic 迁移到最新数据库结构

    注意：此函数不会删除已有数据，仅创建不存在的表。
    保留该入口是为了兼容现有 importer/service 调用，实际建表统一由 Alembic 负责。
    """
    ensure_database_schema_current()


# 当作为独立脚本运行时，执行数据库初始化
if __name__ == "__main__":
    init_db()
