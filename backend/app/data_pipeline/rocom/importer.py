"""
洛克王国 BWIKI 清洗数据导入数据库。

推荐使用方式：

1. 先只清洗并审阅 JSON：
   python -m app.data_pipeline.rocom.cleaner \
     --raw-json ../data/rocom/raw/sprites_raw.json \
     --image-urls-json ../data/rocom/raw/image_urls.json \
     --output-dir ../data/rocom/cleaned

2. 再 dry-run 导入：
   python -m app.data_pipeline.rocom.importer \
     --cleaned-dir ../data/rocom/cleaned

3. 确认后写库：
   python -m app.data_pipeline.rocom.importer \
     --cleaned-dir ../data/rocom/cleaned \
     --commit

默认不提交数据库事务，避免在 MVP 阶段误覆盖人工维护的数据。
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.skill_categories import battle_skill_category
from app.data_pipeline.rocom.cleaner import (
    CleanedDataset,
    clean_from_csv,
    clean_from_raw_sprites,
    write_cleaned_dataset,
)
from app.db.init_db import init_db
from app.db.session import SessionLocal
from app.models.static import (
    ElfDefinition,
    ElfLearnableSkill,
    SkillDefinition,
    TypeEffectivenessRule,
)

BILIGAME_ROCOM_SOURCE = "biligame_rocom_bwiki"

ELF_FIELDS = [
    "elf_name",
    "avatar",
    "element_types_json",
    "base_hp_talent",
    "base_physical_attack_talent",
    "base_physical_defense_talent",
    "base_magic_attack_talent",
    "base_magic_defense_talent",
    "base_speed_talent",
    "common_skill_sets_json",
    "common_natures_json",
    "common_individual_talent_patterns_json",
    "forms_json",
    "recognition_templates_json",
    "source_pet_id",
    "source_name",
    "source_form_name",
    "source_page_key",
    "source_identity_key",
    "data_source",
    "data_version",
]

SKILL_FIELDS = [
    "skill_name",
    "alias_names_json",
    "skill_icon",
    "raw_description",
    "element_type",
    "skill_category",
    "base_power",
    "base_energy_cost",
    "priority_modifier",
    "tags_json",
    "damage_rule_json",
    "hit_rule_json",
    "effect_operations_json",
    "recognition_template_json",
    "data_source",
    "data_version",
]


@dataclass(slots=True)
class ElfUpsertResult:
    """精灵导入结果，保留实际写入的主键以支持来源身份幂等匹配。"""

    status: str
    persisted_elf_id: str | None = None
    warning: str | None = None


def read_json(path: Path) -> Any:
    """读取 JSON 文件。"""
    return json.loads(path.read_text(encoding="utf-8"))


def load_cleaned_dataset(cleaned_dir: str | Path) -> CleanedDataset:
    """从 cleaner 输出目录读取 CleanedDataset。"""
    root = Path(cleaned_dir)
    summary_path = root / "import_summary.json"
    summary = read_json(summary_path) if summary_path.exists() else {"stats": {}, "warnings": []}
    return CleanedDataset(
        elves=read_json(root / "elves.json"),
        skills=read_json(root / "skills.json"),
        elf_skills=read_json(root / "elf_learnable_skills.json"),
        type_effectiveness_rules=read_json(root / "type_effectiveness_rules.json"),
        warnings=summary.get("warnings", []),
        stats=summary.get("stats", {}),
    )


def upsert_elf(db: Session, row: dict[str, Any]) -> ElfUpsertResult:
    """新增或更新 ElfDefinition，返回状态和实际主键。

    兼容历史库中已被战斗、配置或进化链引用的 ``elf_id``：如果新的 cleaned
    数据因为上游 URL 变化生成了不同 ``elf_id``，但 ``source_identity_key`` 或
    旧 forms_json 中的来源身份能唯一命中旧记录，则更新旧记录并保留旧主键。
    """
    elf = _find_existing_elf_for_row(db, row)
    if elf == "identity_conflict":
        return ElfUpsertResult(
            status="skipped_identity_conflict",
            warning=(
                f"精灵来源身份冲突，已跳过：{row.get('elf_id')} "
                f"{row.get('source_identity_key') or row.get('elf_name')}"
            ),
        )
    if _is_incomplete_elf_row(row):
        return ElfUpsertResult(
            status="skipped_incomplete" if elf is not None else "skipped_incomplete_new",
            persisted_elf_id=elf.elf_id if isinstance(elf, ElfDefinition) else None,
        )
    clean_row = {field: row.get(field) for field in ELF_FIELDS}
    if elf is None:
        elf = ElfDefinition(elf_id=row["elf_id"], **clean_row)
        db.add(elf)
        return ElfUpsertResult(status="created", persisted_elf_id=row["elf_id"])
    # 图鉴不提供本地配置推荐或识别模板，空字段不能抹掉独立维护的数据。
    for field in (
        "avatar",
        "common_skill_sets_json",
        "common_natures_json",
        "common_individual_talent_patterns_json",
        "recognition_templates_json",
    ):
        clean_row[field] = _preserved_non_empty_value(
            current_value=getattr(elf, field), incoming_value=clean_row[field]
        )
    for field in ELF_FIELDS:
        setattr(elf, field, clean_row.get(field))
    elf.deleted_at = None
    return ElfUpsertResult(status="updated", persisted_elf_id=elf.elf_id)


def _find_existing_elf_for_row(db: Session, row: dict[str, Any]) -> ElfDefinition | str | None:
    """按主键、来源身份键和旧 forms_json 兜底查找既有精灵。"""
    by_id = db.get(ElfDefinition, row["elf_id"])
    if by_id is not None:
        return by_id

    source_identity_key = row.get("source_identity_key")
    if isinstance(source_identity_key, str) and source_identity_key:
        matches = list(
            db.scalars(
                select(ElfDefinition).where(
                    ElfDefinition.source_identity_key == source_identity_key,
                    or_(
                        ElfDefinition.data_source == BILIGAME_ROCOM_SOURCE,
                        ElfDefinition.elf_id.like("rocom_elf_%"),
                    ),
                )
            ).all()
        )
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return "identity_conflict"

    legacy_matches = _find_legacy_elf_matches_by_forms_json(db, row)
    if len(legacy_matches) == 1:
        return legacy_matches[0]
    if len(legacy_matches) > 1:
        return "identity_conflict"
    return None


def _find_legacy_elf_matches_by_forms_json(
    db: Session,
    row: dict[str, Any],
) -> list[ElfDefinition]:
    """用旧 forms_json 中的 raw_no/form/display_name 唯一识别尚未回填来源键的精灵。"""
    source_pet_id = row.get("source_pet_id")
    if not isinstance(source_pet_id, int) or source_pet_id <= 0:
        return []
    expected_form = _normalize_identity_text(row.get("source_form_name"))
    expected_display_name = _normalize_identity_text(row.get("elf_name"))
    prefix = f"rocom_elf_{source_pet_id:04d}_%"
    candidates = list(
        db.scalars(
            select(ElfDefinition).where(
                ElfDefinition.elf_id.like(prefix),
                ElfDefinition.source_identity_key.is_(None),
                ElfDefinition.deleted_at.is_(None),
            )
        ).all()
    )

    matches: list[ElfDefinition] = []
    for candidate in candidates:
        forms_payload = _safe_json_object(candidate.forms_json)
        if forms_payload.get("raw_no") != source_pet_id:
            continue
        candidate_form = _normalize_identity_text(forms_payload.get("form"))
        candidate_display_name = _normalize_identity_text(
            forms_payload.get("display_name") or candidate.elf_name
        )
        if candidate_form == expected_form and candidate_display_name == expected_display_name:
            matches.append(candidate)
    return matches


def _safe_json_object(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_identity_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _active_rocom_ids_for_source_pet(db: Session, row: dict[str, Any]) -> set[str]:
    """冲突时保护同图鉴编号旧记录，避免全量刷新把可疑记录软删除。"""
    source_pet_id = row.get("source_pet_id")
    if not isinstance(source_pet_id, int) or source_pet_id <= 0:
        return set()
    prefix = f"rocom_elf_{source_pet_id:04d}_%"
    return set(
        db.scalars(
            select(ElfDefinition.elf_id).where(
                ElfDefinition.elf_id.like(prefix),
                ElfDefinition.deleted_at.is_(None),
            )
        )
    )


def _preserved_non_empty_value(
    *,
    current_value: str | None,
    incoming_value: Any,
) -> Any:
    """导入字段为空时保留 DB 里已有的非空值。"""
    if isinstance(incoming_value, str) and incoming_value.strip():
        return incoming_value
    if current_value:
        return current_value
    return incoming_value


def upsert_skill(db: Session, row: dict[str, Any]) -> str:
    """新增或更新 SkillDefinition，返回 created/updated。"""
    skill = db.get(SkillDefinition, row["skill_id"])
    clean_row = {field: row.get(field) for field in SKILL_FIELDS}
    if skill is None:
        skill = SkillDefinition(skill_id=row["skill_id"], **clean_row)
        db.add(skill)
        return "created"
    if skill.data_version == "nrc_s6_20261231":
        # 远程同步和旧 cleaned 都不含已校验的赛季规则。字段冲突走带预览的包更新。
        fields = ("skill_name", "base_power", "base_energy_cost", "element_type",
                  "priority_modifier", "raw_description")
        if (any(getattr(skill, key) != clean_row[key] for key in fields)
                or skill.battle_category != battle_skill_category(
                    clean_row["skill_category"], clean_row["tags_json"],
                )):
            raise ValueError(f"{skill.skill_name} 与 S6 已审资料冲突，请核对差异并用数据包更新")
        skill.deleted_at = None
        return "updated"
    clean_row["effect_operations_json"] = _merged_effect_operations_json(
        current_json=skill.effect_operations_json,
        incoming_json=clean_row.get("effect_operations_json"),
    )
    clean_row["raw_description"] = _preserved_non_empty_value(
        current_value=skill.raw_description,
        incoming_value=clean_row.get("raw_description"),
    )
    for field in SKILL_FIELDS:
        setattr(skill, field, clean_row.get(field))
    skill.deleted_at = None
    return "updated"


def _merged_effect_operations_json(
    *,
    current_json: str | None,
    incoming_json: str | None,
) -> str | None:
    """保留已结构化技能操作，避免 cleaned 基线把人工规则覆盖回 unparsed。"""
    if incoming_json is None and _has_structured_operation_payload(current_json):
        return current_json
    if not _is_unparsed_operation_payload(incoming_json):
        return incoming_json
    if _has_structured_operation_payload(current_json):
        return current_json
    return incoming_json


def _has_structured_operation_payload(value: str | None) -> bool:
    operations = _loads_json_list(value)
    if not operations:
        return False
    return any(
        isinstance(item, dict)
        and (item.get("op_type") or item.get("operation") or item.get("type"))
        for item in operations
    )


def _is_unparsed_operation_payload(value: str | None) -> bool:
    operations = _loads_json_list(value)
    if not operations:
        return False
    return all(
        isinstance(item, dict)
        and item.get("status") == "unparsed"
        and not (item.get("op_type") or item.get("operation") or item.get("type"))
        for item in operations
    )


def _loads_json_list(value: str | None) -> list[Any]:
    if not value:
        return []
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def upsert_elf_skill_link(db: Session, row: dict[str, Any]) -> str:
    """新增或更新 ElfLearnableSkill。"""
    stmt = select(ElfLearnableSkill).where(
        ElfLearnableSkill.elf_id == row["elf_id"],
        ElfLearnableSkill.skill_id == row["skill_id"],
    )
    link = db.scalars(stmt).first()
    source_parts = [row.get("source") or BILIGAME_ROCOM_SOURCE]
    if row.get("learn_level") is not None:
        source_parts.append(f"LV{row['learn_level']}")
    source = ":".join(source_parts)
    if link is None:
        db.add(ElfLearnableSkill(elf_id=row["elf_id"], skill_id=row["skill_id"], source=source))
        return "created"
    link.source = source
    return "updated"


def upsert_type_effectiveness_rule(db: Session, row: dict[str, Any]) -> str:
    """新增或更新 TypeEffectivenessRule。"""
    stmt = select(TypeEffectivenessRule).where(
        TypeEffectivenessRule.attack_element_type == row["attack_element_type"],
        TypeEffectivenessRule.defense_element_type == row["defense_element_type"],
    )
    rule = db.scalars(stmt).first()
    if rule is None:
        db.add(
            TypeEffectivenessRule(
                attack_element_type=row["attack_element_type"],
                defense_element_type=row["defense_element_type"],
                multiplier=float(row["multiplier"]),
                data_version=row.get("data_version"),
            )
        )
        return "created"
    rule.multiplier = float(row["multiplier"])
    rule.data_version = row.get("data_version")
    rule.deleted_at = None
    return "updated"


def import_dataset(
    db: Session,
    dataset: CleanedDataset,
    *,
    refresh_static: bool = False,
) -> dict[str, Any]:
    """导入清洗后的数据，调用方决定 commit/rollback。"""
    summary: dict[str, Any] = {
        "elves_created": 0,
        "elves_updated": 0,
        "elves_skipped_incomplete": 0,
        "elves_skipped_incomplete_new": 0,
        "elves_skipped_identity_conflict": 0,
        "skills_created": 0,
        "skills_updated": 0,
        "elf_skill_links_created": 0,
        "elf_skill_links_updated": 0,
        "elf_skill_links_skipped_incomplete_elf": 0,
        "elf_skill_links_skipped_elf_identity_conflict": 0,
        "type_rules_created": 0,
        "type_rules_updated": 0,
        "stale_elves_soft_deleted": 0,
        "stale_skills_soft_deleted": 0,
        "stale_type_rules_soft_deleted": 0,
        "elf_skill_links_deleted_before_refresh": 0,
        "incomplete_elf_links_preserved": 0,
        "refresh_static": refresh_static,
        "warnings": list(dataset.warnings),
        "source_stats": dataset.stats,
        "elf_identity_conflicts": [],
    }

    if refresh_static:
        summary.update(_refresh_static_before_import(db, dataset))

    elf_id_mapping: dict[str, str] = {}
    identity_conflict_elf_ids: set[str] = set()
    imported_elf_ids: set[str] = set()
    stale_protected_elf_ids: set[str] = set()
    for row in dataset.elves:
        result = upsert_elf(db, row)
        summary[f"elves_{result.status}"] += 1
        if result.persisted_elf_id:
            elf_id_mapping[row["elf_id"]] = result.persisted_elf_id
            imported_elf_ids.add(result.persisted_elf_id)
        if result.status == "skipped_identity_conflict":
            identity_conflict_elf_ids.add(row["elf_id"])
            stale_protected_elf_ids.update(_active_rocom_ids_for_source_pet(db, row))
            if result.warning:
                summary["warnings"].append(result.warning)
                if len(summary["elf_identity_conflicts"]) < 50:
                    summary["elf_identity_conflicts"].append(result.warning)

    for row in dataset.skills:
        result = upsert_skill(db, row)
        summary[f"skills_{result}"] += 1

    # 确保主表 INSERT 先落入会话，再插入外键关联。
    db.flush()

    incomplete_elf_ids = _incomplete_elf_ids(dataset)
    for row in dataset.elf_skills:
        if row["elf_id"] in incomplete_elf_ids:
            summary["elf_skill_links_skipped_incomplete_elf"] += 1
            continue
        if row["elf_id"] in identity_conflict_elf_ids:
            summary["elf_skill_links_skipped_elf_identity_conflict"] += 1
            continue
        link_row = {**row, "elf_id": elf_id_mapping.get(row["elf_id"], row["elf_id"])}
        result = upsert_elf_skill_link(db, link_row)
        summary[f"elf_skill_links_{result}"] += 1

    for row in dataset.type_effectiveness_rules:
        result = upsert_type_effectiveness_rule(db, row)
        summary[f"type_rules_{result}"] += 1

    if refresh_static:
        stale_summary = _mark_stale_static_records(
            db,
            dataset,
            imported_elf_ids=imported_elf_ids | stale_protected_elf_ids,
        )
        for key, value in stale_summary.items():
            summary[key] += value

    return summary


def _refresh_static_before_import(db: Session, dataset: CleanedDataset) -> dict[str, int]:
    """Prepare static tables for a full rocom refresh."""
    incomplete_elf_ids = _incomplete_elf_ids(dataset)
    count_stmt = select(func.count()).select_from(ElfLearnableSkill).where(
        ElfLearnableSkill.source.like(f"{BILIGAME_ROCOM_SOURCE}%")
    )
    if incomplete_elf_ids:
        count_stmt = count_stmt.where(ElfLearnableSkill.elf_id.not_in(incomplete_elf_ids))
    link_count = int(db.scalar(count_stmt) or 0)
    delete_stmt = delete(ElfLearnableSkill).where(
        ElfLearnableSkill.source.like(f"{BILIGAME_ROCOM_SOURCE}%")
    )
    if incomplete_elf_ids:
        delete_stmt = delete_stmt.where(ElfLearnableSkill.elf_id.not_in(incomplete_elf_ids))
    db.execute(delete_stmt)
    return {
        "elf_skill_links_deleted_before_refresh": link_count,
        "incomplete_elf_links_preserved": _count_preserved_links(db, incomplete_elf_ids),
    }


def _is_incomplete_elf_row(row: dict[str, Any]) -> bool:
    """判断 cleaned 精灵是否缺少可用于面板计算的六维种族值。"""
    stat_fields = (
        "base_hp_talent",
        "base_physical_attack_talent",
        "base_physical_defense_talent",
        "base_magic_attack_talent",
        "base_magic_defense_talent",
        "base_speed_talent",
    )
    return any(
        not isinstance(row.get(field), int) or row.get(field, 0) <= 0
        for field in stat_fields
    )


def _incomplete_elf_ids(dataset: CleanedDataset) -> set[str]:
    return {row["elf_id"] for row in dataset.elves if _is_incomplete_elf_row(row)}


def _count_preserved_links(db: Session, elf_ids: set[str]) -> int:
    if not elf_ids:
        return 0
    return int(
        db.scalar(
            select(func.count()).select_from(ElfLearnableSkill).where(
                ElfLearnableSkill.source.like(f"{BILIGAME_ROCOM_SOURCE}%"),
                ElfLearnableSkill.elf_id.in_(elf_ids),
            )
        )
        or 0
    )


def _mark_stale_static_records(
    db: Session,
    dataset: CleanedDataset,
    *,
    imported_elf_ids: set[str] | None = None,
) -> dict[str, int]:
    """Soft-delete rocom static records that disappeared from the refreshed dataset."""
    incoming_elf_ids = imported_elf_ids if imported_elf_ids is not None else {
        row["elf_id"] for row in dataset.elves
    }
    incoming_skill_ids = {row["skill_id"] for row in dataset.skills}
    incoming_type_keys = {
        (row["attack_element_type"], row["defense_element_type"])
        for row in dataset.type_effectiveness_rules
    }

    stale_elf_ids = set(
        db.scalars(
            select(ElfDefinition.elf_id).where(
                ElfDefinition.data_source == BILIGAME_ROCOM_SOURCE,
                ElfDefinition.deleted_at.is_(None),
            )
        )
    ) - incoming_elf_ids
    stale_skill_ids = set(
        db.scalars(
            select(SkillDefinition.skill_id).where(
                SkillDefinition.data_source == BILIGAME_ROCOM_SOURCE,
                SkillDefinition.deleted_at.is_(None),
            )
        )
    ) - incoming_skill_ids
    current_type_keys = {
        (row.attack_element_type, row.defense_element_type)
        for row in db.execute(
            select(
                TypeEffectivenessRule.attack_element_type,
                TypeEffectivenessRule.defense_element_type,
            ).where(TypeEffectivenessRule.deleted_at.is_(None))
        )
    }
    stale_type_keys = current_type_keys - incoming_type_keys

    if stale_elf_ids:
        db.execute(
            update(ElfDefinition)
            .where(ElfDefinition.elf_id.in_(stale_elf_ids))
            .values(deleted_at=func.now())
        )
    if stale_skill_ids:
        db.execute(
            update(SkillDefinition)
            .where(SkillDefinition.skill_id.in_(stale_skill_ids))
            .values(deleted_at=func.now())
        )
    for attack, defense in stale_type_keys:
        db.execute(
            update(TypeEffectivenessRule)
            .where(
                TypeEffectivenessRule.attack_element_type == attack,
                TypeEffectivenessRule.defense_element_type == defense,
            )
            .values(deleted_at=func.now())
        )

    return {
        "stale_elves_soft_deleted": len(stale_elf_ids),
        "stale_skills_soft_deleted": len(stale_skill_ids),
        "stale_type_rules_soft_deleted": len(stale_type_keys),
    }


def dataset_from_args(args: argparse.Namespace) -> CleanedDataset:
    """根据 CLI 参数读取或生成 CleanedDataset。"""
    if args.cleaned_dir:
        return load_cleaned_dataset(args.cleaned_dir)
    if args.raw_json:
        raw_sprites = read_json(Path(args.raw_json))
        raw_skill_rows = read_json(Path(args.skills_raw_json)) if args.skills_raw_json else []
        image_url_rows = read_json(Path(args.image_urls_json)) if args.image_urls_json else []
        dataset = clean_from_raw_sprites(
            raw_sprites,
            raw_skill_rows=raw_skill_rows,
            image_url_rows=image_url_rows,
            lineups_csv=args.lineups_csv,
            data_version=args.data_version,
            image_mode=args.image_mode,
        )
    else:
        dataset = clean_from_csv(
            sprites_csv=args.sprites_csv,
            skills_csv=args.skills_csv,
            urls_csv=args.urls_csv,
            lineups_csv=args.lineups_csv,
            data_version=args.data_version,
            image_mode=args.image_mode,
        )
    if args.write_cleaned_dir:
        write_cleaned_dataset(dataset, args.write_cleaned_dir)
    return dataset


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数。"""
    parser = argparse.ArgumentParser(description="导入洛克王国 BWIKI 清洗数据到后端 SQLite 数据库")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--cleaned-dir", help="cleaner 输出目录，包含 elves.json/skills.json 等")
    source.add_argument("--raw-json", help="直接从 sprites_raw.json 清洗并导入，推荐入口")
    source.add_argument("--sprites-csv", help="历史兼容：直接从 sprites.csv 清洗并导入")
    parser.add_argument("--skills-raw-json", help="raw-json 模式下的 skills_raw.json")
    parser.add_argument("--image-urls-json", help="raw-json 模式下的 image_urls.json")
    parser.add_argument("--skills-csv", help="历史兼容：直接清洗模式下的 skills.csv")
    parser.add_argument("--urls-csv", help="历史兼容：直接清洗模式下的 urls.csv")
    parser.add_argument("--lineups-csv", help="直接清洗模式下的 lineups.csv")
    parser.add_argument("--write-cleaned-dir", help="直接清洗模式下同时输出清洗 JSON，便于审阅")
    parser.add_argument("--data-version", help="写入 data_version，如 rocom_bwiki_20260516")
    parser.add_argument(
        "--image-mode",
        choices=["remote", "local"],
        default="remote",
        help="图片引用使用远程 URL 还是本地路径；MVP 推荐 remote",
    )
    parser.add_argument("--skip-init-db", action="store_true", help="跳过 init_db()")
    parser.add_argument(
        "--commit", action="store_true", help="实际提交数据库事务；默认 dry-run 并 rollback"
    )
    parser.add_argument(
        "--refresh-static",
        action="store_true",
        help="全量刷新 rocom 静态数据：重建 BWIKI 技能关系并软删除缺失静态项",
    )
    return parser


def main() -> None:
    """CLI 入口。"""
    parser = build_parser()
    args = parser.parse_args()

    if not args.skip_init_db:
        init_db()

    dataset = dataset_from_args(args)
    db = SessionLocal()
    try:
        summary = import_dataset(
            db,
            dataset,
            refresh_static=args.refresh_static,
        )
        if args.commit:
            db.commit()
            summary["transaction"] = "committed"
        else:
            db.rollback()
            summary["transaction"] = "rolled_back_dry_run"
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
