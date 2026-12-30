"""己方配置自检。默认仅诊断，显式修复时先备份再解除 Windows 数据库只读属性。"""

import argparse
import os
import sqlite3
import stat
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


def check_access(path: Path, *, fix_readonly: bool) -> bool:
    """分开检查目录、辅助文件和主文件，绝不递归修改用户权限。"""
    try:
        with NamedTemporaryFile(dir=path.parent):
            pass
    except PermissionError:
        print("数据库目录无法创建或删除临时文件。请检查当前用户对所在目录的修改权限。")
        return False

    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        try:
            with sidecar.open("r+b"):
                pass
        except FileNotFoundError:
            continue
        except PermissionError:
            print(f"数据库 {suffix} 辅助文件不可写，请停止相关程序并检查权限。不要删除它。")
            return False

    info = path.stat()
    if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
        if not fix_readonly:
            print("检测到 Windows 数据库文件只读属性。请先停止后端和数据库工具。")
            script = Path(__file__).resolve()
            root = backend_dir().parent
            if script.is_relative_to(root):
                print("以下命令将先备份，再取消该文件的只读属性。确认后在项目根目录执行：")
                print(f'python -X utf8 "{script.relative_to(root)}" --fix-readonly')
            else:
                print("请将脚本放入项目根目录，再运行自检。")
            return False
        from app.services.data_packages.database import connect, snapshot

        with closing(connect(path)) as source:
            rows = source.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {row[0] for row in rows}
            if not {"alembic_version", "player_elf_build", "elf_definition"} <= tables:
                print("未识别到本项目数据库，未修改文件属性。")
                return False
        with NamedTemporaryFile(
            dir=path.parent, prefix="before-readonly-fix-", suffix=".db", delete=False
        ) as backup:
            target = Path(backup.name)
        try:
            snapshot(path, target)
        except Exception:
            print("备份或校验失败，未修改原库属性。请勿使用未验证的备份。")
            raise
        print("已在原库同目录生成并校验备份", target.name)
        if not os.path.samestat(info, path.stat()):
            print("数据库文件已被替换，停止修复。")
            return False
        path.chmod(stat.S_IWRITE)
        print("已取消数据库主文件的只读属性。")
    try:
        # 不写入任何字节。Windows 的 os.access 不能完整反映当前用户的实际权限。
        with path.open("r+b"):
            pass
    except PermissionError:
        print("主文件无法以读写方式打开，请检查当前用户的修改权限及其他程序占用情况。")
        return False
    return True


def diagnose(*, fix_readonly: bool = False) -> int:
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
        if settings.managed_root and path and not path.exists():
            from app.core.config import DEFAULT_DATA_DIR
            from app.db.user_storage import migration_size

            if (DEFAULT_DATA_DIR / "app.db").is_file():
                size = migration_size(DEFAULT_DATA_DIR, include_assets=settings.managed_assets)
                print(f"迁移预览：数据库快照及资料预计占用 {size / 1024**2:.1f} MiB。")
                print("检测到旧版项目数据库。请启动后端自动迁移，原库保持不变。")
                return 0
        if not path or not path.is_file():
            print("未找到本地数据库，请确认已启动过后端并在同一环境运行。")
            return 1
        stage = "检查数据库文件和目录权限"
        if not check_access(path, fix_readonly=fix_readonly):
            return 1
        if fix_readonly:
            print("文件与目录访问检查通过。请重新启动后端完成迁移，再运行默认自检。")
            return 0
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
                    if "bloodline" not in columns:
                        print("请重启后端完成血脉字段迁移，再重新自检。不要手工修改迁移版本。")
                        return 1
                    runtime = {r[1] for r in copy.execute("PRAGMA table_info(battle_elf_state)")}
                    if "level" not in columns or "level" not in runtime:
                        print("配置或战斗等级字段缺失，请重启后端完成迁移后再自检。")
                        return 1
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fix-readonly", action="store_true", help="备份后取消 Windows 主库只读属性"
    )
    raise SystemExit(diagnose(fix_readonly=parser.parse_args().fix_readonly))
