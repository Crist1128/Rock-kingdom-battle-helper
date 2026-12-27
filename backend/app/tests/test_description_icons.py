"""BWIKI 游戏描述图鉴图标采集的解析、路径和幂等回归。"""

import pytest

from app.data_pipeline.rocom.description_icons import parse_description_icons


def test_parse_description_and_mark_icons_from_catalog():
    rows = parse_description_icons("""
      <div class="nrc-game-description-card">
        <span class="nrc-game-description-category-chip">印记</span>
        <div class="nrc-game-description-mechanic-icon">
          <img alt="暗涌印记" src="/images/nrc/thumb/6/63/icon.png/32px-BattleStatus_830138.png">
        </div>
      </div>
      <div class="nrc-game-description-card">
        <span class="nrc-game-description-category-chip">状态</span>
        <div class="nrc-game-description-mechanic-icon">
          <img alt="冻结" src="https://wiki.example/freeze.png">
        </div>
      </div>
    """)
    assert len(rows) == 2
    mark = rows[0]
    assert mark["name"] == "暗涌印记" and mark["category"] == "印记"
    assert mark["asset_path"] == "icons/game-descriptions/暗涌印记.png"
    assert mark["source_url"].startswith("https://wiki.biligame.com")
    assert rows[1]["name"] == "冻结"


def test_parse_fails_closed_when_catalog_is_missing():
    with pytest.raises(ValueError, match="未找到"):
        parse_description_icons("<html><div>页面结构改变</div></html>")
