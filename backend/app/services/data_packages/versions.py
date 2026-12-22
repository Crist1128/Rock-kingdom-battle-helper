"""按模块登记安装来源，比较可排序版本并提供可读的更新明细。"""

import json
import re
import sqlite3
from datetime import UTC, datetime

from app.core.evolution import EVOLUTION_SOURCE
from app.services.data_packages.catalog import PARTS, SEASON, Dataset

TABLE = "package_module_version"
LABELS = {
    "base_hp_talent": "生命",
    "base_physical_attack_talent": "物攻",
    "base_physical_defense_talent": "物防",
    "base_magic_attack_talent": "魔攻",
    "base_magic_defense_talent": "魔防",
    "base_speed_talent": "速度",
    "base_power": "威力",
    "base_energy_cost": "能耗",
    "priority_modifier": "优先级",
    "element_type": "系别",
    "element_types_json": "系别",
    "skill_category": "类别",
    "elf_name": "精灵名",
    "skill_name": "技能名",
    "raw_description": "描述",
    "multiplier": "克制倍率",
    "damage_rule_json": "伤害规则",
    "hit_rule_json": "连击规则",
    "effect_operations_json": "状态操作",
    "common_skill_sets_json": "常用技能",
    "common_natures_json": "热门性格",
    "common_individual_talent_patterns_json": "天分、血脉及攻击榜",
    "avatar": "头像",
    "skill_icon": "技能图标",
    "data_version": "来源版本",
}


def installed(db: sqlite3.Connection) -> dict:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)
    ).fetchone():
        return {}
    return {r["module"]: dict(r) for r in db.execute(f"SELECT * FROM {TABLE}")}


def local_labels(db: sqlite3.Connection) -> dict:
    """旧库只展示可核实的行内版本，不冒充导入记录。"""
    labels = {}
    for name in ("elves", "skills", "types", "effects", "chains"):
        part = PARTS[name]
        where = "deleted_at IS NULL AND data_version IS NOT NULL"
        if name == "chains":
            where += " AND source=:source"
        if name == "skills":
            where += " AND skill_id!='core_skill_focus_energy'"
        values = [
            r[0]
            for r in db.execute(
                f"SELECT DISTINCT data_version FROM {part.table} WHERE {where}",
                {"source": EVOLUTION_SOURCE} if name == "chains" else {},
            )
            if r[0]
        ]
        if values:
            labels[part.module] = values[0] if len(values) == 1 else f"{len(values)} 个来源版本"
    versions = set()
    for row in db.execute(
        "SELECT common_individual_talent_patterns_json FROM elf_definition "
        "WHERE deleted_at IS NULL AND common_individual_talent_patterns_json IS NOT NULL"
    ):
        try:
            info = json.loads(row[0])
            if isinstance(info, dict) and info.get("data_version"):
                versions.add(str(info["data_version"]))
        except ValueError:
            continue
    if versions:
        labels["season"] = next(iter(versions)) if len(versions) == 1 else "多个来源版本"
    return labels


def _older(old: str, new: str) -> bool:
    # 不在任意标签间做字典序比较，如 S10 与 S2、v2 与日期。
    def parse(value: str):
        match = re.fullmatch(r"([a-zA-Z_-]*)([0-9]+(?:[._-][0-9]+)*)", value.strip())
        if not match:
            return None
        numbers = re.split(r"[._-]", match[2])
        return match[1].lower(), len(numbers[0]) == 8, tuple(map(int, numbers))

    a, b = parse(old), parse(new)
    return bool(a and b and a[:2] == b[:2] and b[2] < a[2])


def plan_versions(previous: dict, manifest: dict, modules: list[str], replace_season: bool) -> dict:
    planned = {}
    for module in modules:
        old = previous.get(module, {})
        strategy = (
            "replace"
            if module == "evolution" or (module == "season" and replace_season)
            else "merge"
        )
        if old.get("package_id") == manifest["package_id"] and old.get("strategy") == strategy:
            planned[module] = old
            continue
        planned[module] = dict(
            module=module,
            strategy=strategy,
            installed_at=datetime.now(UTC).isoformat(),
            **{
                k: manifest[k] for k in ("package_id", "package_version", "season_id", "created_at")
            },
        )
    return planned


def version_changes(previous: dict, planned: dict, modules: list[str]) -> list[dict]:
    changes = []
    for module in modules:
        old, new = previous.get(module), planned.get(module)
        if old == new:
            continue
        older = bool(
            old
            and new
            and (
                _older(old["package_version"], new["package_version"])
                or _older(old["season_id"], new["season_id"])
                or datetime.fromisoformat(new["created_at"])
                < datetime.fromisoformat(old["created_at"])
            )
        )
        changes.append({"module": module, "before": old, "after": new, "older": older})
    return changes


def record_versions(db: sqlite3.Connection, planned: dict) -> None:
    db.executemany(
        f"INSERT OR REPLACE INTO {TABLE} "
        "(module,package_id,package_version,season_id,created_at,installed_at,strategy) "
        "VALUES (:module,:package_id,:package_version,:season_id,"
        ":created_at,:installed_at,:strategy)",
        planned.values(),
    )


def active_battles(db: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in db.execute(
            "SELECT battle_id,battle_name,phase,turn_number FROM battle WHERE deleted_at IS NULL "
            "AND phase IN ('preparation','battle') ORDER BY updated_at DESC"
        )
    ]


def _short(value: object) -> str:
    return "—" if value is None else str(value)[:90]


def _display(value: object) -> str:
    if isinstance(value, list):
        return "、".join(_display(item) for item in value) or "—"
    if isinstance(value, dict):
        if "stat_key" in value:
            key = value["stat_key"]
            return LABELS.get(f"base_{key}_talent", str(key)) + str(value.get("value", ""))
        if "value" in value:
            return _display(value["value"])
        return str(value.get("name") or value.get("skill_id") or value)
    return _short(value)


def change_details(
    before: Dataset, after: Dataset, parts: Dataset
) -> tuple[list[dict], list[dict]]:
    """列出具体数值变化，限制响应大小。完整替换的移除名单单独返回，不截断。"""
    labels = {r["elf_id"]: r["elf_name"] for r in after["elves"]}
    skills = {r["skill_id"]: r["skill_name"] for r in after["skills"]}
    details = []
    removed = []
    for name in (
        "season",
        "elves",
        "skills",
        "skill_rules",
        "effects",
        "types",
        "natures",
        "chains",
        "stages",
        "learnsets",
    ):
        if name not in parts:
            continue
        spec = PARTS[name]
        keys = spec.key.split()
        old = {tuple(r[k] for k in keys): r for r in before[name]}
        new = {tuple(r[k] for k in keys): r for r in after[name]}
        if name == "season":
            removed = [
                {"elf_id": k[0], "elf_name": labels.get(k[0], k[0])}
                for k in sorted(old.keys() - new.keys())
            ]
        for key in sorted(new.keys() | old.keys()):
            row = new.get(key) or old[key]
            prev = old.get(key)
            if key in new and prev == row:
                continue
            title = (
                labels.get(key[0])
                or skills.get(key[0])
                or row.get("effect_name")
                or row.get("nature_name")
                or row.get("chain_name")
                or " / ".join(key)
            )
            if key not in new or prev is None:
                if name in ("elves", "skills", "season", "effects", "natures", "chains"):
                    details.append(
                        dict(
                            module=spec.module,
                            name=title,
                            field="新增" if prev is None else "移除",
                            before="已有" if prev else "—",
                            after="已有" if key in new else "—",
                        )
                    )
                continue
            for field in spec.fields.split():
                if row[field] == prev[field]:
                    continue
                if field == SEASON.split()[-1]:
                    left, right = [json.loads(r[field] or "{}") for r in (prev, row)]
                    if isinstance(left, dict) and isinstance(right, dict):
                        for k, label in [
                            ("recommended_attack_skills", "热门攻击"),
                            ("recommended_bloodlines", "血脉"),
                            ("recommended_talents", "天分"),
                        ]:
                            if left.get(k) == right.get(k):
                                continue
                            values = [_display(v.get(k)) for v in (left, right)]
                            if values[0] == values[1]:
                                continue
                            details.append(
                                dict(
                                    module=spec.module,
                                    name=title,
                                    field=label,
                                    before=_short(values[0]),
                                    after=_short(values[1]),
                                )
                            )
                        continue
                values = [prev[field], row[field]]
                if field in SEASON.split()[:2] or field == "element_types_json":
                    values = [_display(json.loads(value or "null")) for value in values]
                    if values[0] == values[1]:
                        continue
                details.append(
                    dict(
                        module=spec.module,
                        name=title,
                        field=LABELS.get(field, field),
                        before=_short(values[0]),
                        after=_short(values[1]),
                    )
                )
    details.sort(
        key=lambda d: (
            d["field"] == "来源版本",
            d["field"] in ("新增", "移除"),
            d["module"] not in ("elves", "skills"),
        )
    )
    return details[:200], removed
