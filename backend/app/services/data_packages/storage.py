"""本机归档空间统计和带预览的清理。保留策略只作用于自动回滚点。"""

import hmac
import json
import re
import secrets
import shutil
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from app.schemas.data_package import PackageInfo
from app.services.data_packages.archive import encode

_SECRET = secrets.token_bytes(32)


def history_file(directory: Path, package_id: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", package_id):
        raise ValueError("无效历史编号")
    path = directory / f"{package_id}.zip"
    if not path.is_file() or path.resolve() != path:
        raise ValueError("历史数据包不存在")
    return path


def history(directory: Path) -> list[dict]:
    records = []
    for path in directory.glob("*.zip"):
        try:
            with ZipFile(history_file(directory, path.stem)) as archive:
                if archive.getinfo("manifest.json").file_size > 4 * 1024**2:
                    continue
                manifest = json.loads(archive.read("manifest.json"))
                if manifest["package_id"] == path.stem:
                    item = PackageInfo.model_validate({**manifest, "size": path.stat().st_size})
                    records.append(item.model_dump())
        except (OSError, BadZipFile, ValueError, KeyError, TypeError):
            continue
    return sorted(records, key=lambda r: r["created_at"], reverse=True)


def retention(directory: Path) -> int | None:
    try:
        value = json.loads((directory / "retention.json").read_bytes())["keep"]
        return value if type(value) is int and 1 <= value <= 999 else None
    except (ValueError, KeyError, OSError, TypeError):
        return None


def usage(directory: Path, records: list[dict]) -> dict:
    managed = sum(row["size"] for row in records)
    total = sum(
        p.stat().st_size for p in directory.glob("*.zip") if p.is_file() and not p.is_symlink()
    )
    return {
        "total_bytes": total,
        "unmanaged_bytes": max(0, total - managed),
        "free_bytes": shutil.disk_usage(directory.parent.parent).free,
        "by_kind": {
            k: sum(r["size"] for r in records if r["kind"] == k)
            for k in ("public", "auto", "personal")
        },
        "auto_keep": retention(directory),
        "protected_id": next((r["package_id"] for r in records if r["kind"] == "auto"), None),
    }


def _remove(directory: Path, items: list[dict]) -> list[str]:
    failures = []
    for item in items:
        key = item["package_id"]
        try:
            path = history_file(directory, key)
            if path.stat().st_size != item["size"]:
                failures.append(key)
                continue
            path.unlink()
        except (OSError, ValueError):
            failures.append(key)
    return failures


def cleanup(
    directory: Path,
    *,
    ids: list[str],
    keep: int | None,
    save_policy: bool,
    preview_token: str | None = None,
) -> dict:
    """手动删除与按数量清理互斥，计划绑定当时的文件状态。"""
    if ids and (keep is not None or save_policy):
        raise ValueError("请分开执行手动删除和数量清理")
    if not ids and keep is None and not save_policy:
        raise ValueError("请选择要清理的归档")
    if keep is not None and not 1 <= keep <= 999:
        raise ValueError("请保留 1 至 999 个自动备份")
    records = history(directory)
    autos = [r for r in records if r["kind"] == "auto"]
    if ids:
        selected = [r for r in records if r["package_id"] in ids]
        if len(selected) != len(ids) or (autos and autos[0] in selected):
            raise ValueError("归档不存在、重复或是最新自动回滚点，请刷新后重试")
    else:
        selected = autos[keep:] if keep is not None else []
    signature = [(r, history_file(directory, r["package_id"]).stat().st_mtime_ns) for r in records]
    token = hmac.digest(
        _SECRET,
        encode([str(directory), signature, ids, keep, save_policy, retention(directory)]),
        "sha256",
    ).hex()
    result = {
        "cleanup_items": selected,
        "cleanup_bytes": sum(r["size"] for r in selected),
        "save_policy": save_policy,
        "keep": keep,
        "warnings": [],
    }
    if not preview_token:
        return {**result, "cleanup_token": token}
    if not hmac.compare_digest(token, preview_token):
        raise ValueError("归档或保留策略已变化，请重新预览")
    if save_policy:
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / f"{uuid4().hex}.tmp"
        try:
            tmp.write_bytes(encode({"keep": keep}))
            tmp.replace(directory / "retention.json")
        finally:
            tmp.unlink(missing_ok=True)
    failures = _remove(directory, selected)
    return {
        **result,
        "cleaned": len(selected) - len(failures),
        "warnings": [f"清理失败：{x}" for x in failures],
    }


def trim(directory: Path, protected: str) -> list[str]:
    """仅成功提交后应用用户已确认的策略，无论系统时间如何都保留本次回滚点。"""
    keep = retention(directory)
    if keep is None:
        return []
    autos = [r for r in history(directory) if r["kind"] == "auto"]
    if not autos or autos[0]["package_id"] != protected:
        return ["自动备份顺序异常，本次跳过清理"]
    return [f"自动清理失败：{x}" for x in _remove(directory, autos[keep:])]
