"""仅本机可用的赛季规则候选维护入口。"""

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.v1.endpoints.data_updates import require_local_maintenance, verify_admin_token
from app.battle_engine.schema import Key
from app.core.config import settings
from app.schemas.rule_tuning import (
    Draft,
    Fingerprint,
    SaveDraft,
    SkillCatalog,
    TuningResult,
    Version,
)
from app.services.rule_tuning_service import RuleTuningService

router = APIRouter(dependencies=[Depends(require_local_maintenance), Depends(verify_admin_token)])


def _service() -> Iterator[RuleTuningService]:
    db = settings.sqlite_file_path
    if db is None or not db.is_file():
        raise HTTPException(409, "请先导入本地数据包")
    try:
        yield RuleTuningService(db)
    except FileNotFoundError as exc:
        raise HTTPException(404, "未找到该候选，请刷新版本列表") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(409, "无法读写候选或读取数据包，请检查本地文件") from exc


Service = Annotated[RuleTuningService, Depends(_service)]


@router.get("/versions")
def versions(service: Service) -> list[Version]:
    return service.versions()


@router.get("/skills")
def skills(season: Key, version: Key, fingerprint: Fingerprint, service: Service) -> SkillCatalog:
    return service.skills(season, version, fingerprint)


@router.post("/preview")
def preview(request: Draft, service: Service) -> TuningResult:
    return service.apply(request)


@router.post("/save")
def save(request: SaveDraft, service: Service) -> TuningResult:
    return service.apply(request)
