from __future__ import annotations

from typing import Any

import requests

from app.data_pipeline.rocom.candymo_pet_stat_source import (
    fetch_all_pvp_stats,
    fetch_pet_pvp_stat,
)


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


def test_fetch_pet_pvp_stat_selects_pvp_team(monkeypatch) -> None:
    monkeypatch.setenv("CANDYMO_API_KEY", "test-only")
    payload = {
        "data": {
            "query": {"version": 3},
            "records": [
                {
                    "pet_base_id": 3001,
                    "statistics": [
                        {"team_name": "world", "top_skill": [{"id": 1}]},
                        {
                            "team_name": "pvp",
                            "top_talent": [{"id": 1}],
                            "top_nature": [{"id": 2}],
                            "top_blood": [{"id": 3}],
                            "top_skill": [{"id": 4}],
                        },
                    ],
                }
            ],
        }
    }

    monkeypatch.setattr(requests.Session, "post", lambda *args, **kwargs: _Response(payload))

    result = fetch_pet_pvp_stat(3001)

    assert result["version"] == 3
    assert result["pvp"]["top_skill"] == [{"id": 4}]


def test_fetch_all_pvp_stats_keeps_error_list(monkeypatch) -> None:
    def fake_fetch(pet_id: int, **kwargs):
        if pet_id == 2:
            raise RuntimeError("temporary failure")
        return {"pet_base_id": pet_id, "pvp": {}, "status": "ok"}

    monkeypatch.setattr(
        "app.data_pipeline.rocom.candymo_pet_stat_source.fetch_pet_pvp_stat", fake_fetch
    )

    result = fetch_all_pvp_stats([1, 2], workers=2, retries=0)

    assert result["stats"] == {"total": 2, "success": 1, "failed": 1}
    assert result["errors"][0]["pet_base_id"] == 2
