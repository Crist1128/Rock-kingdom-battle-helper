"""通过 MediaWiki API 批量读取 NRC 精灵详情页原始模板。

该数据源读取公开的 ``action=query`` 接口，一次请求多个页面，不依赖培养页的
PetUsage 接口。它用于全量基础资料和进化字段的稳定抓取，赛季培养榜单仍由独立
的培养数据管线负责。
"""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

API_URL = "https://wiki.biligame.com/nrc/api.php"
DEFAULT_INPUT = Path("../data/rocom/raw/nrc_avatars_raw.json")
DEFAULT_OUTPUT = Path("../data/rocom/raw/nrc_mediawiki_details_raw.json")
HEADERS = {
    "User-Agent": "RockPVPHelper/1.0 (MediaWiki batch importer)",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def _batches(values: list[str], size: int) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def _template_fields(wikitext: str) -> dict[str, str]:
    """提取精灵模板的简单键值字段，保留原始中文文本。"""
    fields: dict[str, str] = {}
    for line in wikitext.splitlines():
        match = re.match(r"^\s*\|\s*([^=|]+?)\s*=\s*(.*?)\s*$", line)
        if match:
            fields[match.group(1).strip()] = match.group(2).strip()
    return fields


def _fetch_raw_page(session: requests.Session, page_name: str) -> dict[str, Any] | None:
    """API 被边缘防护拦截时，回退到 MediaWiki 的 action=raw 页面。"""
    response = session.get(
        "https://wiki.biligame.com/nrc/index.php",
        params={"title": page_name, "action": "raw"},
        timeout=60,
    )
    if response.status_code != 200 or not response.text.strip():
        return None
    return {
        "page": page_name,
        "pageid": None,
        "revid": None,
        "timestamp": None,
        "wikitext": response.text,
        "fields": _template_fields(response.text),
    }


def fetch_wikitext_batches(
    pages: list[str], *, batch_size: int = 50, delay_seconds: float = 0.1
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """批量读取页面原始 wikitext，返回成功页面和错误清单。"""
    session = requests.Session()
    session.headers.update(HEADERS)
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    unique_pages = list(dict.fromkeys(page for page in pages if page))
    for index, batch in enumerate(_batches(unique_pages, batch_size), start=1):
        response = session.get(
            API_URL,
            params={
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "prop": "revisions",
                "rvprop": "content|ids|timestamp",
                "rvslots": "main",
                "titles": "|".join(batch),
            },
            timeout=60,
        )
        if response.status_code == 567 and len(batch) > 1:
            nested_rows, nested_errors = fetch_wikitext_batches(
                batch, batch_size=max(1, len(batch) // 2), delay_seconds=delay_seconds
            )
            rows.extend(nested_rows)
            errors.extend(nested_errors)
            continue
        if response.status_code == 567:
            raw_row = _fetch_raw_page(session, batch[0])
            if raw_row is None:
                errors.append({"page": batch[0], "error": "MediaWiki API 和 action=raw 均被拦截"})
            else:
                rows.append(raw_row)
            continue
        response.raise_for_status()
        payload = response.json()
        returned = {
            str(page.get("title")): page for page in payload.get("query", {}).get("pages", [])
        }
        for page_name in batch:
            page = returned.get(page_name)
            revision = (page or {}).get("revisions", [{}])[0]
            content = ((revision.get("slots") or {}).get("main") or {}).get("content")
            if not page or page.get("missing") or not isinstance(content, str):
                errors.append({"page": page_name, "error": "页面不存在或缺少 wikitext"})
                continue
            rows.append(
                {
                    "page": page_name,
                    "pageid": page.get("pageid"),
                    "revid": revision.get("revid"),
                    "timestamp": revision.get("timestamp"),
                    "wikitext": content,
                    "fields": _template_fields(content),
                }
            )
        progress = min(index * batch_size, len(unique_pages))
        print(f"\rMediaWiki 批量读取 {progress}/{len(unique_pages)}", end="", flush=True)
        if delay_seconds > 0 and index * batch_size < len(unique_pages):
            time.sleep(delay_seconds)
    print()
    session.close()
    return rows, errors


def fetch_from_nrc_records(
    records: list[dict[str, Any]], *, batch_size: int = 50, delay_seconds: float = 0.1
) -> dict[str, Any]:
    """按 NRC 列表记录读取详情页，并把列表身份附加到批量结果。"""
    pages = [str(record.get("page") or record.get("name") or "") for record in records]
    rows, errors = fetch_wikitext_batches(pages, batch_size=batch_size, delay_seconds=delay_seconds)
    by_page: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_page.setdefault(str(record.get("page") or record.get("name") or ""), []).append(record)
    for row in rows:
        candidates = by_page.get(row["page"], [])
        row["nrc_records"] = candidates
    return {
        "source": "biligame_nrc_mediawiki_api",
        "updated_at": datetime.now(UTC).isoformat(),
        "stats": {
            "requested": len(records),
            "unique_pages": len(set(pages)),
            "success": len(rows),
            "failed": len(errors),
        },
        "records": rows,
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="批量抓取 NRC 精灵详情页 MediaWiki 原始模板")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--delay", type=float, default=0.1)
    args = parser.parse_args()
    records = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(records, list) or not records:
        raise ValueError("输入文件不是有效的 NRC 列表数组")
    payload = fetch_from_nrc_records(records, batch_size=args.batch_size, delay_seconds=args.delay)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
