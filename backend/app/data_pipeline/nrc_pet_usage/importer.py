"""赛季培养预设和进化链导入器。

默认兼容历史 NRC cleaned 包，也支持 Candymo cleaned 包。具体来源由 cleaned
目录的 ``import_summary.json`` 中的 ``source`` 字段决定。
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR
from app.data_pipeline.evolution_chains.importer import import_evolution_chains
from app.db.init_db import init_db
from app.db.session import SessionLocal
from app.models.static import ElfDefinition, NatureDefinition, SkillDefinition
from app.utils.json import dumps_json, loads_json

DEFAULT_CLEANED = BACKEND_DIR.parent / "data" / "rocom" / "cleaned_nrc_pet_usage"
SOURCE = "biligame_nrc_pet_usage_v2"


def identity(value: str) -> str:
    """统一精灵名称中的空白及括号格式。"""
    return re.sub(
        r"[\s\u3000（）()［］\[\]·・_—–-]+", "", unicodedata.normalize("NFKC", value)
    ).casefold()


def import_attack_skills(
    db: Session, elves: list[dict[str, Any]], *, source: str, commit: bool = False
) -> dict[str, Any]:
    """从同批次 cleaned 包补录攻击榜，保留通用配招、其他培养字段和进化链。"""
    active = {
        elf.elf_id: elf
        for elf in db.scalars(select(ElfDefinition).where(ElfDefinition.deleted_at.is_(None)))
    }
    attack_ids = set(db.scalars(select(SkillDefinition.skill_id).where(
        SkillDefinition.deleted_at.is_(None),
        SkillDefinition.skill_category.in_(("physical", "magic")),
    )))
    errors = []
    updates = []
    skipped = 0
    for row in elves:
        if row.get("has_pvp_data") is False:
            skipped += 1
            continue
        elf = active.get(row.get("elf_id"))
        payload = loads_json(elf.common_individual_talent_patterns_json) if elf else None
        attacks = row.get("attack_skills")
        if (
            not isinstance(payload, dict)
            or payload.get("source") != source
            or payload.get("updated_at") != row.get("updated_at")
            or payload.get("recommended_skills") != row.get("skills")
        ):
            errors.append({"elf_id": row.get("elf_id"), "reason": "原培养榜单不匹配"})
            continue
        if (
            not isinstance(attacks, list)
            or len(attacks) > 4
            or any(not isinstance(item, dict) or item.get("skill_id") not in attack_ids
                   for item in attacks)
            or len({item["skill_id"] for item in attacks}) != len(attacks)
        ):
            errors.append({"elf_id": row.get("elf_id"), "reason": "攻击技能榜无效"})
            continue
        if payload.get("recommended_attack_skills") != attacks:
            payload["recommended_attack_skills"] = attacks
            updates.append((elf, dumps_json(payload)))
    for elf, value in updates:
        elf.common_individual_talent_patterns_json = value
    if commit and not errors:
        db.commit()
    else:
        db.rollback()
    return {
        "source": source,
        "updated": len(updates),
        "no_pvp_data": skipped,
        "unchanged": len(elves) - len(updates) - skipped - len(errors),
        "errors": errors,
        "transaction": "committed" if commit and not errors else "rolled_back",
    }


def import_pet_usage(
    db: Session,
    elves: list[dict[str, Any]],
    chains: list[dict[str, Any]],
    *,
    data_version: str,
    nature_definitions: list[dict[str, Any]] | None = None,
    commit: bool = False,
    source: str = SOURCE,
) -> dict[str, Any]:
    """按稳定 elf_id 优先导入预设，按来源刷新进化链，默认 dry-run 回滚。"""
    active = list(db.scalars(select(ElfDefinition).where(ElfDefinition.deleted_at.is_(None))))
    by_name: dict[str, list[ElfDefinition]] = {}
    for elf in active:
        by_name.setdefault(identity(elf.elf_name), []).append(elf)
    nature_stat_keys = {
        "生命": "hp",
        "物攻": "physical_attack",
        "物防": "physical_defense",
        "魔攻": "magic_attack",
        "魔防": "magic_defense",
        "速度": "speed",
    }
    all_natures = list(db.scalars(select(NatureDefinition)))
    nature_by_pair = {
        (nature.positive_stat, nature.negative_stat): nature for nature in all_natures
    }
    natures: dict[str, NatureDefinition] = {}
    for row in nature_definitions or []:
        positive = nature_stat_keys.get(str(row.get("positive_stat_name") or ""))
        negative = nature_stat_keys.get(str(row.get("negative_stat_name") or ""))
        target = nature_by_pair.get((positive, negative)) if positive and negative else None
        if target is None:
            raise ValueError(
                f"正式性格无法匹配属性修正：{row.get('nature_name')} {positive}/{negative}"
            )
        target.nature_name = str(row["nature_name"])
        target.deleted_at = None
        natures[target.nature_name] = target
    if len(natures) != 30:
        raise ValueError(f"需导入 30 条正式性格定义，当前成功匹配 {len(natures)} 条")
    summary: dict[str, Any] = {
        "source": source,
        "data_version": data_version,
        "commit": commit,
        "nature_definitions_updated": len(natures),
        "matched": 0,
        "updated": 0,
        "ambiguous": [],
        "missing_elf": [],
        "missing_nature": [],
        "skill_presets": 0,
        "no_pvp_data": 0,
        "evolution": {},
    }
    matched: dict[str, ElfDefinition] = {}
    for row in elves:
        # 没有 PVP 样本的精灵不使用空榜单覆盖已有赛季预设。
        if row.get("has_pvp_data") is False:
            summary["no_pvp_data"] += 1
            continue
        name = str(row.get("name") or "").strip()
        page_name = str(row.get("page") or name).strip()
        target_elf_id = str(row.get("elf_id") or "").strip()
        target = db.get(ElfDefinition, target_elf_id) if target_elf_id else None
        candidates = [target] if target is not None else (
            by_name.get(identity(page_name), []) or by_name.get(identity(name), [])
        )
        if len(candidates) != 1:
            (summary["missing_elf"] if not candidates else summary["ambiguous"]).append(
                {"name": name, "page": page_name, "matches": [item.elf_id for item in candidates]}
            )
            continue
        elf = candidates[0]
        matched[elf.elf_id] = elf
        nature_rows = []
        for item in row.get("natures", []):
            nature_name = str(item.get("name") or "").strip()
            nature = natures.get(nature_name)
            if nature is None:
                summary["missing_nature"].append({"elf": name, "nature": nature_name})
                continue
            nature_rows.append(
                {
                    "value": nature_name,
                    "nature_id": nature.nature_id,
                    "positive_stat": nature.positive_stat,
                    "negative_stat": nature.negative_stat,
                    "rank": item.get("rank"),
                    "count": item.get("percent"),
                    "default": bool(item.get("default")),
                    "source": source,
                }
            )
        skills = [
            {
                "name": item.get("name"),
                "skill_id": item.get("skill_id"),
                "candymo_skill_id": item.get("candymo_skill_id"),
                "rank": item.get("rank"),
                "percent": item.get("percent"),
            }
            for item in row.get("skills", [])
        ]
        talent_stats = [
            item.get("stat_key") for item in row.get("talents", []) if item.get("stat_key")
        ]
        skill_preset = {
            "name": "NRC PVP 推荐",
            "value": [item["name"] for item in skills],
            "skill_ids": [item["skill_id"] for item in skills if item.get("skill_id")],
            "rank": 1,
            "source": source,
        }
        elf.common_skill_sets_json = (
            dumps_json([skill_preset]) if skills else elf.common_skill_sets_json
        )
        elf.common_natures_json = (
            dumps_json(nature_rows) if nature_rows else elf.common_natures_json
        )
        existing = loads_json(elf.common_individual_talent_patterns_json, {}) or {}
        existing = existing if isinstance(existing, dict) else {}
        # 旧包没有独立攻击榜，不能沿用其他赛季的推荐。
        if "attack_skills" in row:
            existing["recommended_attack_skills"] = row["attack_skills"]
        else:
            existing.pop("recommended_attack_skills", None)
        existing.update(
            {
                "talent_patterns": [
                    {
                        "value": talent_stats,
                        "labels": [item.get("name") for item in row.get("talents", [])],
                        "rank": 1,
                        "source": source,
                    }
                ],
                "bloodlines": [
                    {
                        "value": item.get("name"),
                        "rank": item.get("rank"),
                        "count": item.get("percent"),
                        "source": source,
                    }
                    for item in row.get("bloodlines", [])
                ],
                "recommended_bloodlines": [item.get("name") for item in row.get("bloodlines", [])],
                "recommended_skills": skills,
                "recommended_talents": [
                    {
                        "stat_key": item.get("stat_key"),
                        "value": 10,
                        "rank": item.get("rank"),
                        "percent": item.get("percent"),
                    }
                    for item in row.get("talents", [])
                ],
                "source": source,
                "data_version": data_version,
                "updated_at": row.get("updated_at"),
            }
        )
        elf.common_individual_talent_patterns_json = dumps_json(existing)
        elf.data_version = elf.data_version or data_version
        summary["matched"] += 1
        summary["updated"] += 1
        summary["skill_presets"] += bool(skills)

    # 构造已有模型导入器接受的数据结构，只使用成功匹配过的阶段。
    elf_by_name = {identity(elf.elf_name): elf for elf in active}
    evolution_rows: list[dict[str, Any]] = []
    for chain in chains:
        stages: list[dict[str, Any]] = []
        for stage in chain.get("stages", []):
            stage_elf_id = str(stage.get("elf_id") or "").strip()
            target = db.get(ElfDefinition, stage_elf_id) if stage_elf_id else None
            if target is None:
                target = elf_by_name.get(identity(str(stage.get("stage_name") or "")))
            if target is None:
                summary.setdefault("unmatched_evolution_stages", []).append(
                    {"chain": chain.get("chain_name"), "stage": stage.get("stage_name")}
                )
                continue
            previous = stage.get("evolves_from_elf_id") or (
                stages[-1]["elf_id"] if stages else None
            )
            stages.append(
                {
                    "elf_id": target.elf_id,
                    "stage_index": stage.get("stage_index", len(stages) + 1),
                    "stage_name": stage.get("stage_name"),
                    "form_name": stage.get("form_name"),
                    "evolves_from_elf_id": previous,
                    "condition": stage.get("condition")
                    if isinstance(stage.get("condition"), dict)
                    else {"text": stage.get("condition"), "source_url": stage.get("url")},
                }
            )
        if len(stages) > 1:
            evolution_rows.append(
                {
                    "chain_id": re.sub(r"[^a-zA-Z0-9_-]+", "_", str(chain.get("chain_key"))),
                    "chain_key": chain.get("chain_key"),
                    "chain_name": chain.get("chain_name"),
                    "source": source,
                    "data_version": data_version,
                    "stages": stages,
                }
            )
    summary["evolution"] = import_evolution_chains(
        db, evolution_rows, source=source, refresh_source=True
    )
    if commit:
        db.commit()
        summary["transaction"] = "committed"
    else:
        db.rollback()
        summary["transaction"] = "rolled_back_dry_run"
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="导入赛季培养预设和进化链")
    parser.add_argument("--cleaned-dir", type=Path, default=DEFAULT_CLEANED)
    parser.add_argument("--attack-skills-only", action="store_true", help="只补录同批次攻击榜")
    parser.add_argument("--commit", action="store_true", help="写入数据库，默认 dry-run")
    args = parser.parse_args()
    elves = json.loads((args.cleaned_dir / "elf_usage_presets.json").read_text(encoding="utf-8"))
    chains = json.loads((args.cleaned_dir / "evolution_chains.json").read_text(encoding="utf-8"))
    nature_definitions = json.loads(
        (args.cleaned_dir / "nature_definitions.json").read_text(encoding="utf-8")
    )
    summary_path = args.cleaned_dir / "import_summary.json"
    metadata = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    source_stats = metadata.get("stats", {})
    source_failed = int(source_stats.get("source_failed", 0))
    source_total = int(source_stats.get("source_total", len(elves)))
    source_success = int(source_stats.get("source_success", len(elves)))
    mapping_warnings = int(source_stats.get("mapping_warnings", 0))
    missing_skills = int(source_stats.get("missing_skills", 0))
    missing_natures = int(source_stats.get("missing_natures", 0))
    mapped_elves = int(source_stats.get("mapped_elves", len(elves)))
    if args.commit and (
        source_failed > 0
        or source_success < source_total
        or mapped_elves < source_total
        or mapping_warnings > 0
        or missing_skills > 0
        or missing_natures > 0
    ):
        raise SystemExit(
            "拒绝提交不完整或存在映射问题的培养数据："
            f"列表 {source_total} 条，成功 {source_success} 条，失败 {source_failed} 条，"
            f"映射 {mapped_elves} 条，映射警告 {mapping_warnings} 条，"
            f"技能缺失 {missing_skills} 条，性格缺失 {missing_natures} 条。"
            "请先修复 warnings 并重新生成 cleaned 数据，再执行 --commit。"
        )
    init_db()
    with SessionLocal() as db:
        if args.attack_skills_only:
            summary = import_attack_skills(
                db, elves, source=str(metadata.get("source") or SOURCE), commit=args.commit
            )
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            if summary["errors"]:
                raise SystemExit(1)
            return
        summary = import_pet_usage(
            db,
            elves,
            chains,
            data_version=metadata.get("data_version", "nrc_pet_usage"),
            nature_definitions=nature_definitions,
            commit=args.commit,
            source=str(metadata.get("source") or SOURCE),
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
