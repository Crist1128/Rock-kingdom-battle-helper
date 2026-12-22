"""ROCO Wiki 公开 API 数据源。

该接口由 app.candymo.com 前端公开使用，适合批量获取稳定的精灵基础资料、头像、
六维、形态和进化关系。PVP 培养榜单不在此 API 中，仍需单独的培养接口。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

import requests
from dotenv import dotenv_values

API_BASE = "https://api.candymo.com"
DEFAULT_OUTPUT = Path("../data/rocom/raw/candymo_pets_raw.json")


def candymo_headers() -> dict[str, str]:
    """请求时读取本机配置，离线清洗和导入不依赖密钥。"""
    key = os.getenv("CANDYMO_API_KEY")
    if not key:
        config = Path(__file__).resolve().parents[3] / ".env.candymo"
        key = dotenv_values(config, interpolate=False).get("CANDYMO_API_KEY")
    if not key or not key.strip():
        raise ValueError("请设置 CANDYMO_API_KEY 或在 backend/.env.candymo 中配置该项")
    return {"X-API-Key": key.strip(), "Accept": "application/json"}


def _get_json(session: requests.Session, path: str) -> Any:
    response = session.get(
        f"{API_BASE}{path}",
        headers=candymo_headers(),
        timeout=60,
    )
    response.raise_for_status()
    # 部分响应缺少 charset，明确按 JSON 实际编码读取，避免中文名称乱码。
    response.encoding = "utf-8"
    return response.json()


def fetch_candymo_pet_catalog() -> list[dict[str, Any]]:
    """批量读取所有精灵基础资料。"""
    with requests.Session() as session:
        payload = _get_json(session, "/api/v1/pets")
    if not isinstance(payload, list):
        raise ValueError("Candymo 精灵接口响应不是数组")
    return [row for row in payload if isinstance(row, dict)]


def fetch_candymo_static_bundle() -> dict[str, Any]:
    """读取精灵、技能、性格和战斗基础数据，供离线清洗使用。"""
    with requests.Session() as session:
        pets = _get_json(session, "/api/v1/pets")
        skills = _get_json(session, "/api/v1/skills/all")
        personalities = _get_json(session, "/api/v1/combat/personalities")
        petbase = _get_json(session, "/api/v1/combat/petbase")
    return {
        "source": "api.candymo.com",
        "pets": pets,
        "skills": skills,
        "personalities": personalities,
        "petbase": petbase,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="抓取 Candymo 公开精灵静态数据")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    payload = fetch_candymo_static_bundle()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "pets": len(payload["pets"]),
                "skills": len(payload["skills"].get("RocoDataRows", {})),
                "personalities": len(payload["personalities"]),
                "petbase": len(payload["petbase"].get("RocoDataRows", {})),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
