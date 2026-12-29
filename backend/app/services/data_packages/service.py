"""离线分发、试导入、自动备份和历史回滚的事务边界。"""

from __future__ import annotations

import hmac
import secrets
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.services.data_packages import storage, versions
from app.services.data_packages.archive import (
    FOLDERS,
    Progress,
    build_archive,
    digest,
    encode,
    image_module,
    images,
    read_archive,
    safe_image_path,
)
from app.services.data_packages.catalog import (
    MODULES,
    PARTS,
    apply_catalog,
    check_catalog,
    difference,
    read_catalog,
    validate_catalog,
)
from app.services.data_packages.database import (
    check,
    clear_snapshot,
    compatible,
    connect,
    reset_counts,
    restore,
    revision,
    snapshot,
)
from app.services.data_packages.integrity import damaged_images, report, require_publishable

_PREVIEW_SECRET = secrets.token_bytes(32)


def _quiet(percent: int, message: str) -> None:
    pass


def _selection(requested: list[str] | None, available: list[str]) -> list[str]:
    selected = available if requested is None else requested
    if not selected or not set(selected) <= set(available) or len(set(selected)) != len(selected):
        raise ValueError("请选择包内有效且不重复的模块")
    return [m for m in MODULES if m in selected]


def _put(root: Path, name: str, raw: bytes | None) -> None:
    path = safe_image_path(root, name)
    if raw is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(uuid4().hex + ".tmp")
    try:
        tmp.write_bytes(raw)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class PackageService:
    def __init__(self, db_path: Path, root: Path):
        self.db_path = db_path.resolve()
        self.root = root.resolve()
        self.directory = self.db_path.parent / "packages" / "v1"

    def history_file(self, package_id: str) -> Path:
        return storage.history_file(self.directory, package_id)

    def status(self) -> dict:
        history = storage.history(self.directory)
        with closing(connect(self.db_path)) as db:
            db.execute("BEGIN")
            counts = read_catalog(db, counts_only=True)
            for module, folders in FOLDERS.items():
                counts[module] = sum(
                    1
                    for folder in folders
                    for path in (self.root / folder).glob("*")
                    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
                    and path.is_file()
                )
            return {
                "counts": counts,
                "modules": MODULES,
                "schema": revision(db),
                "history": history,
                "storage": storage.usage(self.directory, history),
                "versions": versions.installed(db),
                "source_versions": versions.local_labels(db),
            }

    def audit(self, progress: Progress = _quiet) -> dict:
        progress(5, "检查数据库和跨模块引用")
        with closing(connect(self.db_path)) as db:
            db.execute("BEGIN")
            check(db)
            data = read_catalog(db)
            check_catalog(db, data)
        pictures = images(self.root, list(MODULES))
        bad = damaged_images(pictures, progress)
        result = report(data, pictures, list(MODULES), bad)
        missing = {MODULES[PARTS[name].module] for name, rows in data.items() if not rows}
        if missing:
            result["issues"]["缺少数据"] = sorted(missing)
        return {**result, "image_count": len(pictures)}

    def export(
        self,
        kind: str = "public",
        modules: list[str] | None = None,
        version: str = "",
        season: str = "",
        progress: Progress = _quiet,
    ) -> dict:
        if kind not in ("public", "personal"):
            raise ValueError("无效导出类型")
        selected = _selection(modules, list(MODULES))
        if kind == "personal" and set(selected) != MODULES.keys():
            raise ValueError("个人备份必须包含所有模块")
        progress(2, "创建 SQLite 一致性快照")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.db"
            snapshot(self.db_path, path)
            with closing(connect(path)) as db:
                data = read_catalog(db)
                rev = revision(db)
                if kind == "public":
                    check_catalog(db, data)
                    for name, part in PARTS.items():
                        if part.module in selected and not data[name]:
                            raise ValueError(f"{MODULES[part.module]} 暂无数据，请先补齐或取消选择")
            progress(10, "收集本地资源")
            pictures = images(self.root, selected)
            for module in FOLDERS:
                if (
                    kind == "public"
                    and module in selected
                    and not any(image_module(n) == module for n in pictures)
                ):
                    raise ValueError(f"未找到{MODULES[module]}，请补齐或取消选择")
            coverage = report(data, pictures, selected)
            if kind == "public":
                require_publishable(coverage)
            manifest = build_archive(
                self.directory,
                kind,
                selected,
                version,
                season,
                data,
                pictures,
                rev,
                progress,
                path.read_bytes() if kind == "personal" else None,
            )
            return {
                "package": manifest,
                **report(data, pictures, selected, list(manifest["quarantine"].values())),
            }

    def process(
        self,
        path: Path,
        modules: list[str] | None = None,
        preview_token: str | None = None,
        progress: Progress = _quiet,
        *,
        season_mode: str = "merge",
        reset: bool = False,
        reset_confirmation: str = "",
        acknowledge_battles: bool = False,
        acknowledge_downgrade: bool = False,
        acknowledge_removal: bool = False,
    ) -> dict:
        """无凭据只试跑。确认时锁住写入，重新验证包、库、图片及模块选择。"""
        manifest, parts, pictures, backup = read_archive(path, progress)
        selected = _selection(modules, manifest["modules"])
        if reset:
            if manifest["kind"] != "public" or set(selected) != MODULES.keys():
                raise ValueError("清空并重新开始必须使用完整公共包并选择全部模块")
            if season_mode != "merge":
                raise ValueError("重置不能与单独替换预设同时使用")
            if preview_token and reset_confirmation != "清空并重新开始":
                raise ValueError("请准确输入「清空并重新开始」后再确认")
        elif reset_confirmation:
            raise ValueError("普通导入不接受重置确认文字，请重新预览")
        if season_mode not in ("merge", "replace") or (
            season_mode == "replace" and (backup is not None or "season" not in selected)
        ):
            raise ValueError("只有公共培养预设模块支持完整替换")
        replace_season = season_mode == "replace"
        if backup is not None and set(selected) != MODULES.keys():
            raise ValueError("个人备份只能整库恢复")
        parts = {k: v for k, v in parts.items() if PARTS[k].module in selected}
        pictures = {n: v for n, v in pictures.items() if image_module(n) in selected}
        if any(not rows for rows in parts.values()):
            raise ValueError("公共包中有空数据表，请重新导出")
        progress(38, "准备隔离数据库")
        with (
            TemporaryDirectory() as tmp,
            closing(connect(self.db_path, "rw" if preview_token else "ro")) as live,
        ):
            if preview_token:
                live.execute("BEGIN IMMEDIATE")
            local = Path(tmp) / "current.db"
            snapshot(self.db_path, local)
            before = local.read_bytes()
            personal = Path(tmp) / "personal.db"
            if backup is not None:
                personal.write_bytes(backup)
            old = images(self.root, list(MODULES))
            token = hmac.digest(
                _PREVIEW_SECRET,
                encode(
                    [
                        digest(path.read_bytes()),
                        selected,
                        season_mode,
                        reset,
                        digest(before),
                        {k: digest(v) for k, v in old.items()},
                    ]
                ),
                "sha256",
            ).hex()
            if preview_token and not hmac.compare_digest(token, preview_token):
                raise ValueError("文件、模块或本地数据已改变，请重新预览")
            progress(48, "在隔离库试导入并检查引用")
            with closing(connect(local, "rw")) as trial:
                rev = revision(trial)
                if not compatible(rev, manifest["schema"]):
                    raise ValueError(f"迁移版本不兼容，本机为 {rev}，请使用相同版本的程序")
                current = read_catalog(trial)
                previous = versions.installed(trial)
                active = versions.active_battles(trial)
                trial.execute("BEGIN")
                if reset:
                    removed_counts = clear_snapshot(trial)
                    apply_catalog(trial, read_catalog(trial), parts)
                    planned = versions.plan_versions({}, manifest, selected, True)
                    versions.record_versions(trial, planned)
                    diff = {
                        table: {
                            "removed": removed_counts[table], "added": count,
                            "updated": 0, "unchanged": 0,
                        }
                        for table, count in reset_counts(trial).items()
                    }
                elif backup is not None:
                    diff = restore(trial, personal)
                else:
                    diff = apply_catalog(trial, current, parts, replace_season=replace_season)
                check(trial)
                trial.commit()
                after = read_catalog(trial)
                if backup is None:
                    validate_catalog(after)
                    if reset:
                        if any(len(after[k]) != len(rows) for k, rows in parts.items()):
                            raise ValueError("重建后的数据条数与公共包不符，已阻止清空")
                    else:
                        planned = versions.plan_versions(
                            previous, manifest, selected, replace_season
                        )
                else:
                    # 全库恢复也保留历史或待修复的旧规则，不能以公共包标准阻止回滚。
                    planned = versions.installed(trial)
                    counts = {k: len(rows) for k, rows in after.items()}
                    for module in FOLDERS:
                        counts[module] = sum(image_module(n) == module for n in pictures)
                        counts[module] += sum(
                            image_module(n) == module
                            for n in manifest.get("quarantine", {}).values()
                        )
                    if manifest.get("counts") != counts:
                        raise ValueError("个人备份条数与清单不符")
            quarantined = list(manifest.get("quarantine", {}).values())
            # 隔离的原件仅留在备份里。恢复不使用坏文件覆盖已经修复的同名资源。
            remove = (
                old.keys() - pictures.keys() - set(quarantined)
                if backup is not None or reset else set()
            )
            for module in FOLDERS:
                if module in selected:
                    orig = {k: v for k, v in old.items() if image_module(k) == module}
                    new = {k: v for k, v in pictures.items() if image_module(k) == module}
                    diff[module] = difference(orig, new, remove & orig.keys())
            details, removed = ([], []) if reset else versions.change_details(current, after, parts)
            transitions = versions.version_changes(previous, planned, selected)
            impact = any(
                d["added"] + d["updated"] + d["removed"]
                for k, d in diff.items()
                if k not in FOLDERS and k != "package_module_version"
            )
            affected = active if impact else []
            retained = {k: v for k, v in old.items() if k not in remove and k not in pictures}
            coverage = report(
                after,
                {**retained, **pictures},
                list(MODULES),
                damaged_images(retained, lambda p, s: progress(48 + p // 10, s)),
            )
            if reset and coverage["issues"]:
                raise ValueError("公共包资源不完整，已阻止清空：" + "、".join(coverage["issues"]))
            if quarantined:
                coverage["warnings"].append(
                    f"备份中有 {len(quarantined)} 张损坏图片已隔离，恢复时保留本地同名文件。"
                )
            result = {
                "reset": reset,
                "season_mode": season_mode,
                "removed_presets": removed,
                "details": details,
                "version_changes": transitions,
                "active_battles": affected,
                **coverage,
                "package": {**manifest, "size": path.stat().st_size},
                "selected": selected,
                "diff": diff,
                "committed": False,
                "changed": any(d["added"] + d["updated"] + d["removed"] for d in diff.values()),
            }
            if not preview_token:
                return {**result, "preview_token": token}
            if affected and not acknowledge_battles:
                raise ValueError("存在准备中或进行中的战斗，必须单独确认对战斗的影响")
            if any(v["older"] for v in transitions) and not acknowledge_downgrade:
                raise ValueError("存在版本回退，请单独确认")
            if removed and not acknowledge_removal:
                raise ValueError("完整替换会清空旧预设，请核对名单并确认")
            if not result["changed"] and not transitions:
                return {**result, "committed": True}
            progress(58, "创建写入前个人备份")
            auto = build_archive(
                self.directory,
                "personal" if reset else "auto",
                list(MODULES),
                datetime.now(UTC).strftime("重置前备份-%Y%m%d.%H%M%S") if reset else "",
                "",
                current,
                old,
                rev,
                lambda p, s: progress(58 + p // 5, "自动备份 · " + s),
                before,
            )
            if reset:
                progress(78, "回读并校验重置前个人备份")
                saved, _, assets, db_bytes = read_archive(
                    self.history_file(auto["package_id"]), _quiet
                )
                if (
                    saved["kind"] != "personal" or db_bytes != before
                    or any(old.get(k) != v for k, v in assets.items())
                    or set(assets) | set(saved["quarantine"].values()) != old.keys()
                ):
                    raise ValueError("重置前备份回读不一致，已阻止清空")
                del assets, db_bytes
            progress(79, "写入数据库")
            if reset:
                # 仅回填隔离库中已验证的记录，旧库与图片仍共用下方的回滚路径。
                restore(live, local)
            elif backup is not None:
                restore(live, personal)
            else:
                apply_catalog(live, current, parts, replace_season=replace_season)
                versions.record_versions(live, planned)
            check(live)
            # 先移除旧路径，避免只变更文件名大小写时在 Windows 上误删新图片。
            changes: dict[str, bytes | None] = dict.fromkeys(remove)
            changes.update({k: v for k, v in pictures.items() if old.get(k) != v})
            written = []
            try:
                for i, (name, raw) in enumerate(changes.items()):
                    if i % 100 == 0:
                        progress(
                            83 + int(16 * i / len(changes)), f"写入图片 {i + 1} / {len(changes)}"
                        )
                    _put(self.root, name, raw)
                    written.append(name)
                live.commit()
            except Exception:
                live.rollback()
                for name in reversed(written):
                    _put(self.root, name, old.get(name))
                raise
            if "recognition" in selected:
                from app.recognition.avatar.full_library import get_avatar_recognizer

                get_avatar_recognizer.cache_clear()
            if auto["quarantine"]:
                result["warnings"].append(
                    f"自动备份已隔离保留 {len(auto['quarantine'])} 张损坏图片原件。"
                )
            try:
                if not reset:
                    result["warnings"].extend(storage.trim(self.directory, auto["package_id"]))
            except OSError:
                result["warnings"].append("写入成功，自动清理未完成，请到历史中检查。")
            return {**result, "committed": True, "backup_id": auto["package_id"]}
