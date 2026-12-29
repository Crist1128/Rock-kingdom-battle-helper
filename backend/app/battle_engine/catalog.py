"""开发用赛季版本库。只校验和封存候选版本，绝不激活或覆盖战斗中的规则。"""

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.battle_engine.compiler import Program, compile_rules
from app.battle_engine.weather_rules import bundled_effects
from app.services.data_packages.archive import digest, encode
from app.services.data_packages.database import connect


def available_bundled_effects(db: sqlite3.Connection) -> list[dict]:
    """只对缺失 ID 提供内置定义，不覆盖现有数据或复活已删除项。"""
    rows = bundled_effects()
    keys = {r[0] for r in db.execute("SELECT effect_id FROM effect_definition")}
    return [row for row in rows if row["effect_id"] not in keys]


def check_references(db: sqlite3.Connection, program: Program) -> list[str]:
    """按稳定 ID 检查有效定义，避免改名、软删除或同名异形态误绑。"""
    skills = dict(
        db.execute("SELECT skill_id,skill_name FROM skill_definition WHERE deleted_at IS NULL")
    )
    traits = {
        key: (json.loads(forms or "{}").get("ability") or {}).get("name")
        for key, forms in db.execute(
            "SELECT elf_id,forms_json FROM elf_definition WHERE deleted_at IS NULL"
        )
    }
    effects = dict(
        db.execute("SELECT effect_id,owner_scope FROM effect_definition WHERE deleted_at IS NULL")
    )
    for row in available_bundled_effects(db):
        effects[row["effect_id"]] = row["owner_scope"]
    errors = []
    for d in program.rules.definitions:
        if d.kind == "skill" and skills.get(d.id) != d.name:
            errors.append(f"{d.id} 缺少技能或名称不符 {d.name}")
        for elf in d.elf_ids:
            if elf not in traits or traits[elf] != d.name:
                errors.append(f"{elf} 未找到对应形态或特性 {d.name}")
    for item in program.branches:
        if item.branch.operation == "response_evolution":
            for form_id in item.mechanism.target_forms.values():
                if form_id not in traits:
                    errors.append(f"{item.definition.id} 引用了不存在或已删除的变身形态 {form_id}")
        for skill_id in item.mechanism.skill_ids():
            if skill_id not in skills:
                errors.append(f"{item.definition.id} 引用了不存在或已删除的技能 {skill_id}")
        gate = item.mechanism.requires
        if gate and gate.subject:
            valid = skills if gate.kind == "skill_used" else effects
            if gate.subject not in valid:
                errors.append(f"{item.definition.id} 计数条件引用不存在 {gate.subject}")
        for eid, scope in item.mechanism.references(item.branch.target):
            if effects.get(eid) != scope:
                errors.append(f"{item.definition.id} 缺少对应归属的状态 {eid} ({scope})")
    return errors


def version_file(directory: Path, season: str, version: str) -> Path:
    return directory / (digest(encode([season, version])) + ".json")


def stored_version_file(directory: Path, season: str, version: str, fingerprint: str) -> Path:
    """优先使用标准版本路径。兼容只保留了内容指纹文件名的封存包。"""
    path = version_file(directory, season, version)
    if path.exists() or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        return path
    return directory / f"{fingerprint}.json"


def _stage_target(directory: Path, season: str, version: str) -> Path:
    """旧指纹文件也占用版本号，禁止同版本异内容另写一个标准文件。"""
    target = version_file(directory, season, version)
    if not target.exists():
        for path in directory.glob("*.json"):
            if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
                continue
            try:
                raw = path.read_bytes()
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and (data.get("season"), data.get("version")) == (
                season, version,
            ):
                if compile_rules(raw).fingerprint == path.stem:
                    return path
    return target


def load_version(directory: Path, season: str, version: str, fingerprint: str) -> Program:
    """重放必须指定旧摘要。不使用当前默认版本兜底。"""
    path = stored_version_file(directory, season, version, fingerprint)
    program = compile_rules(path.read_bytes())
    if (program.rules.season, program.rules.version, program.fingerprint) != (
        season,
        version,
        fingerprint,
    ):
        raise ValueError("规则版本或内容不符，禁止重放")
    return program


def stage(raw: bytes, db_path: Path, directory: Path, *, commit: bool = False) -> dict:
    """默认 dry-run。校验通过后显式封存，重复输入幂等，同版本异内容拒绝写入。"""
    program = compile_rules(raw)
    rules = program.rules
    with closing(connect(db_path)) as db:
        db.execute("BEGIN")
        errors = check_references(db, program)
    target = _stage_target(directory, rules.season, rules.version)
    created = False
    if not errors and commit and not target.exists():
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory) as tmp:
            staging = Path(tmp) / "rules.json"
            staging.write_bytes(encode(rules.payload()))
            try:
                os.link(staging, target)
                created = True
            except FileExistsError:
                pass
    exists = target.exists()
    if exists:
        try:
            load_version(directory, rules.season, rules.version, program.fingerprint)
        except (ValueError, FileNotFoundError) as exc:
            raise ValueError(
                f"{rules.season}/{rules.version} 已存在，版本或内容不符，请使用新版本号"
            ) from exc
    return {
        "season": rules.season,
        "version": rules.version,
        "package_id": rules.package_id,
        "engine_min_version": rules.engine_min_version,
        "required_capabilities": [
            {"id": item.id, "revision": item.revision} for item in rules.required_capabilities
        ],
        "test_vectors": len(rules.test_vectors),
        "fingerprint": program.fingerprint,
        "dry_run": not commit,
        "definitions": len(rules.definitions),
        "branches": len(program.branches),
        "bindings": sum(len(d.elf_ids) for d in rules.definitions),
        "pending": sum(len(d.pending) for d in rules.definitions),
        "created": created,
        "already_staged": exists and not created,
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--commit", action="store_true", help="仅封存候选规则文件")
    args = parser.parse_args()
    try:
        report = stage(
            args.source.read_bytes(),
            args.database,
            args.database.parent / "rule-candidates",
            commit=args.commit,
        )
    except (ValueError, OSError, sqlite3.Error) as exc:
        report = {"errors": [str(exc)]}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
