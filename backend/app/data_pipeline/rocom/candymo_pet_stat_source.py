"""抓取 Candymo 的精灵 PVP 采用率统计。

该接口是 Candymo 战斗页面实际使用的后端接口。每个精灵通过一次 POST 请求
返回世界和 PVP 两组统计，模块只保存 PVP 组，适合赛季培养数据的独立更新。
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from .candymo_api_source import API_BASE, candymo_headers

DEFAULT_CATALOG = Path("../data/rocom/raw/candymo_pets_raw.json")
DEFAULT_NRC_DETAILS = Path("../data/rocom/raw/nrc_mediawiki_details_raw.json")
DEFAULT_OUTPUT = Path("../data/rocom/raw/candymo_pvp_stats_raw.json")


def _json_response(response: requests.Response) -> Any:
    response.raise_for_status()
    response.encoding = "utf-8"
    return response.json()


def fetch_pet_pvp_stat(
    pet_base_id: int, *, session: requests.Session | None = None, timeout: float = 30
) -> dict[str, Any]:
    """读取单只精灵的 PVP 统计，并保留接口版本信息。"""
    client = session or requests.Session()
    response = client.post(
        f"{API_BASE}/api/v1/games/rocom/ingame/pet/stat",
        headers={**candymo_headers(), "Content-Type": "application/json"},
        json={"pet_base_id": int(pet_base_id)},
        timeout=timeout,
    )
    payload = _json_response(response)
    data = payload.get("data") if isinstance(payload, dict) else None
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, list) or not records:
        raise ValueError(f"Candymo 未返回精灵统计：{pet_base_id}")
    record = next((item for item in records if item.get("pet_base_id") == pet_base_id), records[0])
    statistics = record.get("statistics") if isinstance(record, dict) else None
    if not isinstance(statistics, list):
        raise ValueError(f"Candymo 统计缺少 statistics：{pet_base_id}")
    pvp = next((item for item in statistics if item.get("team_name") == "pvp"), None)
    if not isinstance(pvp, dict):
        return {
            "pet_base_id": pet_base_id,
            "version": data.get("query", {}).get("version") if isinstance(data, dict) else None,
            "pvp": None,
            "status": "no_pvp_data",
        }
    return {
        "pet_base_id": pet_base_id,
        "version": data.get("query", {}).get("version") if isinstance(data, dict) else None,
        "pvp": {
            "top_talent": pvp.get("top_talent", []),
            "top_nature": pvp.get("top_nature", []),
            "top_blood": pvp.get("top_blood", []),
            "top_skill": pvp.get("top_skill", []),
        },
        "status": "ok",
    }


def _catalog_ids(catalog_path: Path) -> list[int]:
    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    pets = payload.get("pets") if isinstance(payload, dict) else payload
    if not isinstance(pets, list):
        raise ValueError("Candymo 精灵目录不是数组")
    ids = [int(item["id"]) for item in pets if isinstance(item, dict) and item.get("id")]
    return list(dict.fromkeys(ids))


def _nrc_detail_ids(details_path: Path) -> list[int]:
    """读取 674 条 NRC 详情的游戏编号，避免把 Candymo 额外形态混入批次。"""
    payload = json.loads(details_path.read_text(encoding="utf-8"))
    rows = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("NRC 详情缓存不是 records 数组")
    ids: list[int] = []
    for row in rows:
        fields = row.get("fields") if isinstance(row, dict) else None
        value = fields.get("游戏编号") if isinstance(fields, dict) else None
        if value is not None:
            ids.append(int(value))
    if not ids:
        raise ValueError("NRC 详情缓存没有游戏编号")
    return list(dict.fromkeys(ids))


def fetch_all_pvp_stats(
    pet_ids: list[int],
    *,
    workers: int = 4,
    delay_seconds: float = 0.0,
    retries: int = 2,
    progress_callback: Any = None,
) -> dict[str, Any]:
    """受限并发抓取全部精灵 PVP 统计，失败项写入 errors 供续跑。"""
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    total = len(pet_ids)

    def fetch_one(pet_id: int) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                with requests.Session() as session:
                    return fetch_pet_pvp_stat(pet_id, session=session)
            except Exception as exc:  # noqa: BLE001 - 记录单条错误后继续批次
                last_error = exc
                if attempt < retries:
                    time.sleep(min(2**attempt, 5))
        raise RuntimeError(str(last_error))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        futures = {executor.submit(fetch_one, pet_id): pet_id for pet_id in pet_ids}
        for index, future in enumerate(as_completed(futures), start=1):
            pet_id = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 - 输出错误清单
                errors.append({"pet_base_id": pet_id, "error": str(exc)})
            if progress_callback:
                progress_callback({"current": index, "total": total, "pet_base_id": pet_id})
            if delay_seconds > 0:
                time.sleep(delay_seconds)
    results.sort(key=lambda item: item["pet_base_id"])
    errors.sort(key=lambda item: item["pet_base_id"])
    return {
        "source": "api.candymo.com/pet-stat",
        "updated_at": datetime.now(UTC).isoformat(),
        "stats": {"total": total, "success": len(results), "failed": len(errors)},
        "records": results,
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="抓取 Candymo 精灵 PVP 采用率统计")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--nrc-details", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    candymo_headers()  # 批量任务开始前检查配置，避免逐条重试。
    ids = _nrc_detail_ids(args.nrc_details) if args.nrc_details else _catalog_ids(args.catalog)
    if args.limit > 0:
        ids = ids[: args.limit]

    def progress(item: dict[str, Any]) -> None:
        print(
            f"\rCandymo PVP 统计 {item['current']}/{item['total']} 精灵 {item['pet_base_id']}",
            end="",
            flush=True,
        )

    payload = fetch_all_pvp_stats(
        ids,
        workers=args.workers,
        delay_seconds=args.delay,
        retries=args.retries,
        progress_callback=progress,
    )
    print()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
