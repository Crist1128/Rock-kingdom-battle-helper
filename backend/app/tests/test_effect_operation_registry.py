"""技能效果扩展处理器注册表测试。"""

import pytest

from app.models.event import BattleEvent
from app.services import effect_operation_registry
from app.services.effect_operation_executor import EffectOperationExecutor


def test_register_operation_handler_is_retrievable(monkeypatch) -> None:
    """新机制处理器可按操作类型查找。"""
    monkeypatch.setattr(effect_operation_registry, "_handlers", {})

    def handler(executor, event, operation, index):
        return {"status": "resolved", "operation": operation["operation"], "index": index}

    effect_operation_registry.register_operation_handler("custom_mark", handler)

    assert effect_operation_registry.get_operation_handler("custom_mark") is handler
    assert effect_operation_registry.registered_operation_types() == frozenset({"custom_mark"})


def test_duplicate_operation_handler_registration_fails(monkeypatch) -> None:
    """重复注册应显式失败，避免处理器被静默覆盖。"""
    monkeypatch.setattr(effect_operation_registry, "_handlers", {})
    def handler(executor, event, operation, index):
        return {"status": "resolved"}

    effect_operation_registry.register_operation_handler("custom_mark", handler)

    with pytest.raises(ValueError, match="已注册"):
        effect_operation_registry.register_operation_handler("custom_mark", handler)


def test_executor_dispatches_registered_operation(monkeypatch) -> None:
    """执行器可将新操作交给注册处理器。"""
    monkeypatch.setattr(effect_operation_registry, "_handlers", {})

    def handler(executor, event, operation, index):
        return {"status": "resolved", "effect_id": operation["effect_id"], "index": index}

    effect_operation_registry.register_operation_handler("custom_mark", handler)
    executor = EffectOperationExecutor(None)
    event = BattleEvent(
        event_id="event_test",
        battle_id="battle_test",
        turn_number=1,
        event_type="skill_use",
        actor_side="self",
        payload_json="{}",
    )

    result = executor._execute_operation(
        event,
        {"operation": "custom_mark", "condition": "always", "effect_id": "mark_test"},
        0,
    )

    assert result == {"status": "resolved", "effect_id": "mark_test", "index": 0}
