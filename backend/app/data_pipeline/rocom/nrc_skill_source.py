"""读取 NRC 技能图鉴列表，作为赛季更新时的最新技能目录来源。

NRC 列表包含技能的属性、类别、基础威力、能耗和原文描述。这里仅做
"目录事实"解析，不根据描述猜测动态效果。动态效果仍交给规则审阅和
战斗规则组处理。
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

NRC_SKILL_LIST_URL = "https://wiki.biligame.com/nrc/%E6%8A%80%E8%83%BD%E5%88%97%E8%A1%A8"
_HEADERS = {
    "User-Agent": "RockPVPHelper/1.0 (NRC skill catalog importer)",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
_CATEGORY = {"物攻": "physical", "魔攻": "magic", "状态": "status", "防御": "defense"}


def _text(node: Any) -> str:
    return " ".join(node.stripped_strings) if node is not None else ""


def _power(value: str) -> int | None:
    value = value.strip()
    if value in {"变化", "—"}:
        return None
    if not re.fullmatch(r"\d+", value):
        raise ValueError(f"NRC 技能威力未识别：{value}")
    return int(value)


def parse_nrc_skill_catalog(html: str | bytes) -> list[dict[str, Any]]:
    """解析 NRC 技能表，并拒绝缺少关键列的页面变体。"""
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("table tr.nrc-skill-table-row")
    if not rows:
        raise ValueError("NRC 技能列表缺少 nrc-skill-table-row")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        cells = row.select("td")
        if len(cells) < 7:
            raise ValueError("NRC 技能列表存在列数不足的记录")
        link = cells[1].select_one("a[href]")
        name = _text(link or cells[1])
        if not name:
            raise ValueError("NRC 技能列表缺少技能名")
        if name in seen:
            raise ValueError(f"NRC 技能列表存在重复技能：{name}")
        raw_category = _text(cells[3])
        category = _CATEGORY.get(raw_category)
        if category is None:
            raise ValueError(f"NRC 技能类别未识别：{name} / {raw_category}")
        raw_attribute = _text(cells[2]).removesuffix("系")
        if not raw_attribute or not _text(cells[6]):
            raise ValueError(f"NRC 技能缺少属性或描述：{name}")
        href = link.get("href", "") if link else ""
        if href and href.startswith("/"):
            href = "https://wiki.biligame.com" + href
        icon = cells[0].select_one("img")
        seen.add(name)
        result.append(
            {
                "name": name,
                "url": href,
                "category": raw_category,
                "backend_category": category,
                "attribute": raw_attribute,
                "skill_icon_url": icon.get("src", "") if icon else "",
                "cost": int(_text(cells[4])),
                "power": _power(_text(cells[5])),
                "description": _text(cells[6]),
                "season": row.get("data-skill-catalog-season") or "",
                "source_format": "nrc_skill_catalog",
                "source_catalog_id": row.get("data-skill-catalog-id") or "",
            }
        )
    return result


def fetch_nrc_skill_catalog(*, timeout_seconds: float = 60) -> list[dict[str, Any]]:
    """读取线上 NRC 技能目录，不写数据库或本地正式数据。"""
    response = requests.get(NRC_SKILL_LIST_URL, headers=_HEADERS, timeout=timeout_seconds)
    if response.status_code == 567:
        fallback = (
            "https://wiki.biligame.com/nrc/index.php?title="
            f"{quote('技能列表')}&action=render"
        )
        response = requests.get(fallback, headers=_HEADERS, timeout=timeout_seconds)
    response.raise_for_status()
    return parse_nrc_skill_catalog(response.text)
