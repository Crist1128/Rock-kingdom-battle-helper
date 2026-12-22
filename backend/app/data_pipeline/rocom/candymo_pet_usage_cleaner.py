"""清洗 Candymo 赛季培养统计，并映射到现有精灵身份。

Candymo 的 PVP 榜单属于会随赛季变化的数据，因此与稳定的精灵六维、头像和技能池
分开保存。本模块只读取已经抓取的 raw JSON，输出可审阅的 cleaned JSON，不直接写库。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.config import BACKEND_DIR
from app.core.evolution import EVOLUTION_SOURCE
from app.db.init_db import init_db
from app.db.session import SessionLocal
from app.models.static import ElfDefinition, SkillDefinition

DEFAULT_PVP = BACKEND_DIR.parent / "data" / "rocom" / "raw" / "candymo_pvp_stats_raw.json"
DEFAULT_CATALOG = BACKEND_DIR.parent / "data" / "rocom" / "raw" / "candymo_pets_raw.json"
DEFAULT_DETAILS = BACKEND_DIR.parent / "data" / "rocom" / "raw" / "nrc_mediawiki_details_raw.json"
DEFAULT_NATURES = (
    BACKEND_DIR.parent / "data" / "rocom" / "cleaned_nrc_pet_usage" / "nature_definitions.json"
)
DEFAULT_OUTPUT = BACKEND_DIR.parent / "data" / "rocom" / "cleaned_candymo_pet_usage"
SOURCE = EVOLUTION_SOURCE

STAT_KEYS = {
    1: "hp",
    2: "physical_attack",
    3: "magic_attack",
    4: "physical_defense",
    5: "magic_defense",
    6: "speed",
}


def identity(value: Any) -> str:
    """统一名称中的空白、括号和常见分隔符。"""
    return re.sub(
        r"[\s\u3000（）()［］\[\]·・_—–-]+", "", unicodedata.normalize("NFKC", str(value or ""))
    ).casefold()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _short_hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]


def _local_elf_maps(db: Any) -> tuple[dict[str, ElfDefinition], dict[str, list[ElfDefinition]]]:
    elves = list(db.scalars(select(ElfDefinition).where(ElfDefinition.deleted_at.is_(None))))
    by_identity: dict[str, ElfDefinition] = {}
    for elf in elves:
        if elf.source_identity_key:
            by_identity[str(elf.source_identity_key)] = elf
        # 头像管线早于 source_identity_key 回填，历史库中 NRC 身份保存在 forms_json。
        if elf.forms_json:
            try:
                forms = json.loads(elf.forms_json)
            except json.JSONDecodeError:
                forms = {}
            avatar_source = forms.get("avatar_source") if isinstance(forms, dict) else None
            nrc_key = avatar_source.get("identity_key") if isinstance(avatar_source, dict) else None
            if nrc_key:
                by_identity[str(nrc_key)] = elf
    by_name: dict[str, list[ElfDefinition]] = defaultdict(list)
    for elf in elves:
        by_name[identity(elf.elf_name)].append(elf)
    return by_identity, by_name


def _local_skill_map(
    db: Any,
) -> tuple[dict[str, SkillDefinition], dict[str, list[SkillDefinition]]]:
    skills = list(db.scalars(select(SkillDefinition).where(SkillDefinition.deleted_at.is_(None))))
    by_name: dict[str, list[SkillDefinition]] = defaultdict(list)
    for skill in skills:
        by_name[identity(skill.skill_name)].append(skill)
    by_id = {skill.skill_id: skill for skill in skills}
    return by_id, by_name


def _extract_game_id(details: dict[str, Any]) -> int | None:
    fields = details.get("fields") if isinstance(details.get("fields"), dict) else {}
    for key, value in fields.items():
        if "游戏编号" in str(key):
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return None
    return None


def _extract_chain_key(details: dict[str, Any]) -> str | None:
    fields = details.get("fields") if isinstance(details.get("fields"), dict) else {}
    for key, value in fields.items():
        if "进化链" in str(key) and str(value).strip():
            return str(value).strip()
    return None


def _extract_stage(details: dict[str, Any]) -> int:
    fields = details.get("fields") if isinstance(details.get("fields"), dict) else {}
    for key, value in fields.items():
        if "进化阶段" in str(key):
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                break
    return 0


def _extract_nrc_record(details: dict[str, Any]) -> dict[str, Any]:
    rows = details.get("nrc_records") if isinstance(details.get("nrc_records"), list) else []
    return rows[0] if rows and isinstance(rows[0], dict) else {}


def _build_identity_maps(
    details_payload: dict[str, Any],
    by_identity: dict[str, ElfDefinition],
) -> tuple[dict[int, ElfDefinition], dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """将 Candymo 游戏编号绑定到数据库既有 elf_id，拒绝重名或缺失。"""
    by_game_id: dict[int, ElfDefinition] = {}
    details_by_game_id: dict[int, dict[str, Any]] = {}
    warnings: list[dict[str, Any]] = []
    rows = (
        details_payload.get("records")
        if isinstance(details_payload.get("records"), list)
        else []
    )
    for details in rows:
        if not isinstance(details, dict):
            continue
        game_id = _extract_game_id(details)
        nrc = _extract_nrc_record(details)
        key = str(nrc.get("identity_key") or "")
        if game_id is None or not key:
            warnings.append({"type": "missing_nrc_identity", "game_id": game_id, "key": key})
            continue
        elf = by_identity.get(key)
        if elf is None:
            warnings.append(
                {
                    "type": "missing_elf_identity",
                    "game_id": game_id,
                    "identity_key": key,
                    "name": nrc.get("name"),
                }
            )
            continue
        if game_id in by_game_id and by_game_id[game_id].elf_id != elf.elf_id:
            warnings.append(
                {
                    "type": "duplicate_game_id",
                    "game_id": game_id,
                    "elf_ids": [by_game_id[game_id].elf_id, elf.elf_id],
                }
            )
            continue
        by_game_id[game_id] = elf
        details_by_game_id[game_id] = details
    return by_game_id, details_by_game_id, warnings


def _catalog_skill_maps(catalog: dict[str, Any]) -> dict[int, str]:
    rows = catalog.get("skills", {}).get("RocoDataRows", {})
    result: dict[int, str] = {}
    if isinstance(rows, dict):
        for key, value in rows.items():
            if not isinstance(value, dict):
                continue
            try:
                skill_id = int(value.get("id", key))
            except (TypeError, ValueError):
                continue
            name = str(value.get("name") or "").strip()
            if name:
                result[skill_id] = name
    return result


def _top_entries(
    values: Any,
    count: int | None,
    *,
    name_resolver: Any = None,
) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        return []
    output: list[dict[str, Any]] = []
    selected = values if count is None else values[:count]
    for rank, value in enumerate(selected, start=1):
        if not isinstance(value, dict):
            continue
        item = dict(value)
        if name_resolver is not None:
            resolved = name_resolver(item)
            if resolved:
                item["name"] = resolved
        if not str(item.get("name") or "").strip():
            continue
        item["rank"] = rank
        output.append(item)
    return output


def _build_evolution_chains(
    details_by_game_id: dict[int, dict[str, Any]],
    catalog_by_id: dict[int, dict[str, Any]],
    elf_by_game_id: dict[int, ElfDefinition],
    data_version: str,
) -> list[dict[str, Any]]:
    grouped: dict[str, list[tuple[int, int, dict[str, Any]]]] = defaultdict(list)
    for game_id, details in details_by_game_id.items():
        chain_key = _extract_chain_key(details)
        if not chain_key or game_id not in elf_by_game_id:
            continue
        grouped[chain_key].append((_extract_stage(details), game_id, details))

    output: list[dict[str, Any]] = []
    for source_chain_key, members in grouped.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda item: (item[0] or 999, item[1]))
        chain_id = f"candymo_evolution_{_short_hash(source_chain_key)}"
        stages: list[dict[str, Any]] = []
        for stage, game_id, details in members:
            elf = elf_by_game_id[game_id]
            pet = catalog_by_id.get(game_id, {})
            parent_game_id = pet.get("evolves_from_id")
            parent = elf_by_game_id.get(int(parent_game_id)) if parent_game_id else None
            nrc = _extract_nrc_record(details)
            form_name = pet.get("form")
            if form_name in (None, "", "default"):
                form_name = nrc.get("form")
            stages.append(
                {
                    "elf_id": elf.elf_id,
                    "stage_index": stage or len(stages) + 1,
                    "stage_name": elf.elf_name,
                    "form_name": form_name,
                    "evolves_from_elf_id": parent.elf_id if parent else None,
                    "condition": {
                        "source": "candymo_api_and_nrc_mediawiki",
                        "source_chain_key": source_chain_key,
                        "game_id": game_id,
                    },
                }
            )
        output.append(
            {
                "chain_id": chain_id,
                "chain_key": f"candymo:{source_chain_key}",
                "chain_name": stages[0]["stage_name"],
                "source": SOURCE,
                "data_version": data_version,
                "stages": stages,
            }
        )
    return output


def _nature_rows(
    catalog: dict[str, Any],
    supplied_path: Path | None,
) -> list[dict[str, Any]]:
    if supplied_path and supplied_path.exists():
        rows = read_json(supplied_path)
        if isinstance(rows, list) and len(rows) == 30:
            return rows
    labels = {
        "hp": "生命",
        "phy_atk": "物攻",
        "phy_def": "物防",
        "mag_atk": "魔攻",
        "mag_def": "魔防",
        "spd": "速度",
    }
    rows: list[dict[str, Any]] = []
    for item in catalog.get("personalities", []):
        if not isinstance(item, dict):
            continue
        localized = item.get("localized") if isinstance(item.get("localized"), dict) else {}
        name = str(localized.get("zh") or item.get("name") or "").strip()
        positive = next(
            (key for key in labels if float(item.get(f"{key}_mod_pct", 0) or 0) > 0),
            None,
        )
        negative = next(
            (key for key in labels if float(item.get(f"{key}_mod_pct", 0) or 0) < 0),
            None,
        )
        if name and positive and negative:
            rows.append(
                {
                    "nature_name": name,
                    "positive_stat_name": labels[positive],
                    "negative_stat_name": labels[negative],
                }
            )
    return rows


def clean_candymo_usage(
    pvp_payload: dict[str, Any],
    catalog: dict[str, Any],
    details_payload: dict[str, Any],
    *,
    db: Any,
    nature_path: Path | None = DEFAULT_NATURES,
) -> dict[str, Any]:
    """清洗 Candymo PVP 数据，输出所有成功抓取的游戏编号。"""
    by_identity, by_name = _local_elf_maps(db)
    _, skills_by_name = _local_skill_map(db)
    elf_by_game_id, details_by_game_id, mapping_warnings = _build_identity_maps(
        details_payload, by_identity
    )
    catalog_rows = catalog.get("pets") if isinstance(catalog.get("pets"), list) else []
    catalog_by_id = {
        int(item["id"]): item
        for item in catalog_rows
        if isinstance(item, dict) and str(item.get("id") or "").isdigit()
    }
    skill_names = _catalog_skill_maps(catalog)
    pvp_rows = pvp_payload.get("records") if isinstance(pvp_payload.get("records"), list) else []
    pvp_by_id = {
        int(item["pet_base_id"]): item
        for item in pvp_rows
        if isinstance(item, dict) and str(item.get("pet_base_id") or "").isdigit()
    }
    warnings: list[dict[str, Any]] = list(mapping_warnings)
    elves: list[dict[str, Any]] = []
    missing_pvp: list[int] = []
    missing_skills: list[dict[str, Any]] = []
    missing_natures: list[dict[str, Any]] = []

    for game_id in sorted(elf_by_game_id):
        elf = elf_by_game_id[game_id]
        raw = pvp_by_id.get(game_id, {})
        pvp = raw.get("pvp") if isinstance(raw.get("pvp"), dict) else None
        has_pvp = bool(
            pvp
            and raw.get("status", "ok") == "ok"
            and any(
                pvp.get(field)
                for field in ("top_skill", "top_nature", "top_blood", "top_talent")
            )
        )
        if not has_pvp:
            missing_pvp.append(game_id)
        if not isinstance(pvp, dict):
            pvp = {}

        def resolve_skill(item: dict[str, Any]) -> str:
            try:
                candymo_id = int(item.get("id"))
            except (TypeError, ValueError):
                return ""
            return skill_names.get(candymo_id, "")

        # 原榜按采用率降序。通用配招仍取总榜前四，攻击榜继续向后找，不能先截断。
        raw_skills = _top_entries(pvp.get("top_skill"), None, name_resolver=resolve_skill)
        skills: list[dict[str, Any]] = []
        attack_skills: list[dict[str, Any]] = []
        seen_attacks: set[str] = set()
        for item in raw_skills:
            name = str(item.get("name") or "").strip()
            matches = skills_by_name.get(identity(name), [])
            if len(matches) != 1:
                missing_skills.append(
                    {
                        "elf_id": elf.elf_id,
                        "game_id": game_id,
                        "name": name,
                        "matches": len(matches),
                    }
                )
                continue
            skill = matches[0]
            entry = {
                "name": name,
                "skill_id": skill.skill_id,
                "candymo_skill_id": item.get("id"),
                "rank": item["rank"],
                "percent": item.get("percent"),
            }
            if item["rank"] <= 4:
                skills.append(entry)
            if (
                skill.skill_category in {"physical", "magic"}
                and skill.skill_id not in seen_attacks
                and item.get("percent") != 0
            ):
                seen_attacks.add(skill.skill_id)
                attack_skills.append({**entry, "rank": len(attack_skills) + 1})
                if len(attack_skills) == 4:
                    break

        natures = _top_entries(pvp.get("top_nature"), 3)
        for item in natures:
            if not str(item.get("name") or "").strip():
                missing_natures.append({"elf_id": elf.elf_id, "game_id": game_id})
            item["default"] = item.get("rank") == 1

        talents = []
        for item in _top_entries(pvp.get("top_talent"), 3):
            try:
                stat_key = STAT_KEYS[int(item.get("id"))]
            except (KeyError, TypeError, ValueError):
                warnings.append({"type": "unknown_talent_id", "game_id": game_id, "item": item})
                continue
            talents.append({**item, "stat_key": stat_key, "value": 10})

        bloodlines = _top_entries(pvp.get("top_blood"), 3)
        nrc = _extract_nrc_record(details_by_game_id[game_id])
        elves.append(
            {
                "elf_id": elf.elf_id,
                "game_id": game_id,
                "name": elf.elf_name,
                "page": nrc.get("page"),
                "source_identity_key": nrc.get("identity_key"),
                "has_pvp_data": has_pvp,
                "skills": skills,
                "attack_skills": attack_skills,
                "natures": natures,
                "bloodlines": bloodlines,
                "talents": talents,
                "updated_at": pvp_payload.get("updated_at"),
            }
        )

    data_version = datetime.now(UTC).strftime("candymo_pet_usage_%Y%m%d")
    evolution_chains = _build_evolution_chains(
        details_by_game_id, catalog_by_id, elf_by_game_id, data_version
    )
    stats = {
        "source_total": int(pvp_payload.get("stats", {}).get("total", len(pvp_rows))),
        "source_success": int(pvp_payload.get("stats", {}).get("success", len(pvp_rows))),
        "source_failed": int(pvp_payload.get("stats", {}).get("failed", 0)),
        "mapped_elves": len(elves),
        "pvp_available": len(elves) - len(missing_pvp),
        "pvp_missing": len(missing_pvp),
        "skill_entries": sum(len(item["skills"]) for item in elves),
        "attack_skill_entries": sum(len(item["attack_skills"]) for item in elves),
        "full_attack_presets": sum(len(item["attack_skills"]) == 4 for item in elves),
        "missing_skills": len(missing_skills),
        "missing_natures": len(missing_natures),
        "evolution_chains": len(evolution_chains),
        "evolution_stages": sum(len(item["stages"]) for item in evolution_chains),
        "mapping_warnings": len(mapping_warnings),
    }
    return {
        "source": SOURCE,
        "data_version": data_version,
        "elves": elves,
        "evolution_chains": evolution_chains,
        "nature_definitions": _nature_rows(catalog, nature_path),
        "missing_pvp_game_ids": missing_pvp,
        "missing_skills": missing_skills,
        "missing_natures": missing_natures,
        "warnings": warnings,
        "stats": stats,
    }


def write_cleaned(cleaned: dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "elf_usage_presets.json").write_text(
        json.dumps(cleaned["elves"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "evolution_chains.json").write_text(
        json.dumps(cleaned["evolution_chains"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "nature_definitions.json").write_text(
        json.dumps(cleaned["nature_definitions"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "mapping_warnings.json").write_text(
        json.dumps(
            {
                "warnings": cleaned["warnings"],
                "missing_pvp_game_ids": cleaned["missing_pvp_game_ids"],
                "missing_skills": cleaned["missing_skills"],
                "missing_natures": cleaned["missing_natures"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (output_dir / "import_summary.json").write_text(
        json.dumps(
                {
                    "source": cleaned["source"],
                    "data_version": cleaned["data_version"],
                    "stats": cleaned["stats"],
                    "warnings": cleaned["warnings"],
                },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="清洗 Candymo PVP 培养数据并生成导入包")
    parser.add_argument("--pvp", type=Path, default=DEFAULT_PVP)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--details", type=Path, default=DEFAULT_DETAILS)
    parser.add_argument("--nature-definitions", type=Path, default=DEFAULT_NATURES)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    init_db()
    with SessionLocal() as db:
        cleaned = clean_candymo_usage(
            read_json(args.pvp),
            read_json(args.catalog),
            read_json(args.details),
            db=db,
            nature_path=args.nature_definitions,
        )
    write_cleaned(cleaned, args.output_dir)
    print(json.dumps(cleaned["stats"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
