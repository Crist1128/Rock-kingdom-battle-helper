"""规则能力发现接口测试。"""

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.skill_rule_capability_service import (
    _implemented_capabilities,
    _pending_capabilities,
)


def test_rule_capabilities_endpoint_exposes_safe_registry_metadata() -> None:
    response = TestClient(create_app()).get("/api/v1/rule-preview/capabilities")
    assert response.status_code == 200
    body = response.json()
    assert any(item["id"] == "slot_power" for item in body)
    assert any(item["id"] == "lethal_trait" and item["revision"] == 1 for item in body)
    assert all("id" in item and "revision" in item for item in body)
    assert all("class" not in item and "module" not in item for item in body)


def test_capability_audit_distinguishes_preview_from_formal_battle_execution() -> None:
    implemented = {item.key: item for item in _implemented_capabilities({})}
    pending = {
        item.key: item
        for item in _pending_capabilities({}, {}, {})
    }

    assert implemented["dedication_preview_and_input"].implemented
    assert "接入工作台伤害、连击和能耗" in implemented["dedication_preview_and_input"].notes
    assert implemented["transmission_round_start"].implemented
    assert implemented["adjacent_slot_swap_preview"].implemented
    assert "正式四槽环形交换" in implemented["adjacent_slot_swap_preview"].label
    assert "整招仅完成时执行" in implemented["adjacent_slot_swap_preview"].notes
    assert implemented["interrupt_and_cooldown_preview"].implemented
    assert "改用被允许的其他技能或切换时取消" in implemented["charge_minimal_state_machine"].notes
    assert not pending["dedication"].implemented
    assert "随机分配需局内确认" in pending["dedication"].notes
    assert implemented["lethal_trait_preview"].implemented
    assert "正式工作台尚未接管" in implemented["lethal_trait_preview"].notes
    assert "工作台提供双方确认卡" in implemented["versioned_burst_inheritance"].notes
    assert "杠杆置换已接正式" in implemented["lifecycle_and_adjacent_preview"].notes
    assert "burst_history_inheritance" not in pending
    assert "正式星陨结算" in implemented["starwatch_starfall_consumption"].notes
