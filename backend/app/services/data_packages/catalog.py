"""公共数据按字段拆分。仅这里显式声明的列允许进出公共包。"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, overload

from app.core.evolution import EVOLUTION_SOURCE

Row = dict[str, Any]
Dataset = dict[str, list[Row]]
SEASON = "common_skill_sets_json common_natures_json common_individual_talent_patterns_json"
RULES = "damage_rule_json hit_rule_json effect_operations_json"


@dataclass(frozen=True)
class Part:
    module: str
    table: str
    key: str
    fields: str
    update_only: bool = False

    @property
    def columns(self) -> list[str]:
        return (self.key + " " + self.fields).split()

    @property
    def timestamped(self) -> bool:
        return self.table not in {"elf_evolution_stage", "elf_learnable_skill"}


PARTS = {
    "elves": Part(
        "elves",
        "elf_definition",
        "elf_id",
        "elf_name avatar element_types_json base_hp_talent base_physical_attack_talent "
        "base_physical_defense_talent base_magic_attack_talent base_magic_defense_talent "
        "base_speed_talent forms_json data_source data_version source_pet_id source_name "
        "source_form_name source_page_key source_identity_key",
    ),
    "skills": Part(
        "skills",
        "skill_definition",
        "skill_id",
        "skill_name alias_names_json skill_icon element_type skill_category base_power "
        "base_energy_cost priority_modifier tags_json data_source data_version raw_description",
    ),
    "learnsets": Part("learnsets", "elf_learnable_skill", "elf_id skill_id", "source"),
    "natures": Part(
        "basis",
        "nature_definition",
        "nature_id",
        "nature_name positive_stat positive_multiplier negative_stat "
        "negative_multiplier neutral_multiplier",
    ),
    "types": Part(
        "basis",
        "type_effectiveness_rule",
        "attack_element_type defense_element_type",
        "multiplier data_version",
    ),
    "effects": Part(
        "rules",
        "effect_definition",
        "effect_id",
        "effect_name icon category polarity display_group display_priority "
        "owner_scope target_scope "
        "attach_target_type is_visible_icon is_recognizable_by_icon recognition_alias_json "
        "default_layers max_layers stack_rule refresh_rule duration_type default_duration_turns "
        "default_duration_uses clear_on_switch clear_by_abnormal_cleanse clear_by_stat_clear "
        "clear_by_mark_clear clear_by_weather_replace clear_by_skill_specific can_be_transferred "
        "can_be_converted can_be_inherited can_be_stolen can_be_doubled "
        "conflict_group conflict_policy "
        "formula_hooks_json stat_modifier_json damage_modifier_json skill_modifier_json "
        "action_modifier_json resource_modifier_json special_rule_id developer_notes data_version",
    ),
    "skill_rules": Part("rules", "skill_definition", "skill_id", RULES, True),
    "chains": Part(
        "evolution",
        "elf_evolution_chain",
        "chain_id",
        "chain_key chain_name source data_version notes",
    ),
    "stages": Part(
        "evolution",
        "elf_evolution_stage",
        "chain_id elf_id",
        "stage_index stage_name form_name evolves_from_elf_id condition_json "
        "source_stage_json data_version",
    ),
    "season": Part("season", "elf_definition", "elf_id", SEASON, True),
}
MODULES = {
    "elves": "精灵图鉴",
    "skills": "技能图鉴",
    "learnsets": "可学习技能",
    "basis": "性格与克制",
    "rules": "状态与技能规则",
    "evolution": "新版进化链",
    "season": "PVP 培养预设",
    "assets": "图片资源",
    "recognition": "识屏模板",
}
DEPENDENCIES = {
    "learnsets": ["elves", "skills"],
    "rules": ["skills"],
    "evolution": ["elves"],
    "season": ["elves", "skills", "basis"],
}


@overload
def read_catalog(db: sqlite3.Connection, *, counts_only: Literal[False] = False) -> Dataset: ...


@overload
def read_catalog(db: sqlite3.Connection, *, counts_only: Literal[True]) -> dict[str, int]: ...


def read_catalog(db: sqlite3.Connection, *, counts_only: bool = False) -> Dataset | dict[str, int]:
    """以有效定义为准。进化父级允许跨链引用，旧 seed 不参与导出。"""
    result = {}
    for name, spec in PARTS.items():
        where = "deleted_at IS NULL" if spec.timestamped else "1"
        args = ()
        if name in {"skills", "skill_rules"}:
            where += " AND skill_id NOT GLOB 'core_wish_*'"
        if name == "effects":
            where += " AND effect_id != 'effect_photosynthesis'"
        if name == "chains":
            where += " AND source=?"
            args = (EVOLUTION_SOURCE,)
        if name == "stages":
            where += (
                " AND chain_id IN (SELECT chain_id FROM elf_evolution_chain"
                " WHERE deleted_at IS NULL AND source=?)"
            )
            args = (EVOLUTION_SOURCE,)
        if name == "season":
            where += " AND (" + " OR ".join(f"{k} IS NOT NULL" for k in SEASON.split()) + ")"
        if name == "learnsets":
            where += (
                " AND elf_id IN (SELECT elf_id FROM elf_definition WHERE deleted_at IS NULL)"
                " AND skill_id IN (SELECT skill_id FROM skill_definition WHERE deleted_at IS NULL)"
            )
        sql = (
            f"SELECT {','.join(spec.columns)} FROM {spec.table} WHERE {where}"
            f" ORDER BY {','.join(spec.key.split())}"
        )
        if counts_only:
            sql = f"SELECT COUNT(*) FROM {spec.table} WHERE {where}"
            result[name] = db.execute(sql, args).fetchone()[0]
        else:
            result[name] = [dict(row) for row in db.execute(sql, args)]
    return result


def check_catalog(db: sqlite3.Connection, data: Dataset) -> None:
    for name, rows in data.items():
        _index(name, rows)
        _check_rows(db, name, rows)
    validate_catalog(data)


def _index(name: str, rows: list[Row]) -> dict[tuple, Row]:
    part = PARTS[name]
    fields = set(part.columns)
    keys = part.key.split()
    index = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != fields:
            raise ValueError(f"{name} 字段不匹配，需使用同版本数据包")
        key = tuple(row[k] for k in keys)
        if not all(isinstance(k, str) and k.strip() for k in key) or key in index:
            raise ValueError(f"{name} 记录 ID 为空或重复：{key}")
        index[key] = row
    return index


def _check_rows(db: sqlite3.Connection, name: str, rows: list[Row]) -> None:
    spec = PARTS[name]
    schema = {r[1]: (r[2], r[3]) for r in db.execute(f"PRAGMA table_info({spec.table})")}
    for row in rows:
        for field, value in row.items():
            kind, required = schema[field]
            if value is None and not required:
                continue
            if kind in ("INTEGER", "BOOLEAN"):
                valid = type(value) is int and -(2**63) <= value < 2**63
                if kind == "BOOLEAN":
                    valid = valid and value in (0, 1)
            elif kind in ("REAL", "FLOAT"):
                valid = type(value) in (int, float) and math.isfinite(value)
            else:
                valid = isinstance(value, str)
            if not valid:
                raise ValueError(f"{name}.{field} 数据类型错误")
            if field.endswith("_json"):
                try:
                    parsed = json.loads(value)
                except ValueError as exc:
                    raise ValueError(f"{name}.{field} JSON 格式错误") from exc
                if field == "element_types_json" and (
                    not isinstance(parsed, list)
                    or not parsed
                    or not all(isinstance(x, str) and x.strip() for x in parsed)
                ):
                    raise ValueError("精灵系别应为非空字符串列表")
        if name == "chains" and row["source"] != EVOLUTION_SOURCE:
            raise ValueError("只允许新版 Candymo 进化链")
        if name == "elves" and min(row[k] for k in row if k.startswith("base_")) < 0:
            raise ValueError("精灵种族值不能为负数")


def validate_catalog(data: Dataset) -> None:
    """校验有效外键及 SQLite 无法覆盖的培养 JSON 引用。"""
    elves = {r["elf_id"] for r in data["elves"]}
    skills = {r["skill_id"]: r for r in data["skills"]}
    natures = {r["nature_id"] for r in data["natures"]}
    chains = {r["chain_id"] for r in data["chains"]}
    for row in data["learnsets"]:
        if row["elf_id"] not in elves or row["skill_id"] not in skills:
            raise ValueError(f"技能池引用不存在：{row['elf_id']} / {row['skill_id']}")
    for row in data["skill_rules"]:
        if row["skill_id"] not in skills:
            raise ValueError(f"规则缺少对应技能：{row['skill_id']}")
    for row in data["stages"]:
        parent = row["evolves_from_elf_id"]
        if (
            row["chain_id"] not in chains
            or row["elf_id"] not in elves
            or (parent and parent not in elves)
        ):
            raise ValueError(f"进化阶段引用无效：{row['elf_id']}")
    if chains - {r["chain_id"] for r in data["stages"]}:
        raise ValueError("进化链缺少阶段")
    for row in data["season"]:
        elf = row["elf_id"]
        if elf not in elves:
            raise ValueError(f"预设缺少精灵：{elf}")
        sets, choices, profile = [json.loads(row[k] or "null") for k in SEASON.split()]
        for item in sets or []:
            if isinstance(item, dict) and any(i not in skills for i in item.get("skill_ids", [])):
                raise ValueError(f"{elf} 预设包含未知技能")
        for item in choices or []:
            if (
                isinstance(item, dict)
                and item.get("nature_id")
                and item["nature_id"] not in natures
            ):
                raise ValueError(f"{elf} 预设包含未知性格")
        if isinstance(profile, dict):
            for field in ("recommended_skills", "recommended_attack_skills"):
                for skill in profile.get(field, []):
                    ref = skill.get("skill_id")
                    if ref not in skills:
                        raise ValueError(f"{elf} 热门技能不存在：{ref}")
                    if field == "recommended_attack_skills" and skills[ref][
                        "skill_category"
                    ] not in ("physical", "magic"):
                        raise ValueError(f"{elf} 攻击榜包含非攻击技能：{ref}")


def difference(old: dict, new: dict, removed: set) -> dict[str, int]:
    same = sum(old[k] == new[k] for k in new.keys() & old.keys())
    return {
        "added": len(new.keys() - old.keys()),
        "updated": len(new.keys() & old.keys()) - same,
        "unchanged": same,
        "removed": len(removed),
    }


def _write(db: sqlite3.Connection, part: Part, rows: list[Row]) -> None:
    if not rows:
        return
    keys = part.key.split()
    if part.update_only:
        assignments = ",".join(f"{x}=:{x}" for x in part.fields.split())
        sql = (
            f"UPDATE {part.table} SET {assignments},updated_at=CURRENT_TIMESTAMP"
            f" WHERE {keys[0]}=:{keys[0]} AND deleted_at IS NULL"
        )
    else:
        columns = part.columns
        if part.timestamped:
            columns += ["created_at", "updated_at", "deleted_at"]
            now = datetime.now(UTC).replace(tzinfo=None).isoformat(" ")
            rows = [dict(r, created_at=now, updated_at=now, deleted_at=None) for r in rows]
        assignments = ",".join(
            f"{k}=excluded.{k}" for k in columns if k not in keys and k != "created_at"
        )
        sql = (
            f"INSERT INTO {part.table} ({','.join(columns)}) "
            f"VALUES ({','.join(':' + x for x in columns)}) "
            f"ON CONFLICT ({','.join(keys)}) DO UPDATE SET {assignments}"
        )
    db.executemany(sql, rows)


def apply_catalog(
    db: sqlite3.Connection, current: Dataset, parts: Dataset, *, replace_season: bool = False
) -> dict:
    """按字段归属合并，精灵和技能不删记录。技能池按精灵刷新，进化链按新版来源刷新。"""
    diff = {}
    merged = current.copy()
    changes = {}
    removed = {}
    for name, rows in parts.items():
        old = _index(name, current[name])
        new = _index(name, rows)
        _check_rows(db, name, rows)
        drop = set()
        if name == "chains":
            other = db.execute(
                "SELECT chain_id FROM elf_evolution_chain WHERE source IS NOT ?",
                (EVOLUTION_SOURCE,),
            )
            if any((row[0],) in new for row in other):
                raise ValueError("新版进化链 ID 与其它来源冲突")
        if name in ("stages", "chains"):
            if not new:
                raise ValueError("不能用空包清除进化链")
            drop = old.keys() - new.keys()
        if name == "season" and replace_season:
            if not new:
                raise ValueError("空培养包不能用于完整替换")
            drop = old.keys() - new.keys()
        if name == "learnsets":
            owners = {key[0] for key in new}
            drop = {k for k in old.keys() - new.keys() if k[0] in owners}
        if name == "elves":
            identities = {
                r["source_identity_key"]: r["elf_id"]
                for r in current[name]
                if r["source_identity_key"]
            }
            for key, row in new.items():
                identity = row["source_identity_key"]
                previous = old.get(key, {}).get("source_identity_key")
                if identity and (
                    (previous and previous != identity)
                    or identities.setdefault(identity, key[0]) != key[0]
                ):
                    raise ValueError(f"精灵来源身份与本机 ID 冲突：{key[0]}")
        changes[name] = [v for k, v in new.items() if old.get(k) != v]
        removed[name] = drop
        diff[name] = difference(old, new, drop)
        merged[name] = [v for k, v in (old | new).items() if k not in drop]
    validate_catalog(merged)
    if removed.get("season"):
        clear = ", ".join(f"{column}=NULL" for column in SEASON.split())
        db.executemany(
            f"UPDATE elf_definition SET {clear}, updated_at=CURRENT_TIMESTAMP "
            "WHERE elf_id=? AND deleted_at IS NULL",
            removed["season"],
        )
    for name in ("stages", "chains", "learnsets"):
        part = PARTS[name]
        where = " AND ".join(f"{k}=?" for k in part.key.split())
        if removed.get(name):
            if name == "chains":
                db.executemany(
                    f"UPDATE elf_evolution_chain SET deleted_at=CURRENT_TIMESTAMP WHERE {where}",
                    removed[name],
                )
            else:
                db.executemany(f"DELETE FROM {part.table} WHERE {where}", removed[name])
    for name, part in PARTS.items():
        if name in changes:
            _write(db, part, changes[name])
    return diff
