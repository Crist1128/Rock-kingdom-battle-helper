"""按实际前端资源路径核对覆盖率，区分缺图、无来源与损坏文件。"""

import hashlib
from pathlib import Path

from app.services.data_packages.archive import FOLDERS, Progress, verify_image
from app.services.data_packages.catalog import Dataset

# 与前端 ElementTypeChip 的静态路径保持一致，不能只按文件数量判断。
ATTRIBUTES = """普通_9b9f1a0553 火_6764bb886d 水_512050df7b 草_ead085c78b 电_ca4288eff6
冰_23aa13b9e2 翼_f1ab26c221 机械_eb76cf0110 地_3e446df449 幽_ef7f2d81ac 龙_03a392b091
恶_81d9a166d2 武_3c9cb73ec2 毒_4c56bd5ccb 光_80714f147d 萌_c2204182cd 幻_9f34d1fd9a
虫_53694b0a22""".split()


def damaged_images(pictures: dict[str, bytes], progress: Progress) -> list[str]:
    bad = []
    for i, (name, raw) in enumerate(pictures.items()):
        try:
            verify_image(name, raw)
        except ValueError:
            bad.append(name)
        if i % 100 == 0:
            progress(30 + int(65 * i / len(pictures)), f"检查图片 {i + 1} / {len(pictures)}")
    return bad


def report(
    data: Dataset, pictures: dict[str, bytes], modules: list[str], damaged: list[str] | None = None
) -> dict:
    """孤立的无榜单、无来源技能等是资料提示，不阻止完整包发布。"""
    errors = {}
    warnings = []
    if damaged:
        errors["损坏图片"] = damaged
    if "assets" in modules:
        errors["缺少精灵头像"] = [
            r["elf_name"]
            for r in data["elves"]
            if (r["avatar"] or "").removeprefix("/api/v1/assets/rocom/") not in pictures
        ]
        stems = {Path(n).stem for n in pictures if n.startswith("raw/images/skills/")}
        missing = []
        no_source = []
        for row in data["skills"]:
            name = row["skill_name"]
            url = row["skill_icon"] or ""
            key = hashlib.sha1(url.encode()).hexdigest()[:10]
            if f"{name}_{key}" not in stems and sum(n.startswith(name + "_") for n in stems) != 1:
                if row["skill_id"] == "core_skill_focus_energy" and not url:
                    no_source.append(name)
                else:
                    missing.append(name)
        errors["缺少技能图标"] = missing
        if no_source:
            warnings.append(
                f"{len(no_source)} 个技能没有图标来源，使用占位图：" + "、".join(no_source[:8])
            )
        if data["types"]:
            errors["缺少系别图标"] = [
                k.split("_")[0]
                for k in ATTRIBUTES
                if f"raw/images/attributes/{k}.png" not in pictures
            ]
    if "recognition" in modules:
        folders = FOLDERS["recognition"]
        normal, mirrored = [
            {Path(n).stem for n in pictures if n.startswith(f + "/")} for f in folders
        ]
        errors["识屏模板目录为空"] = [
            f for f, names in zip(folders, (normal, mirrored), strict=True) if not names
        ]
        # 两侧素材并非一定成对发布，差异只提示，允许保留单侧模板。
        for side, extra in (("普通", normal - mirrored), ("敌方镜像", mirrored - normal)):
            if extra:
                warnings.append(
                    f"仅{side}目录有 {len(extra)} 个识屏模板：" + "、".join(sorted(extra)[:8])
                )
    for label, count in [
        ("新版进化链", len({r["elf_id"] for r in data["stages"]})),
        ("培养预设", len(data["season"])),
    ]:
        if count < len(data["elves"]):
            warnings.append(f"{label}覆盖 {count} / {len(data['elves'])}，未覆盖的精灵保留空白")
    return {"issues": {k: v for k, v in errors.items() if v}, "warnings": warnings}


def require_publishable(result: dict) -> None:
    if result["issues"]:
        details = "；".join(
            f"{k} {len(v)} 项（{'、'.join(v[:4])}）" for k, v in result["issues"].items()
        )
        raise ValueError("公共包未生成，请先修复资源或取消该模块：" + details)
