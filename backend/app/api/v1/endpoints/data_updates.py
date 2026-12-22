"""数据更新管理接口。

这些接口属于管理动作，默认需要由用户主动触发。后端普通启动不应依赖远程
爬虫或自动写库，避免 BWIKI 网络波动影响本地战斗记录功能。
"""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.data_pipeline.evolution_chains.importer import import_evolution_chain_seed
from app.data_pipeline.static_rule_sync import (
    check_structured_skill_rule_sync,
    sync_structured_skill_rules,
)
from app.db.session import get_db
from app.schemas.data_update import (
    EvolutionChainSyncRequest,
    EvolutionChainSyncResponse,
    ProjectBootstrapLocalRequest,
    ProjectDataBootstrapStatus,
    RocomCheckRequest,
    RocomCheckResponse,
    RocomDataUpdateAccepted,
    RocomDataUpdateJobStatus,
    RocomDataUpdateRequest,
    RocomLocalImportRequest,
    StaticSkillRuleSyncRequest,
    StaticSkillRuleSyncResponse,
)
from app.services.rocom_data_update_service import (
    ProjectBootstrapLocalParams,
    RocomCheckParams,
    RocomImportLocalParams,
    RocomUpdateParams,
    check_rocom_remote_updates,
    create_project_bootstrap_local_job,
    create_rocom_import_local_job,
    create_rocom_update_job,
    get_project_bootstrap_status,
    get_rocom_update_job,
    list_rocom_update_jobs,
    run_project_bootstrap_local_job,
    run_rocom_import_local_job,
    run_rocom_update_job,
)

router = APIRouter()


def is_local_request(request: Request) -> bool:
    """同时核对直连与开发服务器代理转发的客户端地址。"""
    local = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "testclient"}
    forwarded = request.headers.get("x-forwarded-for", "")
    return bool(
        request.client
        and request.client.host in local
        and all(ip.strip() in local for ip in forwarded.split(",") if ip.strip())
    )


def require_local_maintenance(request: Request) -> None:
    if not is_local_request(request):
        raise HTTPException(403, "维护工具仅限本机，请使用离线数据包")


maintenance = APIRouter(
    dependencies=[Depends(require_local_maintenance)],
    include_in_schema=False,
)


def verify_admin_token(x_admin_token: str | None = Header(default=None)) -> None:
    """如果配置了 ADMIN_UPDATE_TOKEN，则要求请求头 X-Admin-Token 匹配。"""
    if settings.admin_update_token and x_admin_token != settings.admin_update_token:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid admin token")


@maintenance.post(
    "/rocom/check",
    response_model=RocomCheckResponse,
    summary="检查洛克王国 BWIKI 图鉴列表是否可能有新增精灵",
)
def check_rocom_updates(
    request: RocomCheckRequest,
    _: None = Depends(verify_admin_token),
) -> RocomCheckResponse:
    """只检查远程列表与本地 rocom 精灵 ID 差异，不爬详情、不写库。"""
    try:
        result = check_rocom_remote_updates(RocomCheckParams(**request.model_dump()))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"remote check failed: {exc}") from exc
    return RocomCheckResponse(**result)


@maintenance.post(
    "/rocom/sync",
    response_model=RocomDataUpdateAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="触发洛克王国 BWIKI 数据同步",
)
def start_rocom_sync(
    request: RocomDataUpdateRequest,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_admin_token),
) -> RocomDataUpdateAccepted:
    """主动触发爬取、清洗和导入；默认 dry-run，不提交数据库。"""
    params = RocomUpdateParams(**request.model_dump())
    try:
        job = create_rocom_update_job(params)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    background_tasks.add_task(run_rocom_update_job, job["job_id"])
    return RocomDataUpdateAccepted(
        job_id=job["job_id"],
        status=job["status"],
        message="数据同步任务已创建；GET /api/v1/admin/data-updates/rocom/jobs/{job_id} 查询状态。",
    )


@maintenance.post(
    "/rocom/import-local",
    response_model=RocomDataUpdateAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="从本地 cleaned JSON 导入洛克王国数据",
)
def start_rocom_import_local(
    request: RocomLocalImportRequest,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_admin_token),
) -> RocomDataUpdateAccepted:
    """不访问远程，只把已经存在的 cleaned JSON dry-run 或写入数据库。"""
    params = RocomImportLocalParams(**request.model_dump())
    try:
        job = create_rocom_import_local_job(params)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    background_tasks.add_task(run_rocom_import_local_job, job["job_id"])
    return RocomDataUpdateAccepted(
        job_id=job["job_id"],
        status=job["status"],
        message="本地导入任务已创建；GET /api/v1/admin/data-updates/rocom/jobs/{job_id} 查询状态。",
    )


@maintenance.get(
    "/bootstrap/status",
    response_model=ProjectDataBootstrapStatus,
    summary="检查空库初始化所需数据是否齐备",
)
def get_bootstrap_status(
    cleaned_dir: str | None = None,
    _: None = Depends(verify_admin_token),
) -> ProjectDataBootstrapStatus:
    """汇总 schema/core rules/rocom cleaned/项目 seed 的状态，供设置页展示。"""
    return ProjectDataBootstrapStatus(**get_project_bootstrap_status(cleaned_dir))


@maintenance.post(
    "/bootstrap/import-local",
    response_model=RocomDataUpdateAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="一键从本地 cleaned 数据初始化空库",
)
def start_bootstrap_import_local(
    request: ProjectBootstrapLocalRequest,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_admin_token),
) -> RocomDataUpdateAccepted:
    """一键补齐核心规则、BWIKI 静态数据和项目 seed；默认仍支持 dry-run。"""
    params = ProjectBootstrapLocalParams(**request.model_dump())
    try:
        job = create_project_bootstrap_local_job(params)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    background_tasks.add_task(run_project_bootstrap_local_job, job["job_id"])
    return RocomDataUpdateAccepted(
        job_id=job["job_id"],
        status=job["status"],
        message=(
            "空库初始化任务已创建；GET /api/v1/admin/data-updates/rocom/jobs/{job_id} 查询状态。"
        ),
    )


@router.get(
    "/rocom/jobs/{job_id}",
    response_model=RocomDataUpdateJobStatus,
    summary="查询数据包任务进度",
)
def get_rocom_sync_job(
    job_id: str,
    request: Request,
    _: None = Depends(verify_admin_token),
) -> RocomDataUpdateJobStatus:
    """查询单个更新任务状态。"""
    job = get_rocom_update_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="job not found")
    if not job["job_type"].startswith("package_"):
        require_local_maintenance(request)
    elif not settings.admin_update_token and not is_local_request(request):
        raise HTTPException(403, "非本机访问请先配置管理令牌")
    job.pop("traceback", None)
    return RocomDataUpdateJobStatus(**job)


@maintenance.get(
    "/rocom/jobs",
    response_model=list[RocomDataUpdateJobStatus],
    summary="列出最近的洛克王国数据更新任务",
)
def list_rocom_sync_jobs(_: None = Depends(verify_admin_token)) -> list[RocomDataUpdateJobStatus]:
    """列出最近任务。"""
    jobs = list_rocom_update_jobs()
    for job in jobs:
        job.pop("traceback", None)
    return [RocomDataUpdateJobStatus(**job) for job in jobs]


@maintenance.get(
    "/static-rules/skill-reviews/check",
    response_model=StaticSkillRuleSyncResponse,
    summary="检查 structured 技能规则是否需要同步到数据库",
)
def check_static_skill_rule_sync(
    limit: int = 100,
    q: str | None = None,
    _: None = Depends(verify_admin_token),
    db: Session = Depends(get_db),
) -> StaticSkillRuleSyncResponse:
    """只检查本地 seed 与数据库差异，不写库。"""
    result = check_structured_skill_rule_sync(db, limit=limit, q=q)
    return StaticSkillRuleSyncResponse(**result)


@maintenance.post(
    "/static-rules/skill-reviews/sync",
    response_model=StaticSkillRuleSyncResponse,
    summary="同步 structured 技能规则到数据库",
)
def sync_static_skill_rules(
    request: StaticSkillRuleSyncRequest,
    _: None = Depends(verify_admin_token),
    db: Session = Depends(get_db),
) -> StaticSkillRuleSyncResponse:
    """按用户确认同步 structured 技能规则；commit=false 时仍为 dry-run。"""
    result = sync_structured_skill_rules(
        db,
        skill_ids=request.skill_ids,
        commit=request.commit,
        q=request.q,
    )
    return StaticSkillRuleSyncResponse(**result)


@maintenance.post(
    "/static-rules/evolution-chains/sync",
    response_model=EvolutionChainSyncResponse,
    summary="旧进化链仅供试读，正式更新请用新版数据包",
)
def sync_evolution_chains(
    request: EvolutionChainSyncRequest,
    _: None = Depends(verify_admin_token),
    db: Session = Depends(get_db),
) -> EvolutionChainSyncResponse:
    """兼容旧版客户端预览。新链由 Candymo 管线或数据包维护。"""
    if request.commit:
        raise HTTPException(410, "旧来源已停用，请从数据包导入新版进化链")
    try:
        result = import_evolution_chain_seed(db)
        db.rollback()
        result["transaction"] = "rolled_back_dry_run"
    except Exception:
        db.rollback()
        raise
    return EvolutionChainSyncResponse(**result)


router.include_router(maintenance)
