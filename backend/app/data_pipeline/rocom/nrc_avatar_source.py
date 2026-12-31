"""从 BWIKI 精灵列表采集并合并 128×128 精灵头像。"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote as quote_component
from urllib.parse import unquote, urljoin

import requests
from bs4 import BeautifulSoup
from PIL import Image, UnidentifiedImageError

NRC_LIST_URL = "https://wiki.biligame.com/nrc/%E7%B2%BE%E7%81%B5%E5%88%97%E8%A1%A8"
ProgressCallback = Callable[[dict[str, Any]], None]
STAT_FIELDS = {
    "生命": "hp",
    "速度": "spd",
    "物攻": "atk",
    "魔攻": "sp_atk",
    "物防": "def",
    "魔防": "sp_def",
}


def normalize_avatar_identity(value: str) -> str:
    """归一化来源间的空格、括号和常见分隔符。"""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s\u3000（）()［］\[\]·・_—–-]+", "", normalized)


def parse_nrc_avatar_list(html: str | bytes, *, limit: int = 0) -> list[dict[str, Any]]:
    """解析新来源的精灵列表表格，并校验六维与总种族值。"""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table.wikitable.npc-table")
    if table is None:
        raise ValueError("新精灵列表页面缺少 npc-table，未能安全解析")

    header_cells = table.select("tr:first-child > th, tr:first-child > td")
    headers = [cell.get_text(" ", strip=True) for cell in header_cells]
    required = {
        "编号",
        "头像",
        "精灵名称",
        "属性",
        "特性",
        "特性效果",
        "进化阶段",
        "形态",
        "总种族值",
        *STAT_FIELDS,
    }
    missing = sorted(required - set(headers))
    if missing:
        raise ValueError(f"新精灵列表缺少必要字段：{', '.join(missing)}")

    records: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for row_index, row in enumerate(table.select("tr")[1:], start=1):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) != len(headers):
            raise ValueError(f"新精灵列表第 {row_index} 条列数异常，已停止同步")
        values = dict(zip(headers, cells, strict=True))

        def cell_text(cells_by_header: dict[str, Any], field: str) -> str:
            return cells_by_header[field].get_text(" ", strip=True)

        number_text = cell_text(values, "编号")
        name = cell_text(values, "精灵名称")
        anchor = values["精灵名称"].select_one("a[href]")
        href = str(anchor["href"]) if anchor else ""
        if href and not href.startswith("/nrc/"):
            raise ValueError(f"精灵详情链接异常：{name}")
        icon = values["头像"].select_one("img")
        type_node = values["属性"].select_one("[aria-label]")
        type_label = (type_node.get("aria-label", "") if type_node else "").strip()
        if type_label.endswith("系"):
            type_label = type_label[:-1]
        element_types = [part.strip() for part in type_label.split("/") if part.strip()]

        if not number_text.isdigit() or not name or icon is None or not icon.get("src"):
            raise ValueError(f"新精灵列表第 {row_index} 条缺少编号、名称或头像")
        if not element_types:
            raise ValueError(f"新精灵列表第 {row_index} 条缺少属性：{name}")

        stats: dict[str, int] = {}
        for source_name, target_name in STAT_FIELDS.items():
            raw_value = cell_text(values, source_name)
            if not raw_value.isdigit():
                raise ValueError(f"新精灵列表六维无效：{name} 的 {source_name}={raw_value!r}")
            stats[target_name] = int(raw_value)
        total_text = cell_text(values, "总种族值")
        if not total_text.isdigit():
            raise ValueError(f"新精灵列表总种族值无效：{name}={total_text!r}")
        total = int(total_text)
        if sum(stats.values()) != total:
            raise ValueError(
                f"新精灵列表种族值不一致：{name} 六维和={sum(stats.values())}，总值={total}"
            )

        identity = (int(number_text), normalize_avatar_identity(name))
        if identity in seen:
            raise ValueError(f"新精灵列表存在重复身份：{number_text} {name}")
        seen.add(identity)

        records.append(
            {
                "number": int(number_text),
                "name": name,
                "page": unquote(href.removeprefix("/nrc/")) or name,
                "url": urljoin(NRC_LIST_URL, href) if href else "",
                "identity_key": f"nrc:{number_text}:{identity[1]}",
                "avatar_url": icon["src"],
                "element_types": element_types,
                "stats": {**stats, "total": total},
                "ability_name": cell_text(values, "特性"),
                "ability_description": cell_text(values, "特性效果"),
                "stage": cell_text(values, "进化阶段"),
                "form": cell_text(values, "形态"),
                "source_url": NRC_LIST_URL,
            }
        )
        if limit > 0 and len(records) >= limit:
            break
    if not records:
        raise ValueError("新精灵列表没有解析到任何记录")
    return records


def fetch_nrc_avatar_list(
    *,
    limit: int = 0,
    timeout_seconds: float = 30,
) -> list[dict[str, Any]]:
    """读取新头像来源列表，不写入文件或数据库。"""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    response = None
    for attempt in range(3):
        response = requests.get(NRC_LIST_URL, headers=headers, timeout=timeout_seconds)
        if response.status_code != 567:
            break
        if attempt < 2:
            time.sleep(1 + attempt * 2)
    assert response is not None
    if response.status_code == 567:
        # MediaWiki action=render 可返回相同图鉴内容，通常比页面皮肤入口稳定。
        fallback_url = (
            "https://wiki.biligame.com/nrc/index.php?title="
            f"{quote_component('精灵列表')}&action=render"
        )
        response = requests.get(fallback_url, headers=headers, timeout=timeout_seconds)
        if response.status_code == 567:
            api_url = (
                "https://wiki.biligame.com/nrc/api.php?action=parse&page="
                f"{quote_component('精灵列表')}&prop=text&format=json"
            )
            response = requests.get(api_url, headers=headers, timeout=timeout_seconds)
            if response.status_code == 567:
                raise RuntimeError("精灵列表页面、render 和 MediaWiki API 均返回 567")
            response.raise_for_status()
            api_payload = response.json()
            html = api_payload.get("parse", {}).get("text", {}).get("*")
            if not isinstance(html, str) or not html:
                raise ValueError("MediaWiki API 响应缺少解析后的列表 HTML")
            return parse_nrc_avatar_list(html, limit=limit)
    response.raise_for_status()
    # requests 已根据响应头识别为 UTF-8。直接传入 bytes 时 BeautifulSoup
    # 可能被页面内的历史 charset 标记误导，导致中文名称变成替换字符。
    return parse_nrc_avatar_list(response.text, limit=limit)


def download_nrc_avatars(
    records: list[dict[str, Any]],
    *,
    output_dir: str | Path,
    delay_seconds: float = 0.25,
    force: bool = False,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """逐张校验并原子写入 128×128 PNG 头像，支持已下载文件复用。"""
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; RockPVPHelper/1.0)"})
    failed: list[dict[str, str]] = []
    downloaded = 0
    cached = 0

    for index, record in enumerate(records, start=1):
        number = int(record["number"])
        name = str(record["name"])
        token = hashlib.sha1(str(record["identity_key"]).encode("utf-8")).hexdigest()[:8]
        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .") or "elf"
        target = root / f"{number:03d}_{safe_name}_{token}.png"
        try:
            if not force and target.is_file():
                try:
                    with Image.open(target) as image:
                        image.load()
                        valid = image.format == "PNG" and image.size == (128, 128)
                    if valid:
                        cached += 1
                        record["avatar_path"] = target.name
                        _emit_avatar_progress(
                            progress_callback, index, len(records), name, cached, downloaded
                        )
                        continue
                except OSError:
                    pass

            response = session.get(str(record["avatar_url"]), timeout=30)
            if response.status_code == 567:
                raise RuntimeError("头像 CDN 返回 567 安全拦截")
            response.raise_for_status()
            temporary = target.with_suffix(".png.part")
            temporary.write_bytes(response.content)
            try:
                with Image.open(temporary) as image:
                    image.load()
                    if image.format != "PNG" or image.size != (128, 128):
                        raise ValueError(f"头像尺寸/格式异常：{image.format} {image.size}")
            except (UnidentifiedImageError, OSError) as exc:
                raise ValueError("头像内容不是有效 PNG") from exc
            temporary.replace(target)
            downloaded += 1
            record["avatar_path"] = target.name
        except Exception as exc:
            target.with_suffix(".png.part").unlink(missing_ok=True)
            failed.append(
                {"name": name, "url": str(record.get("avatar_url", "")), "error": str(exc)}
            )
        _emit_avatar_progress(progress_callback, index, len(records), name, cached, downloaded)
        if delay_seconds > 0 and index < len(records):
            time.sleep(delay_seconds)

    session.close()
    return {
        "total": len(records),
        "downloaded": downloaded,
        "cached": cached,
        "failed": len(failed),
        "errors": failed[:100],
    }


# 旧站默认形态省略了后缀，其他同编号形态均有独立详情页。
_DEFAULT_PAGES = {
    (235, "香草甜甜"): "香草甜甜（樱桃饰品）",
    (236, "圣代甜甜"): "圣代甜甜（樱桃巧克力口味）",
    (361, "加油蟹"): "加油蟹（两只海葵的样子）",
}


def match_nrc_records(
    sprites: list[dict[str, Any]], records: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按编号和详情页名称一一绑定，拒绝复用、重名或缺失，返回同序匹配和新增项。"""
    by_page = {}
    for record in records:
        page = record.get("page") or record["name"]
        key = (int(record["number"]), normalize_avatar_identity(page))
        if key in by_page:
            raise ValueError(f"精灵详情页身份重复：{page}")
        by_page[key] = record

    matched = []
    for sprite in sprites:
        number = int(sprite["no"])
        name = sprite["name"]
        page = _DEFAULT_PAGES.get((number, name), name)
        record = by_page.pop((number, normalize_avatar_identity(page)), None)
        if not record:
            raise ValueError(f"无法唯一匹配新来源：{number} {name}")
        matched.append(record)
    return matched, list(by_page.values())


def parse_nrc_skills(html: str | bytes) -> list[dict[str, Any]]:
    """读取 NRC 精灵技能卡，负数威力和 999 级均为页面占位值。"""
    soup = BeautifulSoup(html, "html.parser")
    skills = []
    for card in soup.select(".sd-p-skill-card"):
        desc = card.select_one(".sd-p-skill-description")
        icon = card.select_one(".sd-p-skill-icon img")
        power = int(card["data-power"])
        level = int(card["data-level"])
        skills.append(
            {
                "name": card["data-name"],
                "attribute": card["data-type"].removesuffix("系"),
                "category": card["data-category"],
                "cost": int(card["data-energy"]),
                "level": level if level != 999 else None,
                "power": power if power >= 0 else None,
                "description": desc.get_text(" ", strip=True) if desc else "",
                "unlock_method": card["data-source"],
                "skill_icon": icon.get("src") if icon else None,
                "source_format": "nrc_skill_card",
            }
        )
    if not skills:
        raise ValueError("NRC 精灵详情页缺少技能卡")
    return skills


def fetch_nrc_skills(
    records: list[dict[str, Any]], *, delay: float, progress_callback: ProgressCallback
) -> None:
    """读取本批形态的技能池，任何失败都在写库前停止。"""
    with requests.Session() as session:
        for index, record in enumerate(records, 1):
            if index > 1:
                time.sleep(delay)
            response = session.get(record["url"], timeout=30)
            if response.status_code == 567 and record.get("page"):
                response = session.get(
                    "https://wiki.biligame.com/nrc/index.php",
                    params={"title": record["page"], "action": "render"}, timeout=30,
                )
            response.raise_for_status()
            record["skills"] = parse_nrc_skills(response.content)
            progress_callback(
                {
                    "stage": "scrape_nrc_skills",
                    "message": record["name"],
                    "current": index,
                    "total": len(records),
                    "percent": 100 * index / len(records),
                }
            )


def nrc_sprite_entry(record: dict[str, Any]) -> dict[str, Any]:
    """以 NRC 详情页而非列表展示文本生成新增形态的稳定身份。"""
    page = record.get("page") or record["name"]
    form = record.get("form") or ""
    return {
        "no": record["number"],
        "name": page,
        "form": form if form and page.endswith(f"（{form}）") else None,
        "url": record.get("url") or NRC_LIST_URL,
        "dex_is_main_form": "（" not in page,
        "skills": record.get("skills", []),
        "nrc_only": True,
    }


def merge_nrc_avatars_into_sprites(
    sprites: list[dict[str, Any]], records: list[dict[str, Any]]
) -> dict[str, Any]:
    """保留旧站身份和技能，采用 NRC 基础数据，为仅在 NRC 出现的形态创建独立记录。"""
    matched, extra = match_nrc_records(sprites, records)
    sprites.extend(nrc_sprite_entry(record) for record in extra)

    for sprite, record in zip(sprites, matched + extra, strict=True):
        if not sprite.get("skills") and record.get("skills"):
            sprite["skills"] = record["skills"]
        if sprite.get("attributes") != record["element_types"]:
            sprite["type_matchup"] = {}
        sprite.update(
            {
                "sprite_image": f"images/nrc_avatars/{record['avatar_path']}",
                "stats": dict(record["stats"]),
                "attributes": list(record["element_types"]),
                "ability": {
                    "name": record["ability_name"],
                    "description": record["ability_description"],
                },
                "avatar_source": "biligame_nrc_elf_list",
                "avatar_source_url": record["avatar_url"],
                "nrc_identity_key": record["identity_key"],
                "dex_stage": record["stage"],
                "dex_element": " / ".join(record["element_types"]),
                "dex_form_type": record["form"],
                "evolution_chain": [],
            }
        )
    return {
        "matched_existing": len(matched),
        "added_from_nrc_list": len(extra),
        "ambiguous": [],
        "unmatched_old_records": 0,
        "total_sprites": len(sprites),
    }


def _emit_avatar_progress(
    callback: ProgressCallback | None,
    current: int,
    total: int,
    name: str,
    cached: int,
    downloaded: int,
) -> None:
    if callback is None:
        return
    callback(
        {
            "stage": "download_nrc_avatars",
            "message": f"正在更新精灵头像：{name}",
            "current": current,
            "total": total,
            "percent": (current / total * 100) if total else 100,
            "cached": cached,
            "downloaded": downloaded,
        }
    )
