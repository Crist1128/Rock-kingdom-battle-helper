"""己方配置本地自检。只读打开实际 SQLite，在内存副本中模拟首次保存。"""

import os
import sqlite3
import sys
import traceback
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile


def backend_dir() -> Path:
    """脚本可放在项目根目录、scripts 或 backend 下。"""
    for base in (Path(__file__).resolve().parent, Path.cwd()):
        for folder in (base / "backend", base, base.parent / "backend"):
            if (folder / "app/services/player_build_service.py").is_file():
                return folder.resolve()
    raise FileNotFoundError("未找到项目")


def diagnose() -> int:
    """只打印版本、检查结果和代码定位，不输出数据库内容、SQL 参数或用户路径。"""
    stage = "定位项目，请将脚本放在项目目录内"
    try:
        root = backend_dir()
        os.chdir(root)
        sys.path.insert(0, str(root))
        stage = "加载后端，请使用启动项目时的 Python 环境"
        print("Python", sys.version.split()[0], "SQLite", sqlite3.sqlite_version)
        for package in ("SQLAlchemy", "fastapi", "pydantic"):
            print(package, version(package))
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from app.core.config import settings
        from app.schemas.player_build import PlayerElfBuildCreate
        from app.services.player_build_service import PlayerElfBuildService

        path = settings.sqlite_file_path
        if not path or not path.is_file():
            print("未找到本地数据库，请确认已启动过后端并在同一环境运行。")
            return 1
        stage = "检查数据库目录写权限"
        if not os.access(path, os.W_OK):
            print("数据库文件只读，请检查文件属性和写入权限。")
            return 1
        with NamedTemporaryFile(dir=path.parent):
            pass
        stage = "只读复制数据库"
        engine = create_engine("sqlite://")
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src:
                with engine.connect() as conn:
                    copy = conn.connection.driver_connection
                    src.backup(copy)
                    copy.execute("PRAGMA trusted_schema=OFF")
                    copy.execute("PRAGMA foreign_keys=ON")
                    stage = "检查表结构"
                    rev = copy.execute("SELECT version_num FROM alembic_version").fetchone()
                    print("迁移版本", rev[0] if rev else "缺失")
                    for table in ("player_elf_build", "player_elf_build_skill"):
                        if not copy.execute(f"PRAGMA table_info({table})").fetchall():
                            print("缺少表", table)
                            return 1
                    columns = {r[1] for r in copy.execute("PRAGMA table_info(player_elf_build)")}
                    print("配置血脉字段", "存在" if "bloodline" in columns else "缺失")
                    stage = "读取图鉴和性格"
                    elf = copy.execute(
                        "SELECT elf_id FROM elf_definition WHERE deleted_at IS NULL LIMIT 1"
                    ).fetchone()
                    nature = copy.execute(
                        "SELECT nature_id FROM nature_definition WHERE deleted_at IS NULL LIMIT 1"
                    ).fetchone()
                    skills = [r[0] for r in copy.execute(
                        "SELECT skill_id FROM skill_definition WHERE deleted_at IS NULL "
                        "AND skill_id NOT LIKE 'core_%' LIMIT 4"
                    )]
            if not elf or not nature or len(skills) < 4:
                print("缺少精灵、性格或技能资料，请先检查公共数据包导入结果。")
                return 1
            stage = "内存副本创建配置"
            with Session(engine, autoflush=False) as db:
                service = PlayerElfBuildService(db)
                result = service.create_build(PlayerElfBuildCreate(
                    elf_id=elf[0], nature_id=nature[0], skill_ids=skills,
                    individual_talent_distribution={"hp": 10, "speed": 9},
                ))
                stage = "内存副本回读技能槽"
                if service.get_build(result.build_id).skill_ids != skills:
                    print("保存后四个技能槽不一致。")
                    return 1
        finally:
            engine.dispose()
        print("内存副本保存与回读成功。未向原库写入配置，实际写锁和具体选宠仍需现场核对。")
        return 0
    except Exception as exc:
        original = getattr(exc, "orig", exc)
        print("失败阶段", stage)
        print("异常", type(exc).__name__, getattr(original, "sqlite_errorname", ""))
        frames = traceback.extract_tb(exc.__traceback__)
        local = [f for f in frames if "site-packages" not in Path(f.filename).parts]
        for frame in local[-5:] + [f for f in frames[-2:] if f not in local]:
            print(Path(frame.filename).name, frame.lineno, frame.name)
        return 1


if __name__ == "__main__":
    raise SystemExit(diagnose())
