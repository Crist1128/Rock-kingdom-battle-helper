"""管理端战斗清理路由注册测试。

这个测试不依赖数据库内容，只确认 FastAPI 应用确实暴露了归档战斗
物理清理接口。它用于防止路由文件存在但忘记 include_router，导致
前端请求 /api/v1/admin/battles/{battle_id}/purge 时出现 404 Not Found。
"""

from app.main import create_app


def test_admin_battle_purge_routes_are_registered() -> None:
    """通过公开接口清单检查路径和方法，兼容嵌套注册的路由。"""
    paths = create_app().openapi()["paths"]
    assert "delete" in paths["/api/v1/admin/battles/{battle_id}/purge"]
    assert "get" in paths["/api/v1/admin/battles/{battle_id}/purge-plan"]
    assert "delete" in paths["/api/v1/admin/battles/purge-archived"]
