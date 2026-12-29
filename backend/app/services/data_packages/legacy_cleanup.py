"""只核对本项目旧版副本。清理凭据绑定扫描内容，回收失败不降级为永久删除。"""

import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import stat
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from app.core import config
from app.db.user_storage import BACKUP, MARKER, check_access, has_legacy_source, same_snapshot
from app.schemas.data_package import (
    LegacyCleanupGroup,
    LegacyCleanupRequest,
    LegacyCleanupResult,
    LegacyGroup,
)
from app.services.data_packages.database import check, connect, revision, snapshot

_SECRET = secrets.token_bytes(32)
_LOCK = Lock()
_FOLDERS: tuple[LegacyGroup, ...] = ("rocom", "packages", "capture_agent")
# 文件名、长度、修改时间和内容摘要。数据库与日志必须作为整体处理。
Inventory = dict[Path, tuple[int, int, str]]


def _safe(path: Path) -> os.stat_result:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
        raise ValueError("发现链接或重解析点，已保留")
    return info


def _fingerprint(path: Path) -> tuple[int, int, str]:
    info = _safe(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("仅支持普通文件")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return info.st_size, info.st_mtime_ns, digest


def _duplicates(
    old: Path, root: Path, relative: Path, cutoff: int, inventory: Inventory,
) -> int:
    """逐层验证两端，禁止遍历联接。未迁移或后来改过的内容留在原位。"""
    try:
        source = old / relative
        target = root / relative
        info = _safe(source)
        other = _safe(target)
        if stat.S_ISDIR(info.st_mode) and stat.S_ISDIR(other.st_mode):
            return sum(
                _duplicates(old, root, relative / child.name, cutoff, inventory)
                for child in sorted(source.iterdir())
            )
        if info.st_mtime_ns <= cutoff and info.st_size == other.st_size:
            fingerprint = _fingerprint(source)
            if fingerprint[2] == _fingerprint(target)[2]:
                inventory[relative] = fingerprint
                return 0
    except (OSError, ValueError):
        pass
    return 1


def _old_database(old: Path, root: Path, origin: dict) -> Inventory:
    """在隔离副本重放旧 WAL，避免预览时打开原库导致检查点或修改日志。"""
    _safe(root / "backups")
    backup = root / BACKUP
    _safe(backup)
    if not origin.get("signature", [None])[0]:
        raise ValueError("迁移时没有旧库")
    inventory: Inventory = {}
    with TemporaryDirectory(dir=root) as tmp:
        clone = Path(tmp) / "old.db"
        for suffix in ("", "-wal", "-journal", "-shm"):
            relative = Path("app.db" + suffix)
            source = old / relative
            try:
                fingerprint = _fingerprint(source)
            except FileNotFoundError:
                if not suffix:
                    raise
                continue
            inventory[relative] = fingerprint
            if suffix == "-journal" and fingerprint[0]:
                raise ValueError("旧库有未处理的事务日志，请保留旧库")
            if suffix != "-shm":
                shutil.copyfile(source, Path(str(clone) + suffix))
        result = Path(tmp) / "snapshot.db"
        snapshot(clone, result)
        if not same_snapshot(result, backup):
            raise ValueError("旧库与迁移快照不一致，请保留旧库")
    return inventory


def _recycle_handler(old: Path) -> Callable[[Path], None]:
    """仅使用 Windows 现代回收站实现，缺少组件时拒绝操作。"""
    try:
        import win32file
        from send2trash.win.modern import send2trash
    except ImportError as exc:
        raise ValueError(
            '缺少回收站组件。请在后端环境运行 python -m pip install '
            '"Send2Trash[win32]>=1.8.2,<2" 后重启。'
        ) from exc
    if win32file.GetDriveType(old.anchor) != win32file.DRIVE_FIXED:
        raise ValueError("仅支持本机固定磁盘的回收站，已保留原文件。")
    return lambda path: send2trash(str(path))


def _move(old: Path, inventory: Inventory) -> str:
    """合并为一个可还原的回收站项目，移动后再次核对。失败时不覆盖新文件。"""
    recycle = _recycle_handler(old)
    folder = old / ("旧版对战资料-" + uuid4().hex[:12])
    folder.mkdir()
    moved = []
    directories = {folder}
    try:
        for relative in inventory:
            source = old / relative
            if source.resolve(strict=True) != source:
                raise ValueError("旧目录已改变，请重新预览")
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            directories.update(folder / parent for parent in relative.parents)
            source.rename(target)
            moved.append(relative)
        if any(_fingerprint(folder / name) != value for name, value in inventory.items()):
            raise ValueError("移动期间旧文件发生变化，请重新预览")
        recycle(folder)
        if folder.exists():
            raise ValueError("系统未完成回收，请检查回收站设置")
    except Exception as exc:
        for name in reversed(moved):
            try:
                if not (old / name).exists():
                    (folder / name).rename(old / name)
            except OSError:
                pass
        # 只移除本次创建且已经为空的目录，绝不递归删除。
        for parent in sorted(directories, reverse=True):
            try:
                parent.rmdir()
            except OSError:
                pass
        if folder.exists() or any(not (old / name).is_file() for name in moved):
            raise ValueError(f"回收未完成，请检查 {folder} 和回收站，勿运行旧版。") from exc
        if isinstance(exc, ValueError):
            raise
        raise ValueError("回收失败，请关闭旧程序，检查文件权限及回收站。") from exc
    return folder.name


def cleanup_legacy(
    settings: config.Settings, request: LegacyCleanupRequest,
) -> LegacyCleanupResult:
    """本机预览与确认走相同的完整检查，不接受前端传入目录或文件列表。"""
    if request.confirm != bool(request.preview_token) or request.confirm != bool(request.groups):
        raise ValueError("请先预览，再选择需要回收的分组并确认")
    if not _LOCK.acquire(blocking=False):
        raise ValueError("已有旧数据检查或清理任务在执行")
    try:
        return _run(settings, request)
    finally:
        _LOCK.release()


def _run(settings: config.Settings, request: LegacyCleanupRequest) -> LegacyCleanupResult:
    root = settings.managed_root
    old = config.DEFAULT_DATA_DIR
    if os.name != "nt" or root is None or not has_legacy_source(root):
        raise ValueError("没有匹配本项目的迁移记录，无法清理")
    if (old.resolve() != old or root.resolve() != root
            or root.is_relative_to(old) or old.is_relative_to(root)):
        raise ValueError("使用中的目录与旧版目录不独立，已停止清理")
    _safe(root)
    _safe(old)
    _safe(root / "app.db")
    check_access(root / "app.db")
    with closing(connect(root / "app.db")) as db:
        revision(db)
        check(db)
    marker = root / MARKER
    cutoff = _safe(marker).st_mtime_ns
    origin = json.loads(marker.read_text(encoding="utf8"))
    if not isinstance(origin.get("signature"), list) or len(origin["signature"]) != 3:
        raise ValueError("迁移记录不完整，请保留旧数据")
    assets = Path(settings.rocom_data_dir).resolve()
    if assets.is_relative_to(old) or old.is_relative_to(assets):
        raise ValueError("当前资源仍在使用旧目录，请保留旧数据")
    plans = {}
    groups = []
    for key in ("database", *_FOLDERS):
        inventory: Inventory = {}
        reason = ""
        skipped = 0
        if key == "database":
            if not (old / "app.db").exists():
                continue
            try:
                inventory = _old_database(old, root, origin)
            except (OSError, sqlite3.Error, ValueError):
                skipped = 1
                reason = "无法确认旧库与迁移前快照一致，保留旧库和日志。"
        elif not (old / key).exists():
            continue
        elif key in ("rocom", "capture_agent") and (
            not settings.managed_assets or origin.get("managed_assets") is False
        ):
            skipped = 1
            reason = "资源路径有自定义配置，保留原目录。"
        else:
            skipped = _duplicates(old, root, Path(key), cutoff, inventory)
        if not inventory and not skipped:
            continue
        groups.append(LegacyCleanupGroup(
            group=key, files=[p.as_posix() for p in inventory],
            size=sum(value[0] for value in inventory.values()), skipped=skipped, reason=reason,
        ))
        plans[key] = inventory
    payload = json.dumps([str(old), str(root), origin, cutoff, {
        key: [(str(p), value) for p, value in files.items()] for key, files in plans.items()
    }]).encode()
    token = hmac.digest(_SECRET, payload, "sha256").hex()
    if not request.confirm:
        return LegacyCleanupResult(directory=str(old), groups=groups, preview_token=token)
    if not hmac.compare_digest(token, request.preview_token) or any(
        not plans.get(key) for key in request.groups
    ):
        raise ValueError("预览失效或文件已变化，请重新扫描")
    selected = {name: fp for key in request.groups for name, fp in plans[key].items()}
    recycled = _move(old, selected)
    return LegacyCleanupResult(
        directory=str(old), groups=[g for g in groups if g.group in request.groups],
        recycled=recycled,
    )
