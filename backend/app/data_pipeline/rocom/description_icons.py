"""采集 BWIKI 游戏描述图鉴中的状态与印记图标，保存为本地静态资源。"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

PAGE_URL = "https://wiki.biligame.com/nrc/游戏描述图鉴"
USER_AGENT = "RockPVPHelper/1.0 (local game reference asset importer)"


def parse_description_icons(html: str, *, page_url: str = PAGE_URL) -> list[dict[str, str]]:
    """解析图鉴卡片图标与类别，返回可审阅、可重复导入的 manifest 行。"""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select(".nrc-game-description-card")
    if not cards:
        raise ValueError("游戏描述图鉴未找到卡片")
    rows = []
    seen: set[tuple[str, str]] = set()
    for card in cards:
        icon = card.select_one(".nrc-game-description-mechanic-icon img")
        name = (icon.get("alt", "").strip() if icon else "")
        if not name and icon:
            name = (icon.get("title", "") or "").strip()
        if not name:
            heading = card.select_one("[data-nrc-tag='h2'] a, h2 a, h2")
            name = heading.get_text(" ", strip=True) if heading else ""
        category_node = card.select_one(".nrc-game-description-category-chip")
        if not icon or not name or not category_node:
            continue
        category = category_node.get_text(" ", strip=True)
        src = icon.get("src") or icon.get("data-src")
        if not src:
            continue
        image_url = urljoin(page_url, src)
        key = (category, name)
        if key in seen:
            continue
        seen.add(key)
        safe_name = re.sub(r"[^\w-]+", "_", name, flags=re.UNICODE).strip("_") or "icon"
        suffix = Path(image_url.split("?")[0]).suffix or ".png"
        rows.append({
            "name": name,
            "category": category,
            "source_url": image_url,
            "asset_path": f"icons/game-descriptions/{safe_name}{suffix}",
            "page_url": page_url,
            "source": "BWIKI 洛克王国世界游戏描述图鉴",
        })
    return rows


def fetch_description_icons(
    output_dir: Path,
    *,
    manifest_path: Path | None = None,
    session: requests.Session | None = None,
    delay_seconds: float = 0.08,
) -> dict[str, int]:
    """抓取图鉴和本地图标，先下载到临时文件再原子替换。"""
    own_session = session is None
    client = session or requests.Session()
    client.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "text/html,image/avif,image/webp,*/*",
    })
    manifest_path = manifest_path or output_dir / "manifest.json"
    try:
        response = client.get(PAGE_URL, timeout=30)
        response.raise_for_status()
        response.encoding = response.apparent_encoding or "utf-8"
        rows = parse_description_icons(response.text)
        if not any(row["category"] == "印记" for row in rows):
            raise ValueError("采集结果没有印记图标，保留现有文件")
        created = skipped = 0
        for row in rows:
            target = output_dir / row["asset_path"]
            if target.is_file() and target.stat().st_size > 0:
                skipped += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            image = client.get(row["source_url"], timeout=30)
            image.raise_for_status()
            if not image.content or not image.headers.get("content-type", "").startswith("image/"):
                raise ValueError(f"图标响应不是图片：{row['name']}")
            temp = target.with_suffix(target.suffix + ".tmp")
            temp.write_bytes(image.content)
            temp.replace(target)
            created += 1
            if delay_seconds:
                time.sleep(delay_seconds)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_manifest = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
        temp_manifest.write_text(
            json.dumps({"source_url": PAGE_URL, "count": len(rows), "icons": rows},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp_manifest.replace(manifest_path)
        return {"found": len(rows), "created": created, "skipped": skipped,
                "marks": sum(row["category"] == "印记" for row in rows)}
    finally:
        if own_session:
            client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="下载 BWIKI 游戏描述图鉴状态与印记图标")
    parser.add_argument("--output", type=Path, default=Path("../frontend/public"))
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--delay", type=float, default=0.08)
    args = parser.parse_args()
    print(json.dumps(fetch_description_icons(args.output, manifest_path=args.manifest,
                                             delay_seconds=args.delay), ensure_ascii=False))


if __name__ == "__main__":
    main()
