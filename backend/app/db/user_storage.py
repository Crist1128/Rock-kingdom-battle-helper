"""Windows 首次启动迁移。只在同盘暂存区操作副本，保留旧库和旧资源。"""

import json
import logging
import os
import shutil
import sqlite3
import stat
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

from app.core import config
from app.core.startup import report
from app.schemas.data_package import LocalStorageStatus
from app.services.data_packages.database import check, connect, revision, snapshot

MARKER = "storage-origin.json"
BACKUP = "backups/before-migration.db"
FOLDERS = ("packages", "rule-candidates", "rule-archives", "capture_agent")
logger = logging.getLogger("uvicorn.error")


def _signature(db: Path) -> list[list[int] | None]:
    """检测复制期间的写入，不能省略尚未合并的 WAL。"""
    result = []
    for suffix in ("", "-wal", "-journal"):
        try:
            info = Path(str(db) + suffix).stat()
        except FileNotFoundError:
            result.append(None)
        else:
            result.append([info.st_size, info.st_mtime_ns] if info.st_size else None)
    return result


def _is_link_or_junction(path: Path) -> bool:
    """用 lstat 识别符号链接和 Windows 目录联接，兼容 Python 3.11。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or (
        os.name == "nt"
        and getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT
    )


def _copy_tree(
    source: Path, target: Path, on_copy: Callable[[int], None] | None = None,
) -> None:
    """不继承 Windows 只读属性，也不跟随外部链接或目录联接。"""
    if _is_link_or_junction(source):
        raise RuntimeError(f"发现链接或目录联接，请确认实际数据位置：{source}")
    if source.is_dir():
        target.mkdir()
        for child in source.iterdir():
            _copy_tree(child, target / child.name, on_copy)
    elif source.is_file():
        if on_copy is None:
            shutil.copyfile(source, target)
        else:
            with source.open("rb") as src, target.open("xb") as dest:
                while chunk := src.read(1024 * 1024):
                    dest.write(chunk)
                    on_copy(len(chunk))
        if target.stat().st_size != source.stat().st_size:
            raise RuntimeError(f"复制期间文件发生变化：{source.name}")
    else:
        raise RuntimeError(f"无法读取旧数据文件：{source}")


def _snapshot_old(source: Path, backup: Path) -> None:
    """优先在线备份。只读目录无法建立共享内存时在临时副本上恢复日志。"""
    backup.parent.mkdir()
    try:
        snapshot(source, backup)
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 255
        if (
            code not in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY)
            and getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_IOERR_SHMOPEN
        ):
            raise
        with TemporaryDirectory(dir=backup.parent) as folder:
            clone = Path(folder) / "copy.db"
            for suffix in ("", "-wal", "-journal"):
                part = Path(str(source) + suffix)
                if part.exists():
                    _copy_tree(part, Path(str(clone) + suffix))
            with closing(connect(clone, "rw")) as db:
                check(db)
            snapshot(clone, backup)
    with closing(connect(backup)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
            return
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone():
            raise RuntimeError("旧库缺少 alembic_version，已停止迁移并保留原库。")
        revision(db)


def check_access(path: Path, *, repair_managed: bool = False) -> None:
    """验证 SQLite 文件与辅助文件的访问权限，检查目录能否创建和移除文件。"""
    with NamedTemporaryFile(dir=path.parent):
        pass
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            with Path(str(path) + suffix).open("r+b"):
                pass
        except FileNotFoundError:
            continue
    if not path.is_file():
        return
    info = path.stat()
    if (
        repair_managed and os.name == "nt"
        and info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    ):
        report(15, "正在备份并检查只读数据库")
        folder = path.parent / "backups"
        if _is_link_or_junction(folder) or info.st_nlink > 1:
            raise RuntimeError("检测到链接，已停止自动修复，请检查用户数据目录。")
        folder.mkdir(exist_ok=True)
        with closing(connect(path)) as db:
            revision(db)
        snapshot(path, folder / f"before-repair-{uuid4().hex}.db")
        if not os.path.samestat(info, path.stat()):
            raise RuntimeError("修复期间数据库已被替换，请重新启动。")
        path.chmod(stat.S_IWRITE)
        logger.info("用户库已备份并解除主文件只读属性。")
    with path.open("r+b"):
        pass


def same_snapshot(first: Path, second: Path) -> bool:
    """比较两个 SQLite 快照。只忽略备份工具写入的最后写入库版本号（96–99）。"""
    with first.open("rb") as left, second.open("rb") as right:
        header = left.read(100)
        other = right.read(100)
        if (len(header) != 100 or len(other) != 100
                or not header.startswith(b"SQLite format 3\0") or header[:96] != other[:96]):
            return False
        while chunk := left.read(1024 * 1024):
            if chunk != right.read(len(chunk)):
                return False
        return not right.read(1)


def _check_origin(root: Path, legacy_db: Path) -> None:
    """只有已识别的迁移来源可自动忽略，两个独立的库不得静默覆盖。"""
    marker = root / MARKER
    if marker.is_file():
        try:
            origin = json.loads(marker.read_text(encoding="utf-8"))
            if origin.get("source") == str(legacy_db):
                if origin.get("signature") == _signature(legacy_db):
                    return
                # 旧进程退出后可能只做了 WAL 检查点。比较一致快照，避免误判为双库。
                if (root / BACKUP).is_file():
                    with TemporaryDirectory(dir=root) as tmp:
                        copy = Path(tmp) / BACKUP
                        _snapshot_old(legacy_db, copy)
                        if same_snapshot(copy, root / BACKUP):
                            return
        except (ValueError, AttributeError):
            pass
    raise RuntimeError(
        f"检测到两份数据或旧库已更新，未覆盖任何数据库。用户库：{root / 'app.db'}，"
        f"项目库：{legacy_db}。请在 backend/.env 指定 ROCK_PVP_STORAGE=user "
        "使用用户库，或 ROCK_PVP_STORAGE=project 使用项目库，然后重启。"
    )


def _database_size(legacy: Path) -> int:
    return sum(entry[0] for entry in _signature(legacy / "app.db") if entry)


def migration_size(legacy: Path, *, include_assets: bool) -> int:
    """只读估算副本、升级前快照及资源占用，不创建迁移目录。"""
    folders = (*FOLDERS, "rocom") if include_assets else FOLDERS
    return sum(_size(legacy / name) for name in folders) + 2 * _database_size(legacy)


def prepare_storage(settings: config.Settings, upgrade: Callable[[Path], None]) -> bool:
    """在首次连接数据库之前执行。返回是否已对暂存库完成升级。"""
    root = settings.managed_root
    if root is None:
        return False
    legacy = config.DEFAULT_DATA_DIR.resolve()
    source = legacy / "app.db"
    target = root / "app.db"
    if root == legacy or root.is_relative_to(legacy) or legacy.is_relative_to(root):
        raise RuntimeError("用户目录和旧数据目录重叠，请指定独立的数据目录。")
    # 显式选择已有用户库时不依赖原项目目录仍然可读。
    if settings.rock_pvp_storage == "user":
        if not target.is_file() or not target.stat().st_size:
            raise RuntimeError("指定的用户库不存在或为空，请确认路径或改用 auto 自动迁移。")
        return False
    if target.is_file():
        if not target.stat().st_size and (root / MARKER).exists():
            raise RuntimeError("已迁移的用户库为空，请检查升级前备份，未创建空库。")
        if source.is_file() and source.stat().st_size:
            if not target.stat().st_size:
                raise RuntimeError("用户库为空但旧库仍有数据，请检查数据目录，未自动覆盖。")
            _check_origin(root, source)
        return False
    if root.exists() and any(root.iterdir()):
        raise RuntimeError(f"用户目录中已有文件但主库缺失，已停止创建空库：{root}")
    signature = _signature(source)
    if not signature[0]:
        if any(signature[1:]):
            raise RuntimeError("旧数据库缺失但仍有日志文件，请先恢复主库。")
        if not any((legacy / name).exists() for name in ("packages", "rocom")):
            root.mkdir(parents=True, exist_ok=True)
            return False

    logger.info("正在迁移旧数据库及本地资源，原目录将完整保留。请勿同时运行旧版本。")
    report(8, "正在统计旧版资料和可用空间")
    root.parent.mkdir(parents=True, exist_ok=True)
    folders = (*FOLDERS, "rocom") if settings.managed_assets else FOLDERS
    needed = migration_size(legacy, include_assets=settings.managed_assets)
    total = max(0, needed - 2 * _database_size(legacy))
    copied = 0

    def advance(size: int) -> None:
        nonlocal copied
        copied += size
        report(20 + min(60, 60 * copied // max(total, 1)), "正在迁移本地资料", copied, total)
    if shutil.disk_usage(root.parent).free < needed:
        raise RuntimeError(
            f"用户目录空间不足，迁移至少需要 {needed / 1024**2:.1f} MiB。原数据未变。"
        )
    with TemporaryDirectory(prefix=".rock-pvp-", dir=root.parent) as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir()
        backup = stage / BACKUP
        if signature[0]:
            report(14, "正在创建并校验旧库备份")
            _snapshot_old(source, backup)
            shutil.copyfile(backup, stage / "app.db")
        advance(0)
        for name in folders:
            if (legacy / name).exists():
                _copy_tree(legacy / name, stage / name, advance)
        report(82, "正在升级数据库副本")
        upgrade(stage / "app.db")
        report(88, "正在核对迁移结果")
        with closing(connect(stage / "app.db")) as db:
            check(db)
        if _signature(source) != signature:
            raise RuntimeError("迁移期间旧库有变化，请关闭旧程序后重试，未替换原库。")
        (stage / MARKER).write_text(
            json.dumps({"source": str(source), "signature": signature,
                        "managed_assets": settings.managed_assets}), encoding="utf-8"
        )
        # Windows 在同盘重命名时不会覆盖已存在的目标。空占位目录也保留原权限。
        if root.exists():
            if any(root.iterdir()):
                raise RuntimeError("迁移时目标目录已被使用，请关闭其他实例后重试。")
            # 仅对预先存在的空目录逐项发布，主库最后就位。
            for child in sorted(stage.iterdir(), key=lambda item: item.name == "app.db"):
                os.rename(child, root / child.name)
        else:
            os.rename(stage, root)
    logger.info("用户数据迁移完成，旧目录和升级前的备份均已保留。")
    return True


def _size(path: Path) -> int:
    """只统计实际文件，跳过链接和扫描期间已移除的临时文件。"""
    try:
        if _is_link_or_junction(path):
            return 0
        if path.is_dir():
            return sum(_size(item) for item in path.iterdir())
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def has_legacy_source(root: Path | None) -> bool:
    """仅看本项目迁移标记，启动时不扫描大目录，也不按标记中的路径访问文件。"""
    if root is None:
        return False
    legacy = config.DEFAULT_DATA_DIR
    marker = root / MARKER
    try:
        if _is_link_or_junction(marker) or _is_link_or_junction(legacy):
            return False
        origin = json.loads(marker.read_text(encoding="utf-8"))
        return origin.get("source") == str(legacy / "app.db") and legacy.is_dir()
    except (OSError, ValueError, AttributeError):
        return False


def inspect_storage(path: Path, assets: Path, managed: bool) -> LocalStorageStatus:
    """用户展开设置后检查可写性与完整性，不更改数据。"""
    issues = []
    try:
        check_access(path)
    except OSError:
        issues.append("数据库或目录无法写入。请停止后端并运行配置自检。")
    try:
        with closing(connect(path)) as db:
            check(db)
    except (ValueError, sqlite3.Error):
        issues.append("数据库完整性检查未通过，请保留现有文件并核对备份。")
    root = path.parent
    return LocalStorageStatus(
        database=str(path), assets=str(assets), managed=managed, can_open=os.name == "nt",
        database_bytes=_size(path) + _size(Path(str(path) + "-wal")),
        asset_bytes=_size(assets), archive_bytes=_size(root / "packages" / "v1"),
        backup_bytes=_size(root / "backups") if managed else 0,
        free_bytes=shutil.disk_usage(root).free, issues=issues,
        legacy_available=managed and has_legacy_source(root),
    )
