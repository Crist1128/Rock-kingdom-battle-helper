"""FastAPI 应用生命周期测试。"""

import asyncio
from threading import Event
from time import monotonic, sleep

from fastapi.testclient import TestClient

from app import main
from app.core.startup import report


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
            pass
        assert calls == ["schema", "natures", "skills"]

    asyncio.run(enter_and_exit_lifespan())


def test_migration_status_blocks_business_and_supports_safe_retry(monkeypatch) -> None:
    """模拟慢迁移、磁盘不足和成功重试，不能在迁移期间读写业务表。"""
    release = Event()
    calls = []

    def migrate():
        calls.append("schema")
        if len(calls) == 1:
            report(50, "正在迁移本地资料", 1024, 2048)
            release.wait(5)
            raise RuntimeError("空间不足：C:/private/path")

    monkeypatch.setattr(main, "ensure_database_schema_current", migrate)
    monkeypatch.setattr(main, "ensure_core_natures_with_session", lambda: calls.append("nature"))
    monkeypatch.setattr(main, "ensure_core_skills_with_session", lambda: calls.append("skill"))
    monkeypatch.setattr(main.settings, "admin_update_token", "test")
    status = "/api/v1/startup"
    retry = status + "/retry"
    headers = {"X-Startup-Retry": "1", "X-Admin-Token": "test"}
    with TestClient(main.create_app()) as client:
        def wait_for(expected: str):
            end = monotonic() + 4
            while monotonic() < end:
                result = client.get(status).json()
                if result["status"] == expected:
                    return result
                sleep(0.02)
            raise AssertionError(f"未进入 {expected}")

        try:
            result = wait_for("starting")
            assert result["percent"] == 50 and result["copied_bytes"] == 1024
            assert client.get("/api/v1/health").status_code == 503
            assert client.get("/api/v1/team-presets").status_code == 503
            assert client.post("/api/v1/player-builds", json={}).status_code == 503
            assert client.post(retry, headers=headers).status_code == 409
        finally:
            release.set()
        failure = wait_for("failed")
        assert "空间不足" in failure["error"] and "private" not in str(failure)
        assert calls == ["schema"]
        assert client.get("/api/v1/health").status_code == 503
        assert client.post(retry).status_code == 403
        remote = {**headers, "X-Forwarded-For": "192.0.2.1"}
        assert client.post(retry, headers=remote).status_code == 403
        assert client.post(retry, headers=headers).status_code == 200
        assert wait_for("ready")["percent"] == 100
        assert client.get("/api/v1/health").json() == {"status": "ok"}
        assert client.post(retry, headers=headers).status_code == 409
        assert calls == ["schema", "schema", "nature", "skill"]
