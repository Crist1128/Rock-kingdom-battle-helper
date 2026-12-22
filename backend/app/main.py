"""
FastAPI 应用主入口模块。

本模块负责创建和配置 FastAPI 应用实例，包括：
- 应用元数据配置（标题、版本、描述）
- CORS 跨域中间件配置
- API 路由注册
- 根路由定义
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.db.init_db import ensure_database_schema_current
from app.seed.core_natures import ensure_core_natures_with_session
from app.seed.core_skills import ensure_core_skills_with_session

request_logger = logging.getLogger("uvicorn.error")


def create_app() -> FastAPI:
    """
    创建并配置 FastAPI 应用实例。

    Returns:
        FastAPI: 配置完成的 FastAPI 应用实例
    """
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        """集中管理数据库与核心规则初始化，并按配置启动静态数据更新。"""
        ensure_database_schema_current()
        ensure_core_natures_with_session()
        ensure_core_skills_with_session()
        if settings.rocom_auto_update_on_startup:
            from app.services.rocom_data_update_service import (
                RocomUpdateParams,
                start_rocom_update_thread,
            )

            start_rocom_update_thread(
                RocomUpdateParams(
                    commit=settings.rocom_auto_update_commit,
                    force=settings.rocom_auto_update_force,
                    limit=settings.rocom_auto_update_limit,
                    delay=settings.rocom_update_delay,
                    with_images=settings.rocom_auto_update_with_images,
                    write_artifacts=True,
                )
            )
        yield

    # 创建 FastAPI 应用实例，配置基础元数据
    app = FastAPI(
        title=settings.app_name,  # 应用标题，从配置中读取
        version="0.1.0",  # 应用版本号
        description="洛克王国世界 PVP 战斗信息获取与敌方配置推算系统 API",  # 应用描述
        lifespan=lifespan,
    )

    # 添加 CORS 跨域中间件，允许前端应用访问 API
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,  # 允许的跨域来源列表
        allow_credentials=True,  # 允许携带凭证（如 Cookie）
        allow_methods=["*"],  # 允许所有 HTTP 方法
        allow_headers=["*"],  # 允许所有请求头
    )

    @app.middleware("http")
    async def log_api_request(request: Request, call_next):
        """稳定输出 API 请求路径、响应码和耗时，便于联调时确认前端是否打到后端。"""
        start_time = perf_counter()
        path = request.url.path
        query = request.url.query
        path_with_query = f"{path}?{query}" if query else path
        try:
            response = await call_next(request)
        except Exception:
            elapsed_ms = (perf_counter() - start_time) * 1000
            if path.startswith("/api/"):
                message = f"API {request.method} {path_with_query} -> 500 {elapsed_ms:.1f}ms"
                print(message, flush=True)
                request_logger.exception(message)
            raise
        elapsed_ms = (perf_counter() - start_time) * 1000
        if path.startswith("/api/"):
            message = (
                f"API {request.method} {path_with_query} -> "
                f"{response.status_code} {elapsed_ms:.1f}ms"
            )
            print(message, flush=True)
            request_logger.info(message)
        return response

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
