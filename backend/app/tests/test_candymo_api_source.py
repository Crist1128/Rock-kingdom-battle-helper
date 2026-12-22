import pytest

from app.data_pipeline.rocom import candymo_api_source


def test_candymo_local_config_and_environment(monkeypatch) -> None:
    monkeypatch.delenv("CANDYMO_API_KEY", raising=False)
    config = {}
    monkeypatch.setattr(candymo_api_source, "dotenv_values", lambda *args, **kwargs: config)
    with pytest.raises(ValueError, match="CANDYMO_API_KEY"):
        candymo_api_source.candymo_headers()
    config["CANDYMO_API_KEY"] = "local-test"
    assert candymo_api_source.candymo_headers()["X-API-Key"] == "local-test"
    monkeypatch.setenv("CANDYMO_API_KEY", "env-test")
    assert candymo_api_source.candymo_headers()["X-API-Key"] == "env-test"


def test_candymo_catalog_shape(monkeypatch) -> None:
    monkeypatch.setattr(
        candymo_api_source,
        "_get_json",
        lambda _session, _path: [
            {"head_icon_url": "/icon.png", "base_hp": 1, "base_spd": 2}
        ],
    )
    rows = candymo_api_source.fetch_candymo_pet_catalog()
    assert rows[0]["head_icon_url"] == "/icon.png"
