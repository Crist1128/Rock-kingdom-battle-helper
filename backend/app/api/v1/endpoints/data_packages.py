"""本地 ZIP 数据包管理。复用数据更新队列，禁止并发爬虫更新。"""

from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from zipfile import BadZipFile

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app.api.v1.endpoints.data_updates import is_local_request, verify_admin_token
from app.core.config import settings
from app.schemas.data_package import CleanupRequest, PackageExport, PackageStatus
from app.schemas.data_update import RocomDataUpdateAccepted
from app.services import rocom_data_update_service as jobs
from app.services.data_packages.archive import MAX_BYTES, Progress
from app.services.data_packages.service import PackageService
from app.services.data_packages.storage import cleanup


def _authorize(request: Request, _: None = Depends(verify_admin_token)) -> None:
    if not settings.admin_update_token and not is_local_request(request):
        raise HTTPException(403, "非本机访问请先配置管理令牌")


router = APIRouter(dependencies=[Depends(_authorize)])


def _service() -> PackageService:
    path = settings.sqlite_file_path
    if not path or not path.is_file():
        raise HTTPException(409, "请先初始化 SQLite 数据库")
    return PackageService(path, Path(settings.rocom_data_dir))


def _start(
    tasks: BackgroundTasks,
    action: str,
    work: Callable[[Progress], dict],
    upload: Path | None = None,
) -> RocomDataUpdateAccepted:
    try:
        job_id = jobs._create_job({}, job_type="package_" + action)["job_id"]
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc

    def progress(percent: int, message: str) -> None:
        jobs._update_job_progress(
            job_id,
            {
                "stage": "package_" + action,
                "message": message,
                "percent": percent,
                "current": percent,
                "total": 100,
            },
        )

    def run() -> None:
        jobs._mark_job_running(job_id)
        try:
            result = work(progress)
            jobs._finish_job_success(job_id, result)
        except BadZipFile:
            jobs._finish_job_error(job_id, ValueError("ZIP 损坏，请重新选择数据包"))
        except Exception as exc:
            jobs._finish_job_error(job_id, exc)
        finally:
            if upload:
                upload.unlink(missing_ok=True)

    tasks.add_task(run)
    return RocomDataUpdateAccepted(job_id=job_id, status="queued", message="数据包任务已创建")


@router.get("/status", response_model=PackageStatus)
def status() -> dict:
    return _service().status()


@router.post("/audit", status_code=202)
def audit(tasks: BackgroundTasks) -> RocomDataUpdateAccepted:
    return _start(tasks, "audit", _service().audit)


@router.post("/export", status_code=202)
def export(payload: PackageExport, tasks: BackgroundTasks) -> RocomDataUpdateAccepted:
    service = _service()
    return _start(
        tasks, "export", lambda progress: service.export(**payload.model_dump(), progress=progress)
    )


@router.post("/cleanup", status_code=202)
def clean_archives(payload: CleanupRequest, tasks: BackgroundTasks) -> RocomDataUpdateAccepted:
    """只处理本机归档，预览不会删除文件或更改保留设置。"""
    if payload.confirm != bool(payload.preview_token):
        raise HTTPException(400, "清理前必须预览并确认")
    service = _service()
    return _start(
        tasks,
        "cleanup",
        lambda _: cleanup(service.directory, **payload.model_dump(exclude={"confirm"})),
    )


@router.post("/import", status_code=202)
def load(
    tasks: BackgroundTasks,
    file: UploadFile | None = None,
    history_id: Annotated[str | None, Form()] = None,
    modules: Annotated[list[str] | None, Form()] = None,
    preview_token: Annotated[str | None, Form(pattern="^[a-f0-9]{64}$")] = None,
    confirm: Annotated[bool, Form()] = False,
    season_mode: Annotated[Literal["merge", "replace"], Form()] = "merge",
    reset: Annotated[bool, Form(description="仅完整公共包可清空后重建")] = False,
    reset_confirmation: Annotated[str, Form(max_length=32)] = "",
    acknowledge_battles: Annotated[bool, Form()] = False,
    acknowledge_downgrade: Annotated[bool, Form()] = False,
    acknowledge_removal: Annotated[bool, Form()] = False,
) -> RocomDataUpdateAccepted:
    """仅 confirm 和预览凭据同时提供才允许写入。临时上传文件只存活于本次任务。"""
    service = _service()
    if bool(file) == bool(history_id) or bool(preview_token) != confirm:
        raise HTTPException(400, "请提供单个 ZIP 或历史编号，写入前必须完成预览")
    temp = None
    try:
        if file:
            with NamedTemporaryFile(delete=False, suffix=".zip") as out:
                temp = path = Path(out.name)
                while chunk := file.file.read(1024 * 1024):
                    if out.tell() + len(chunk) > MAX_BYTES:
                        raise HTTPException(413, "文件不能超过 256 MiB")
                    out.write(chunk)
        else:
            path = service.history_file(history_id or "")
        return _start(
            tasks,
            "apply" if confirm else "preview",
            lambda progress: service.process(
                path,
                modules,
                preview_token,
                progress,
                season_mode=season_mode,
                reset=reset,
                reset_confirmation=reset_confirmation,
                acknowledge_battles=acknowledge_battles,
                acknowledge_downgrade=acknowledge_downgrade,
                acknowledge_removal=acknowledge_removal,
            ),
            temp,
        )
    except Exception as exc:
        if temp:
            temp.unlink(missing_ok=True)
        if isinstance(exc, ValueError):
            raise HTTPException(400, str(exc)) from exc
        raise


@router.get("/{package_id}/download")
def download(package_id: str) -> FileResponse:
    try:
        path = _service().history_file(package_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(
        path,
        media_type="application/zip",
        filename=path.name,
        headers={"Cache-Control": "no-store"},
    )
