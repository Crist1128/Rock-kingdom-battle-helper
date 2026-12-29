"""独立抓取 NRC 精灵培养预设和进化链。

基础精灵资料由 rocom/NRC 图鉴管线维护。本模块只保存会随赛季变化的培养统计，
以及从详情页提取的进化链，支持 raw -> cleaned -> importer 的离线流程。
"""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

from app.data_pipeline.rocom.nrc_avatar_source import fetch_nrc_avatar_list

BASE_URL = "https://wiki.biligame.com"
DEFAULT_RAW = Path("../data/rocom/raw/nrc_pet_usage_raw.json")
DEFAULT_CLEANED = Path("../data/rocom/cleaned_nrc_pet_usage")
NATURES_URL = "https://wiki.biligame.com/nrc/%E6%80%A7%E6%A0%BC"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/124 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def parse_evolution_chain(html: str | bytes, *, page_name: str) -> list[dict[str, Any]]:
    """解析详情页所有分支，保留阶段链接和进化条件。"""
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.select_one("#sd-p-evolution")
    if panel is None:
        return []
    branches: list[dict[str, Any]] = []
    for group in panel.select(".sd-p-evo-group"):
        branch = str(group.get("data-sd-p-evo-branch") or "1")
        stages: list[dict[str, Any]] = []
        nodes = group.select(".sd-p-evo-node")
        connectors = group.select(".sd-p-evo-connector")
        for index, node in enumerate(nodes, start=1):
            card = node.select_one(".sd-p-evo-card")
            if card is None:
                continue
            name_node = card.select_one(".sd-p-evo-name-main a, .sd-p-evo-name-main")
            name = name_node.get_text(" ", strip=True) if name_node else ""
            href = str(name_node.get("href") or "") if name_node else ""
            subtitle = card.select_one(".sd-p-evo-name-sub")
            stages.append(
                {
                    "stage_index": index,
                    "stage_name": name,
                    "page": href.removeprefix("/nrc/") if href.startswith("/nrc/") else name,
                    "url": urljoin(BASE_URL, href) if href else "",
                    "form_name": subtitle.get_text(" ", strip=True) if subtitle else None,
                    "condition": (
                        connectors[index - 1]
                        .select_one(".sd-p-evo-condition")
                        .get_text(" ", strip=True)
                        if index - 1 < len(connectors)
                        and connectors[index - 1].select_one(".sd-p-evo-condition")
                        else None
                    ),
                }
            )
        if stages:
            branches.append(
                {
                    "branch": branch,
                    "name": group.select_one(".sd-p-muted").get_text(" ", strip=True)
                    if group.select_one(".sd-p-muted")
                    else page_name,
                    "stages": stages,
                }
            )
    return branches


def parse_natures(html: str | bytes) -> list[dict[str, Any]]:
    """解析 NRC 30 种正式性格名称及提升/降低属性。"""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select(".nrc-natures .nn-card")
    if len(cards) != 30:
        raise ValueError(f"性格页面应包含 30 条性格，实际解析到 {len(cards)} 条")
    rows: list[dict[str, Any]] = []
    for card in cards:
        name_node = card.select_one(".nn-card-title")
        up_node = card.select_one(".nn-up")
        down_node = card.select_one(".nn-down")
        name = name_node.get_text(" ", strip=True) if name_node else ""
        up_text = up_node.get_text(" ", strip=True) if up_node else ""
        down_text = down_node.get_text(" ", strip=True) if down_node else ""
        positive = re.sub(r"^↑\s*", "", up_text).strip()
        negative = re.sub(r"^↓\s*", "", down_text).strip()
        if not name or not positive or not negative:
            raise ValueError(f"性格页面存在字段不完整的记录：{name!r}")
        rows.append(
            {"nature_name": name, "positive_stat_name": positive, "negative_stat_name": negative}
        )
    return rows


def _page_usage_attributes(soup: BeautifulSoup) -> tuple[str, str, str]:
    root = soup.select_one("[data-pet-usage-api][data-pet-usage-page]")
    if root is None:
        raise ValueError("详情页缺少 data-pet-usage-api/data-pet-usage-page")
    return (
        str(root.get("data-pet-usage-page")),
        str(root.get("data-pet-id") or ""),
        str(root["data-pet-usage-api"]),
    )


def _fetch_detail(session: requests.Session, page: str, url: str) -> str:
    """读取详情页，依次使用常规页面、render 和 MediaWiki parse API。"""
    response = session.get(url, timeout=30)
    if response.status_code == 567:
        render_url = f"https://wiki.biligame.com/nrc/index.php?title={quote(page)}&action=render"
        response = session.get(render_url, timeout=30)
    if response.status_code == 567:
        api_url = (
            "https://wiki.biligame.com/nrc/api.php?action=parse&page="
            f"{quote(page)}&prop=text&format=json"
        )
        response = session.get(api_url, timeout=30)
        response.raise_for_status()
        html = response.json().get("parse", {}).get("text", {}).get("*")
        if not isinstance(html, str) or not html:
            raise ValueError(f"MediaWiki API 响应缺少详情页 HTML：{page}")
        return html
    response.raise_for_status()
    return response.text


def scrape_nrc_pet_usage(
    *, limit: int = 0, delay: float = 0.25, output: Path = DEFAULT_RAW, retries: int = 3
) -> dict[str, Any]:
    """抓取列表中的详情页、培养接口和进化链，输出原始 JSON。"""
    # 离线解析和公共包导入不依赖在线采集的可选客户端。
    try:
        from app.data_pipeline.nrc_pet_usage.crypto_client import PetUsageClient
    except ModuleNotFoundError as exc:
        if exc.name != "cryptography":
            raise
        raise RuntimeError(
            '在线采集需在 backend 目录执行 python -m pip install -e ".[crawler]"'
        ) from exc

    try:
        records = fetch_nrc_avatar_list(limit=limit)
        list_source = "live_nrc_list"
    except Exception as exc:
        # 复用之前下载并校验过的 NRC 列表缓存，详情和赛季接口仍逐只在线更新。
        cached_list = Path("../data/rocom/raw/nrc_avatars_raw.json")
        if not cached_list.exists():
            raise
        cached_rows = json.loads(cached_list.read_text(encoding="utf-8"))
        if not isinstance(cached_rows, list) or not cached_rows:
            raise RuntimeError(f"NRC 列表实时请求失败且缓存列表无效：{exc}") from exc
        records = cached_rows[:limit] if limit > 0 else cached_rows
        list_source = f"cached_nrc_list_after_live_error: {exc}"
    session = requests.Session()
    session.headers.update(HEADERS)
    nature_response = session.get(NATURES_URL, timeout=30)
    nature_response.raise_for_status()
    nature_rows = parse_natures(nature_response.text)
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    total = len(records)
    previous_by_identity: dict[str, dict[str, Any]] = {}
    if output.exists():
        try:
            previous = json.loads(output.read_text(encoding="utf-8"))
            previous_by_identity = {
                str(item.get("record", {}).get("identity_key")): item
                for item in previous.get("records", [])
                if isinstance(item, dict) and isinstance(item.get("record"), dict)
            }
        except (OSError, json.JSONDecodeError):
            previous_by_identity = {}
    for index, record in enumerate(records, start=1):
        name = str(record["name"])
        cached = previous_by_identity.get(str(record.get("identity_key")))
        if cached and cached.get("usage") and not cached.get("error"):
            results.append(cached)
            print(f"\r复用已完成培养数据 {index}/{total} {name}", end="", flush=True)
            continue
        url = str(record.get("url") or urljoin(BASE_URL, f"/nrc/{record.get('page', name)}"))
        print(f"\r抓取培养预设 {index}/{total} {name}", end="", flush=True)
        item: dict[str, Any] = {
            "record": record,
            "url": url,
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        try:
            page_key = str(record.get("page") or name)
            html = _fetch_detail(session, page_key, url)
            # 使用 requests 解码后的文本，避免 NRC 页面内旧 charset 标记造成中文乱码。
            soup = BeautifulSoup(html, "html.parser")
            page, pet_id, api_url = _page_usage_attributes(soup)
            item["evolution"] = parse_evolution_chain(html, page_name=name)
            usage = PetUsageClient(
                api_url=api_url, session=session, max_retries=retries
            ).fetch(page=page, referer=url)
            item.update(
                {
                    "pet_id": pet_id,
                    "page": page,
                    "usage": usage,
                }
            )
            results.append(item)
        except Exception as exc:
            errors.append({"name": name, "url": url, "error": str(exc)})
            item["error"] = str(exc)
            results.append(item)
        if delay > 0 and index < total:
            time.sleep(delay)
        # 每条记录即时落盘，长批次中断后可从成功记录续跑，避免丢失已完成结果。
        checkpoint = {
            "source": "biligame_nrc_pet_usage_v2",
            "list_source": list_source,
            "updated_at": datetime.now(UTC).isoformat(),
            "nature_definitions": nature_rows,
            "records": results,
            "errors": errors,
            "stats": {"total": total, "success": len(results) - len(errors), "failed": len(errors)},
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")
    print()
    payload = {
        "source": "biligame_nrc_pet_usage_v2",
        "list_source": list_source,
        "updated_at": datetime.now(UTC).isoformat(),
        "nature_definitions": nature_rows,
        "records": results,
        "errors": errors,
        "stats": {"total": total, "success": total - len(errors), "failed": len(errors)},
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def clean_usage_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """截取赛季预设并生成稳定的导入格式。"""
    elves: list[dict[str, Any]] = []
    evolutions: list[dict[str, Any]] = []
    warnings: list[str] = []
    stat_keys = {
        "生命": "hp",
        "物攻": "atk",
        "物防": "def",
        "魔攻": "sp_atk",
        "魔防": "sp_def",
        "速度": "spd",
    }
    for item in payload.get("records", []):
        if not isinstance(item, dict):
            continue
        record = item.get("record") if isinstance(item.get("record"), dict) else {}
        for branch in item.get("evolution", []):
            if isinstance(branch, dict) and branch.get("stages"):
                source_page = item.get("page") or record.get("page")
                evolutions.append(
                    {
                        "chain_key": f"nrc:{source_page}:{branch.get('branch')}",
                        "chain_name": branch.get("name"),
                        "source_page": source_page,
                        "stages": branch["stages"],
                    }
                )
        if item.get("error") or not isinstance(item.get("usage"), dict):
            continue
        usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
        team = usage.get("teams", {}).get("2", {}) if isinstance(usage.get("teams"), dict) else {}
        skills = _top_entries(team, "skills", 4)
        natures = _top_entries(team, "natures", 3)
        for nature in natures:
            nature["default"] = nature["rank"] == 1
        bloodlines = _top_entries(team, "bloodlines", 3)
        talents = []
        for entry in _top_entries(team, "talents", 3):
            name = str(entry["name"])
            talents.append({**entry, "stat_key": stat_keys.get(name), "value": 10})
        if not skills or not natures:
            warnings.append(f"{record.get('name') or item.get('page')} 缺少 PVP 技能或性格统计")
        elves.append(
            {
                "name": record.get("name"),
                "page": item.get("page") or record.get("page"),
                "number": record.get("number"),
                "skills": skills,
                "natures": natures,
                "bloodlines": bloodlines,
                "talents": talents,
                "updated_at": usage.get("updated_at"),
            }
        )
    source_stats = payload.get("stats", {})
    source_record_count = len(payload.get("records", []))
    return {
        "source": payload.get("source"),
        "data_version": datetime.now(UTC).strftime("nrc_pet_usage_%Y%m%d"),
        "nature_definitions": payload.get("nature_definitions", []),
        "elves": elves,
        "evolution_chains": evolutions,
        "warnings": warnings,
        "stats": {
            "nature_definitions": len(payload.get("nature_definitions", [])),
            "elves": len(elves),
            "evolution_chains": len(evolutions),
            "warnings": len(warnings),
            "source_total": int(source_stats.get("total", source_record_count)),
            "source_success": int(source_stats.get("success", source_record_count)),
            "source_failed": int(source_stats.get("failed", 0)),
        },
    }


def _top_entries(team: dict[str, Any], field: str, count: int) -> list[dict[str, Any]]:
    """从指定 PVP 榜单截取前 N 项并标记原始排名。"""
    values = team.get(field) if isinstance(team.get(field), list) else []
    return [
        {**value, "rank": rank}
        for rank, value in enumerate(values[:count], start=1)
        if isinstance(value, dict) and value.get("name")
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="抓取 NRC 精灵培养预设与进化链")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--output", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--cleaned-dir", type=Path, default=DEFAULT_CLEANED)
    args = parser.parse_args()
    payload = scrape_nrc_pet_usage(
        limit=args.limit, delay=args.delay, output=args.output, retries=args.retries
    )
    cleaned = clean_usage_payload(payload)
    args.cleaned_dir.mkdir(parents=True, exist_ok=True)
    (args.cleaned_dir / "elf_usage_presets.json").write_text(
        json.dumps(cleaned["elves"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.cleaned_dir / "nature_definitions.json").write_text(
        json.dumps(cleaned["nature_definitions"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.cleaned_dir / "evolution_chains.json").write_text(
        json.dumps(cleaned["evolution_chains"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.cleaned_dir / "import_summary.json").write_text(
        json.dumps(
            {
                **{k: cleaned[k] for k in ("source", "data_version", "warnings", "stats")},
                "list_source": payload.get("list_source"),
                "errors": payload.get("errors", []),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps(cleaned["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
