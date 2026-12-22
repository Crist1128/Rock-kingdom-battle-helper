from __future__ import annotations

import json
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.router import api_router
from app.core.config import settings
from app.core.evolution import EVOLUTION_SOURCE
from app.data_pipeline.rocom.avatar_recognizer import DEFAULT_ENEMY_SLOT_BOXES_XYXY
from app.db.base import Base
from app.db.session import get_db
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import estimate as _estimate_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.static import ElfDefinition, ElfEvolutionChain, ElfEvolutionStage
from app.utils.json import dumps_json


@pytest.fixture()
def api_client(tmp_path, monkeypatch) -> Iterator[TestClient]:
    """创建隔离的识别 API 客户端、头像模板目录和内存数据库。"""
    rocom_dir = tmp_path / "rocom"
    icons_dir = rocom_dir / "recognition" / "elf_icons_128"
    icons_dir.mkdir(parents=True)
    _write_circle_icon(icons_dir / "001_red.png", (220, 30, 30))
    _write_circle_icon(icons_dir / "002_green.png", (30, 220, 30))
    monkeypatch.setattr(settings, "rocom_data_dir", str(rocom_dir))

    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )
    Base.metadata.create_all(engine)
    with TestingSessionLocal() as session:
        session.add_all(
            [
                ElfDefinition(
                    elf_id="rocom_elf_0001_test",
                    elf_name="red",
                    avatar="/avatars/red.png",
                    element_types_json=dumps_json(["fire"]),
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                    data_version="test",
                ),
                ElfDefinition(
                    elf_id="rocom_elf_0002_test",
                    elf_name="green",
                    avatar="/avatars/green.png",
                    element_types_json=dumps_json(["grass"]),
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                    data_version="test",
                ),
                ElfDefinition(
                    elf_id="rocom_elf_0001_boss",
                    elf_name="boss_red",
                    avatar="/avatars/boss_red.png",
                    element_types_json=dumps_json(["fire"]),
                    base_hp_talent=120,
                    base_physical_attack_talent=120,
                    base_physical_defense_talent=120,
                    base_magic_attack_talent=120,
                    base_magic_defense_talent=120,
                    base_speed_talent=120,
                    data_version="test",
                ),
                ElfEvolutionChain(
                    chain_id="chain_red",
                    chain_key="chain_red",
                    chain_name="red -> boss_red",
                    source=EVOLUTION_SOURCE,
                    data_version="test",
                ),
                ElfEvolutionStage(
                    chain_id="chain_red",
                    elf_id="rocom_elf_0001_test",
                    stage_index=1,
                    stage_name="red",
                    source_stage_json=dumps_json({"source_pet_id": 1}),
                    data_version="test",
                ),
                ElfEvolutionStage(
                    chain_id="chain_red",
                    elf_id="rocom_elf_0001_boss",
                    stage_index=2,
                    stage_name="boss_red",
                    evolves_from_elf_id="rocom_elf_0001_test",
                    source_stage_json=dumps_json({"source_pet_id": 1}),
                    data_version="test",
                ),
            ]
        )
        session.commit()

    app = FastAPI()
    app.include_router(api_router, prefix="/api")

    def override_get_db() -> Iterator[Session]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _write_circle_icon(path, color: tuple[int, int, int]) -> None:
    image = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((12, 12, 116, 116), fill=(*color, 255))
    image.save(path)


def _build_default_size_screenshot() -> bytes:
    image = Image.new("RGBA", (1150, 643), (20, 20, 20, 255))
    icon = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon)
    draw.ellipse((12, 12, 116, 116), fill=(220, 30, 30, 255))
    x1, y1, x2, y2 = DEFAULT_ENEMY_SLOT_BOXES_XYXY[0]
    image.alpha_composite(icon.resize((x2 - x1, y2 - y1)), (x1, y1))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_recognition_api_returns_confirmable_candidates(api_client: TestClient) -> None:
    """上传截图后应返回每个敌方槽位的候选，并把模板候选映射到数据库精灵。"""
    response = api_client.post(
        "/api/v1/recognition/enemy-lineup?top_k=2",
        files={"file": ("screenshot.png", _build_default_size_screenshot(), "image/png")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["source_image_size"] == [1150, 643]
    assert body["icon_template_count"] == 2
    assert len(body["slots"]) == 6
    assert len(body["slots"][0]["candidates"]) == 2
    first_candidate = body["slots"][0]["candidates"][0]
    assert first_candidate["dex_no"] == "001"
    assert first_candidate["icon_url"].endswith("/001_red.png")
    assert first_candidate["matched_elves"][0]["elf_id"] == "rocom_elf_0001_test"
    assert [elf["elf_id"] for elf in first_candidate["matched_elves"]] == ["rocom_elf_0001_test"]
    assert first_candidate["related_forms"][0]["elf_id"] == "rocom_elf_0001_boss"
    assert first_candidate["related_forms"][0]["recognition_role"] == "runtime_form"
    assert first_candidate["related_forms"][0]["related_opening_elf_id"] == "rocom_elf_0001_test"
    assert "不会自动写入阵容" in body["warnings"][0]


def test_recognition_api_uses_custom_slot_boxes(api_client: TestClient) -> None:
    """校准页的 ROI 应被用作识别槽位，并在响应中标记来源。"""
    custom_boxes = [
        {
            "x1": 100 + index * 10,
            "y1": 80 + index * 60,
            "x2": 164 + index * 10,
            "y2": 144 + index * 60,
        }
        for index in range(6)
    ]
    response = api_client.post(
        "/api/v1/recognition/enemy-lineup?top_k=1&include_debug=false",
        files={"file": ("screenshot.png", _build_default_size_screenshot(), "image/png")},
        data={"slot_boxes_json": json.dumps(custom_boxes)},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["slots"][0]["box"] == custom_boxes[0]
    assert body["slots"][0]["location_method"] == "custom_boxes"


def test_recognition_api_accepts_frontend_top5_request(api_client: TestClient) -> None:
    """前端准备页默认请求 Top5，应通过参数校验并返回可确认候选。"""
    response = api_client.post(
        "/api/v1/recognition/enemy-lineup?top_k=5&include_debug=true",
        files={"file": ("screenshot.png", _build_default_size_screenshot(), "image/png")},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["slots"]) == 6
    assert 1 <= len(body["slots"][0]["candidates"]) <= 5
    assert body["debug_artifacts"] is not None


def test_recognition_api_rejects_top_k_over_debug_limit(api_client: TestClient) -> None:
    """TopK 上限保持为 Top5，避免前端误请求过大的调试候选集。"""
    response = api_client.post(
        "/api/v1/recognition/enemy-lineup?top_k=6",
        files={"file": ("screenshot.png", _build_default_size_screenshot(), "image/png")},
    )

    assert response.status_code == 422


def test_recognition_api_rejects_invalid_image(api_client: TestClient) -> None:
    """非图片上传应返回 400，避免进入模板识别流程。"""
    response = api_client.post(
        "/api/v1/recognition/enemy-lineup",
        files={"file": ("bad.txt", b"not an image", "text/plain")},
    )

    assert response.status_code == 400


def test_recognition_api_can_skip_debug_artifacts(api_client: TestClient) -> None:
    """调用方可关闭调试图片落盘，避免不需要时产生本地文件。"""
    response = api_client.post(
        "/api/v1/recognition/enemy-lineup?top_k=2&include_debug=false",
        files={"file": ("screenshot.png", _build_default_size_screenshot(), "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["debug_artifacts"] is None


def test_capture_agent_status_returns_not_run_when_missing(api_client: TestClient) -> None:
    """未运行桌面捕获 Agent 时，状态接口应返回可展示的 not_run。"""
    response = api_client.get("/api/v1/recognition/capture-agent/status")

    assert response.status_code == 200
    body = response.json()
    assert body["status_exists"] is False
    assert body["probe_status"] == "not_run"
    assert body["preview_image_url"] is None


def test_capture_agent_status_returns_preview_url(api_client: TestClient) -> None:
    """存在 Agent 输出时，状态接口应返回最近截图的可访问 URL。"""
    capture_dir = Path(settings.rocom_data_dir).parent / "capture_agent"
    assert capture_dir
    capture_dir.mkdir(parents=True, exist_ok=True)
    image_path = capture_dir / "latest_capture.png"
    Image.new("RGBA", (8, 8), (100, 100, 100, 255)).save(image_path)
    (capture_dir / "status.json").write_text(
        json.dumps(
            {
                "schema_version": "capture_agent_status_v1",
                "checked_at_unix_ms": 1785038400000,
                "graphics_capture_supported": True,
                "probe_status": "captured",
                "target_keyword": "洛克",
                "window_found_count": 1,
                "selected_window": {"title": "洛克王国世界", "width": 8, "height": 8},
                "capture": {
                    "method": "gdi_window_dc_bitblt",
                    "image_path": str(image_path),
                    "width": 8,
                    "height": 8,
                    "elapsed_ms": 1,
                    "stats": {"non_black_ratio": 1.0},
                },
                "message": "已读取窗口。",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    response = api_client.get("/api/v1/recognition/capture-agent/status")

    assert response.status_code == 200
    body = response.json()
    assert body["status_exists"] is True
    assert body["probe_status"] == "captured"
    assert body["preview_image_url"] == "/api/v1/assets/capture-agent/latest_capture.png"
