"""
FastAPI 应用主入口模块。

本模块负责创建和配置 FastAPI 应用实例，包括：
- 应用元数据配置（标题、版本、描述）
- CORS 跨域中间件配置
- API 路由注册
- 根路由定义
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.api.v1.endpoints.data_updates import require_local_maintenance, verify_admin_token
from app.core.config import settings
from app.core.startup import StartupStatus, failure_hint, report, reporter
from app.db.init_db import ensure_database_schema_current
from app.db.user_storage import has_legacy_source
from app.seed.core_natures import ensure_core_natures_with_session
from app.seed.core_skills import ensure_core_skills_with_session

request_logger = logging.getLogger("uvicorn.error")


def create_app() -> FastAPI:
    """
    创建并配置 FastAPI 应用实例。

    Returns:
        FastAPI: 配置完成的 FastAPI 应用实例
    """
    progress = StartupStatus(status="ready", stage="启动完成", percent=100)
    task: asyncio.Task[None] | None = None

    def publish(value: StartupStatus) -> None:
        nonlocal progress
        progress = value

    def initialize() -> None:
        token = reporter.set(publish)
        try:
            ensure_database_schema_current()
            report(92, "正在加载性格资料")
            ensure_core_natures_with_session()
            report(96, "正在加载基础技能")
            ensure_core_skills_with_session()
            publish(StartupStatus(
                status="ready", stage="启动完成", percent=100,
                legacy_available=has_legacy_source(settings.managed_root),
            ))
            request_logger.info("对战助手已就绪")
        except Exception as exc:
            hint = failure_hint(exc)
            publish(progress.model_copy(update={"status": "failed", "error": hint}))
            request_logger.error("启动失败（%s）：%s %s", progress.stage, hint, exc)
            request_logger.debug("启动错误详情", exc_info=True)
        finally:
            reporter.reset(token)

    def begin() -> asyncio.Task[None]:
        nonlocal task
        publish(StartupStatus(status="starting", stage="正在检查数据目录", percent=3))
        task = asyncio.create_task(asyncio.to_thread(initialize))
        return task

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        """耗时迁移期间仍允许查询进度，退出前等待正在执行的迁移结束。"""
        await asyncio.wait([begin()], timeout=0.15)
        try:
            yield
        finally:
            if task:
                await task

    # 创建 FastAPI 应用实例，配置基础元数据
    app = FastAPI(
        title=settings.app_name,  # 应用标题，从配置中读取
        version="0.1.0",  # 应用版本号
        description="洛克王国世界 PVP 战斗信息获取与敌方配置推算系统 API",  # 应用描述
        lifespan=lifespan,
    )

    @app.get("/api/v1/startup")
    async def startup_status(response: Response) -> StartupStatus:
        response.headers["Cache-Control"] = "no-store"
        return progress

    @app.post("/api/v1/startup/retry")
    async def retry_startup(request: Request) -> StartupStatus:
        require_local_maintenance(request)
        verify_admin_token(request.headers.get("X-Admin-Token"))
        if request.headers.get("X-Startup-Retry") != "1":
            raise HTTPException(400, "请从启动页重试")
        if progress.status != "failed" or (task and not task.done()):
            raise HTTPException(409, "初始化仍在执行或已经完成")
        begin()
        return progress

    @app.middleware("http")
    async def log_api_request(request: Request, call_next):
        """稳定输出 API 请求路径、响应码和耗时，便于联调时确认前端是否打到后端。"""
        start_time = perf_counter()
        path = request.url.path
        if path in ("/api/v1/startup", "/api/v1/startup/retry"):
            return await call_next(request)
        if progress.status != "ready":
            return JSONResponse(
                {"detail": progress.error or progress.stage, "startup": progress.status},
                status_code=503, headers={"Cache-Control": "no-store", "Retry-After": "1"},
            )
        query = request.url.query
        path_with_query = f"{path}?{query}" if query else path
        try:
            response = await call_next(request)
        except Exception:
            elapsed_ms = (perf_counter() - start_time) * 1000
            if path.startswith("/api/"):
                request_logger.exception(
                    "API %s %s -> 500 %.1fms", request.method, path, elapsed_ms,
                )
            raise
        elapsed_ms = (perf_counter() - start_time) * 1000
        if path.startswith("/api/"):
            message = (
                f"API {request.method} {path_with_query} -> "
                f"{response.status_code} {elapsed_ms:.1f}ms"
            )
            request_logger.info(message)
        return response

    # 跨域预检与启动阶段的 503 响应也要经过 CORS。
    app.add_middleware(
        CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"],
    )

    # 注册 API 路由，所有路由以 /api 为前缀
    app.include_router(api_router, prefix="/api")


    # 定义根路由，返回应用基本信息
    @app.get("/")
    def root() -> dict[str, str]:
        """
        根路由处理函数。

        Returns:
            dict[str, str]: 包含应用名称和 API 文档链接的字典
        """
        return {"message": settings.app_name, "docs": "/docs"}

    return app


# 创建应用实例，供 Uvicorn 等服务器启动时使用
app = create_app()
