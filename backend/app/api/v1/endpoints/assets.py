"""本地静态规则图片访问接口。

该接口只暴露 `data/rocom` 下的图片文件，用于把 rocom 爬虫下载到本地的精灵头像、
技能图标等资源转换成前端可直接访问的 URL。
同时暴露 `data/capture_agent` 下的只读调试截图，供桌面捕获 Agent 读取测试使用。
"""

import hashlib
from glob import escape
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.static import SkillDefinition

router = APIRouter()

ALLOWED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}


def _resolve_rocom_asset(relative_path: str) -> Path:
    """校验并解析 rocom 本地图片路径，避免目录穿越和非图片文件访问。"""
    if not relative_path or "\\" in relative_path:
        raise HTTPException(status_code=400, detail="Invalid asset path")

    requested = Path(relative_path)
    if requested.is_absolute() or any(part in {"", ".", ".."} for part in requested.parts):
        raise HTTPException(status_code=400, detail="Invalid asset path")

    suffix = requested.suffix.lower()
    is_skill_name_lookup = (
        requested.parts
        and requested.parts[0] == "raw"
        and len(requested.parts) == 4
        and requested.parts[1] == "images"
        and requested.parts[2] == "skills"
        and not suffix
    )
    if suffix not in ALLOWED_IMAGE_SUFFIXES and not is_skill_name_lookup:
        raise HTTPException(status_code=400, detail="Unsupported asset type")

    root = Path(settings.rocom_data_dir).resolve()
    candidate = (root / requested).resolve()

    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Asset path escapes rocom data dir") from exc

    if not candidate.is_file():
        # 技能图标文件名包含爬取 URL 的哈希，前端只知道技能名称时允许按名称
        # 解析本地缓存。限定在 skills 目录且只取唯一前缀，避免扩大静态资源暴露面。
        if is_skill_name_lookup:
            skill_stem = requested.stem
            matches = [
                p
                for p in candidate.parent.glob(f"{escape(skill_stem)}_*.*")
                if p.suffix.lower() in ALLOWED_IMAGE_SUFFIXES and p.is_file() and p.resolve() == p
            ]
            if len(matches) > 1:
                with SessionLocal() as db:
                    url = db.scalar(
                        select(SkillDefinition.skill_icon).where(
                            SkillDefinition.skill_name == skill_stem,
                            SkillDefinition.deleted_at.is_(None),
                        )
                    )
                key = hashlib.sha1((url or "").encode()).hexdigest()[:10]
                matches = [p for p in matches if p.stem == f"{skill_stem}_{key}"]
            if len(matches) == 1:
                candidate = matches[0]
            else:
                raise HTTPException(status_code=404, detail="Asset not found")
        else:
            raise HTTPException(status_code=404, detail="Asset not found")
    return candidate


def _resolve_capture_agent_asset(relative_path: str) -> Path:
    """校验并解析 capture-agent 调试图片路径，避免目录穿越和非图片文件访问。"""
    if not relative_path or "\\" in relative_path:
        raise HTTPException(status_code=400, detail="Invalid asset path")

    requested = Path(relative_path)
    if requested.is_absolute() or any(part in {"", ".", ".."} for part in requested.parts):
        raise HTTPException(status_code=400, detail="Invalid asset path")

    suffix = requested.suffix.lower()
    if suffix not in ALLOWED_IMAGE_SUFFIXES:
        raise HTTPException(status_code=400, detail="Unsupported asset type")

    root = (Path(settings.rocom_data_dir).parent / "capture_agent").resolve()
    candidate = (root / requested).resolve()

    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail="Asset path escapes capture-agent data dir",
        ) from exc

    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return candidate


@router.get("/rocom/{relative_path:path}", response_class=FileResponse)
def get_rocom_asset(relative_path: str) -> FileResponse:
    """读取 `data/rocom` 下的本地 rocom 图片资源。"""
    return FileResponse(_resolve_rocom_asset(relative_path))


@router.get("/capture-agent/{relative_path:path}", response_class=FileResponse)
def get_capture_agent_asset(relative_path: str) -> FileResponse:
    """读取 `data/capture_agent` 下的本地调试截图。"""
    return FileResponse(_resolve_capture_agent_asset(relative_path))
