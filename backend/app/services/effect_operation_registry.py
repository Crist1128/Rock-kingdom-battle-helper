"""可扩展技能效果操作处理器注册表。"""

from collections.abc import Callable
from typing import Any, Protocol

from app.models.event import BattleEvent


class OperationExecutor(Protocol):
    """处理器允许使用的最小执行器接口。"""

    def _skipped(self, operation: dict[str, Any], index: int, reason: str) -> dict[str, Any]: ...


OperationHandler = Callable[
    [OperationExecutor, BattleEvent, dict[str, Any], int],
    dict[str, Any],
]
_handlers: dict[str, OperationHandler] = {}


def register_operation_handler(operation_type: str, handler: OperationHandler) -> None:
    """注册新机制处理器，重复注册时拒绝静默覆盖。"""
    normalized = operation_type.strip()
    if not normalized:
        raise ValueError("operation_type 不能为空")
    if normalized in _handlers:
        raise ValueError(f"效果操作处理器已注册：{normalized}")
    _handlers[normalized] = handler


def get_operation_handler(operation_type: str) -> OperationHandler | None:
    """读取扩展机制处理器。"""
    return _handlers.get(operation_type)


def registered_operation_types() -> frozenset[str]:
    """返回当前扩展处理器名称集合。"""
    return frozenset(_handlers)
