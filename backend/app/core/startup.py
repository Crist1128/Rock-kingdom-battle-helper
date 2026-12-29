"""启动任务的状态快照。只报告阶段和计数，不向页面暴露路径或 SQL。"""

import sqlite3
from collections.abc import Callable
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel, Field


class StartupStatus(BaseModel):
    status: Literal["starting", "ready", "failed"] = Field(description="初始化状态")
    stage: str = Field(description="当前步骤")
    percent: int = Field(ge=0, le=100, description="启动阶段加权进度")
    copied_bytes: int = Field(default=0, description="本轮已复制的资料字节数")
    total_bytes: int = Field(default=0, description="待复制的资料字节数")
    error: str | None = Field(default=None, description="失败原因与操作建议")
    legacy_available: bool = Field(False, description="本项目存在迁移来源，可前往设置预览")


reporter: ContextVar[Callable[[StartupStatus], None] | None] = ContextVar(
    "startup_reporter", default=None,
)


def report(percent: int, stage: str, copied: int = 0, total: int = 0) -> None:
    """只在启动线程发布进度，独立 CLI 及之后的后台任务不更改启动状态。"""
    publish = reporter.get()
    if publish is not None:
        publish(StartupStatus(
            status="starting", stage=stage, percent=percent, copied_bytes=copied, total_bytes=total,
        ))


def failure_hint(exc: Exception) -> str:
    """根据已知错误给出处理方法，未识别的错误只返回异常类型。"""
    message = str(exc)
    cause = exc.__cause__ or exc
    code = getattr(cause, "sqlite_errorcode", 0) & 255
    if "两份数据" in message:
        return "发现两份数据库。请核对启动窗口中的路径，在 backend/.env 选择用户库或项目库后重启。"
    if "空间不足" in message or getattr(cause, "errno", None) == 28 or code == sqlite3.SQLITE_FULL:
        return "磁盘空间不足。请释放用户目录所在磁盘的空间后重试。"
    if "SQLITE_READONLY" in message or isinstance(cause, PermissionError):
        return "数据库或目录无法写入。请关闭占用文件的程序，检查当前账户的修改权限后重试。"
    if "迁移期间" in message or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "数据库正被使用或旧库发生了变化。请关闭其他后端和数据库工具后重试。"
    if "链接" in message or "目录联接" in message:
        return "数据目录中存在链接，已停止迁移。请核对启动窗口中的目录位置。"
    if (
        "alembic_version" in message or "数据库" in message
        or isinstance(exc, sqlite3.DatabaseError)
    ):
        return "数据库检查未通过。请保留原库和备份，查看启动窗口中的具体原因。"
    return f"初始化遇到 {type(exc).__name__}。请重试，若仍失败，请检查后端版本和启动日志。"
