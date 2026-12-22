"""系别名称兼容映射测试。"""

from app.core.element_aliases import canonical_element_type


def test_bwiki_element_aliases_use_dark_and_ghost_canonical_keys() -> None:
    """BWiki 的恶系/幽系显示名与历史别名都归一到稳定英文键。"""
    assert canonical_element_type("恶系") == "dark"
    assert canonical_element_type("恶魔系") == "dark"
    assert canonical_element_type("暗系") == "dark"
    assert canonical_element_type("幽系") == "ghost"
    assert canonical_element_type("幽灵系") == "ghost"
