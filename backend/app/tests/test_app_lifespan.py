"""FastAPI 应用生命周期测试。"""

import asyncio

from app import main


def test_lifespan_initializes_database_and_core_rules(monkeypatch) -> None:
    """应用 lifespan 按固定顺序完成轻量启动初始化。"""
    calls: list[str] = []
    monkeypatch.setattr(main, "ensure_database_schema_current", lambda: calls.append("schema"))
    monkeypatch.setattr(
        main,
        "ensure_core_natures_with_session",
        lambda: calls.append("natures"),
    )
    monkeypatch.setattr(
        main,
        "ensure_core_skills_with_session",
        lambda: calls.append("skills"),
    )
    # 旧配置即使曾经启用在线同步，也不能在启动时发起爬取。
    monkeypatch.setattr(main.settings, "rocom_auto_update_on_startup", True)
    monkeypatch.setattr(
        "app.services.rocom_data_update_service.start_rocom_update_thread",
        lambda *_: calls.append("crawler"),
    )

    app = main.create_app()

    async def enter_and_exit_lifespan() -> None:
        async with app.router.lifespan_context(app):
            assert calls == ["schema", "natures", "skills"]

    asyncio.run(enter_and_exit_lifespan())
