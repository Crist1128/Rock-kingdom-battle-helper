"""仅允许显式列出的数据文件和图片。导入不解压用户路径，也不执行包内代码。"""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image

from app.services.data_packages.catalog import DEPENDENCIES, MODULES, PARTS, Dataset

MAX_BYTES = 256 * 1024**2
MAX_FILES = 12000
FOLDERS = {
    "assets": [
        "raw/images/" + name
        for name in ("nrc_avatars", "skills", "attributes", "abilities", "matchup")
    ],
    "recognition": ["recognition/elf_icons_128", "recognition/elf_icons_128_enemy_mirrored"],
}
SOURCES = {
    "图鉴与头像": "https://wiki.biligame.com/nrc/精灵列表",
    "技能与系别": "https://wiki.biligame.com/rocom/",
    "PVP 与进化链": "https://app.candymo.com/pets/3004",
    "战斗规则": "Rock PVP Helper 项目规则，非官方结论",
}
Progress = Callable[[int, str], None]


def encode(obj: object) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def image_module(name: str) -> str:
    path = PurePosixPath(name)
    folder = str(path.parent)
    if (
        path.as_posix() != name
        or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
        or not path.stem.strip()
        or len(path.name) > 190
        or re.search(r'[\\:*?"<>|\x00-\x1f]', name)
        or re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", path.name.split(".")[0])
    ):
        raise ValueError(f"不支持的图片路径：{name[:100]}")
    for module, folders in FOLDERS.items():
        if folder in folders:
            return module
    raise ValueError(f"未知资源目录：{folder}")


def safe_image_path(root: Path, name: str) -> Path:
    image_module(name)
    path = root / name
    if path.resolve() != path or path.is_symlink():
        raise ValueError("资源目录不能包含符号链接")
    return path


def images(root: Path, modules: list[str]) -> dict[str, bytes]:
    result = {}
    total = 0
    for module, folders in FOLDERS.items():
        if module not in modules:
            continue
        for folder in folders:
            base = root / folder
            if not base.is_dir():
                continue
            for file in sorted(base.iterdir()):
                if (
                    file.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
                    or not file.is_file()
                ):
                    continue
                name = file.relative_to(root).as_posix()
                total += file.stat().st_size
                if total > MAX_BYTES:
                    raise ValueError("图片总大小超过 256 MiB")
                result[name] = safe_image_path(root, name).read_bytes()
    return result


def verify_image(name: str, raw: bytes) -> None:
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if (
                image.format not in {"PNG", "JPEG", "WEBP", "GIF"}
                or image.width * image.height > 16000000
            ):
                raise ValueError("超出图片尺寸或类型限制")
            image.verify()
        # JPEG 等格式只读文件头不能发现截断，额外确认像素可解码。
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except Exception as exc:
        raise ValueError(f"图片损坏或类型不匹配：{name}") from exc


def part_name(name: str) -> str:
    return f"modules/{PARTS[name].module}/{name}.json"


def build_archive(
    directory: Path,
    kind: str,
    modules: list[str],
    version: str,
    season: str,
    data: Dataset,
    assets: dict[str, bytes],
    revision: str,
    progress: Progress,
    backup: bytes | None = None,
) -> dict:
    now = datetime.now(UTC)
    package_id = uuid4().hex
    files = {"sources.json": encode(SOURCES)}
    if backup is not None:
        files["personal/database.sqlite3"] = backup
    else:
        for name, part in PARTS.items():
            if part.module in modules:
                files[part_name(name)] = encode(data[name])
    # 私密备份把受损原始字节隔离保存，恢复时绝不将其当作图片写回。
    quarantine = {}
    for i, (name, raw) in enumerate(assets.items()):
        if i % 100 == 0:
            progress(15 + int(25 * i / len(assets)), f"核验资源 {i + 1} / {len(assets)}")
        try:
            verify_image(name, raw)
        except ValueError:
            if backup is None:
                raise
            key = f"personal/quarantine/{i}.bin"
            quarantine[key] = name
            files[key] = raw
        else:
            files[name] = raw
    if sum(map(len, files.values())) > MAX_BYTES - 2**21 or len(files) > MAX_FILES - 2:
        raise ValueError("超过单包大小或数量限制，请分模块导出")
    manifest = {
        "format": 1,
        "quarantine": quarantine,
        "package_id": package_id,
        "kind": kind,
        "created_at": now.isoformat(),
        "package_version": version.strip() or now.strftime("%Y%m%d.%H%M%S"),
        "season_id": season.strip(),
        "schema": revision,
        "modules": modules,
        "dependencies": {k: v for k, v in DEPENDENCIES.items() if k in modules},
        "counts": {
            name: len(rows)
            for name, rows in data.items()
            if backup is not None or PARTS[name].module in modules
        },
    }
    for module in FOLDERS:
        if module in modules:
            manifest["counts"][module] = sum(image_module(n) == module for n in assets)
    files["manifest.json"] = encode(manifest)
    files["checksums.json"] = encode({k: digest(v) for k, v in files.items()})
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{package_id}.zip"
    tmp = target.with_suffix(".tmp")
    try:
        with ZipFile(tmp, "x") as archive:
            for i, (name, raw) in enumerate(files.items()):
                archive.writestr(
                    name, raw, compress_type=ZIP_STORED if name in assets else ZIP_DEFLATED
                )
                if i % 100 == 0:
                    progress(40 + int(55 * i / len(files)), f"打包 {i + 1} / {len(files)}")
        if tmp.stat().st_size > MAX_BYTES:
            raise ValueError("数据包超过 256 MiB")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return {**manifest, "size": target.stat().st_size}


def read_archive(
    path: Path, progress: Progress
) -> tuple[dict, Dataset, dict[str, bytes], bytes | None]:
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("单个数据包限制为 256 MiB")
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES or sum(i.file_size for i in entries) > MAX_BYTES:
            raise ValueError("包内文件过多或解压后超过 256 MiB")
        names = set(archive.namelist())
        if len({x.casefold() for x in names}) != len(entries):
            raise ValueError("数据包内存在重复路径")
        if not {"manifest.json", "checksums.json", "sources.json"} <= names:
            raise ValueError("缺少版本清单。旧版 cleaned 包请使用高级维护入口")
        for entry in entries:
            if (
                entry.is_dir()
                or stat.S_ISLNK(entry.external_attr >> 16)
                or entry.flag_bits & 1
                or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            ):
                raise ValueError("不支持的压缩条目")
        manifest = json.loads(archive.read("manifest.json"))
        checksums = json.loads(archive.read("checksums.json"))
        if not isinstance(checksums, dict) or set(checksums) != names - {"checksums.json"}:
            raise ValueError("文件清单与校验表不一致")
        if not isinstance(manifest, dict) or manifest.get("format") != 1:
            raise ValueError("不支持的数据包格式")
        modules = manifest.get("modules")
        if (
            not isinstance(modules, list)
            or not modules
            or not all(isinstance(item, str) for item in modules)
            or not set(modules) <= MODULES.keys()
            or len(modules) != len(set(modules))
        ):
            raise ValueError("模块清单无效")
        if not all(
            isinstance(manifest.get(k), str) and len(manifest[k]) <= 100
            for k in ("package_id", "package_version", "season_id", "created_at", "schema")
        ):
            raise ValueError("缺少版本信息")
        created_at = datetime.fromisoformat(manifest["created_at"])
        if not created_at.tzinfo or not manifest["package_version"].strip():
            raise ValueError("缺少制包时区或有效版本")
        if not re.fullmatch("[0-9a-f]{32}", manifest["package_id"]):
            raise ValueError("无效归档标识")
        if not isinstance(json.loads(archive.read("sources.json")), dict):
            raise ValueError("来源清单格式错误")
        kind = manifest.get("kind")
        if kind not in ("public", "personal", "auto"):
            raise ValueError("未知包类型")
        personal = kind != "public"
        expected = (
            {} if personal else {part_name(k): k for k, p in PARTS.items() if p.module in modules}
        )
        required = {"personal/database.sqlite3"} if personal else set(expected)
        if not required <= names or (personal and set(modules) != MODULES.keys()):
            raise ValueError("缺少必需模块")
        quarantine = manifest.get("quarantine", {})
        if not isinstance(quarantine, dict) or (quarantine and not personal):
            raise ValueError("非法的隔离文件清单")
        occupied = {k.casefold() for k in names}
        for key, target in quarantine.items():
            if (
                not re.fullmatch(r"personal/quarantine/[0-9]+[.]bin", key)
                or key not in names
                or not isinstance(target, str)
                or target.casefold() in occupied
            ):
                raise ValueError("隔离资源与包内容冲突")
            image_module(target)
            occupied.add(target.casefold())
        parts = {}
        pictures = {}
        backup = None
        for i, name in enumerate(sorted(checksums)):
            raw = archive.read(name)
            if checksums[name] != digest(raw):
                raise ValueError(f"文件校验失败：{name[:100]}")
            if name in ("manifest.json", "sources.json") or name in quarantine:
                continue
            if name in expected:
                rows = json.loads(raw)
                if not isinstance(rows, list):
                    raise ValueError(f"数据表格式错误：{name}")
                parts[expected[name]] = rows
            elif personal and name == "personal/database.sqlite3":
                backup = raw
            else:
                if image_module(name) not in modules:
                    raise ValueError("图片不属于所选模块")
                verify_image(name, raw)
                pictures[name] = raw
            if i % 100 == 0:
                progress(5 + int(30 * i / len(entries)), f"校验文件 {i + 1} / {len(entries)}")
        if not personal:
            counts = {k: len(rows) for k, rows in parts.items()}
            for module in FOLDERS:
                if module in modules:
                    counts[module] = sum(image_module(n) == module for n in pictures)
            if not all(counts.values()):
                raise ValueError("公共包不允许包含空模块")
            if counts != manifest.get("counts"):
                raise ValueError("模块条数与清单不符")
        return manifest, parts, pictures, backup
