"""只读快照和个人库恢复。仅复制数据，不执行备份中的建表语句。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from app.services.data_packages.catalog import difference


def connect(path: Path, mode: str = "ro") -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def revision(db: sqlite3.Connection) -> str:
    rows = db.execute("SELECT version_num FROM alembic_version").fetchall()
    if len(rows) != 1:
        raise ValueError("请先完成数据库迁移")
    return rows[0][0]


def compatible(current: str, incoming: str) -> bool:
    # 后续版本只追加本地私有字段，可将较旧备份按缺失字段补空恢复。
    predecessors = {
        "0014_lineup_order": {
            "0010_elf_source_identity", "0011_package_versions", "0012_self_build_source",
            "0013_resonance",
        },
        "0013_resonance": {
            "0010_elf_source_identity", "0011_package_versions", "0012_self_build_source",
        },
        "0011_package_versions": {"0010_elf_source_identity"},
        "0012_self_build_source": {"0010_elf_source_identity", "0011_package_versions"},
    }
    return current == incoming or incoming in predecessors.get(current, set())


def check(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("SQLite 完整性检查失败")
    broken = db.execute("PRAGMA foreign_key_check").fetchone()
    if broken:
        raise ValueError(f"存在失效引用：{broken[0]} → {broken[2]}")


def snapshot(path: Path, target: Path) -> None:
    # SQLite 在线备份会纳入已提交的 WAL 数据，避免直接复制正在使用的数据库。
    with closing(connect(path)) as source, closing(sqlite3.connect(target)) as dest:
        source.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
        check(dest)


def _tables(db: sqlite3.Connection) -> set[str]:
    tables = set()
    for name, kind, sql in db.execute("SELECT name,type,sql FROM sqlite_master"):
        if kind == "index" or name.startswith("sqlite_"):
            continue
        if kind != "table" or not sql.upper().startswith("CREATE TABLE "):
            raise ValueError("不支持视图、触发器或虚拟表")
        tables.add(name)
    return tables


def restore(db: sqlite3.Connection, path: Path) -> dict:
    """表结构和主键必须与本机一致。按本机列顺序参数化回填，全程在调用方事务内。"""
    diff = {}
    contents = {}
    tables = _tables(db)
    with closing(connect(path, "ro&immutable=1")) as source:
        source_tables = _tables(source)
        current, incoming = revision(db), revision(source)
        missing_versions = current != incoming and incoming == "0010_elf_source_identity"
        expected = tables - {"package_module_version"} if missing_versions else tables
        if source_tables != expected or not compatible(current, incoming):
            raise ValueError("个人备份数据库表或迁移版本不兼容")
        check(source)
        for table in sorted(tables - {"alembic_version"}):
            if not table.isidentifier():
                raise ValueError("不支持的表名")
            query = f'PRAGMA table_info("{table}")'
            cols = {r[1]: (r[2], r[3], r[5]) for r in db.execute(query)}
            expected_cols = cols.copy()
            if (
                current in {
                    "0012_self_build_source", "0013_resonance", "0014_lineup_order",
                }
                and incoming in {"0010_elf_source_identity", "0011_package_versions"}
                and table == "battle_elf_state"
            ):
                expected_cols.pop("source_build_id")
            if current in {"0013_resonance", "0014_lineup_order"} and incoming in {
                "0010_elf_source_identity", "0011_package_versions", "0012_self_build_source",
            }:
                for name in {
                    "battle": ("self_resonance", "enemy_resonance"),
                    "battle_elf_state": ("bloodline", "leader_form_id"),
                    "team_preset": ("resonance",), "team_preset_slot": ("bloodline",),
                }.get(table, ()):
                    expected_cols.pop(name)
            if current == "0014_lineup_order" and incoming != current:
                if table == "battle_elf_state":
                    expected_cols.pop("lineup_order")
            if table in source_tables and expected_cols != {
                r[1]: (r[2], r[3], r[5]) for r in source.execute(query)
            }:
                raise ValueError(f"个人备份表结构不匹配：{table}")
            keys = [i for i, (_, _, pk) in enumerate(cols.values()) if pk]
            if not keys:
                raise ValueError(f"表缺少主键：{table}")
            names = ",".join(f'"{k}"' for k in cols)
            select = f'SELECT {names} FROM "{table}"'
            old = {tuple(r[i] for i in keys): tuple(r) for r in db.execute(select)}
            # 只为已知旧版缺少的列补兼容默认值，仍逐列检查原表。
            projection = ",".join(
                f'"{k}"'
                if k in expected_cols
                else "0"
                if table == "battle_elf_state" and k == "lineup_order"
                else "NULL"
                for k in cols
            )
            rows = (
                source.execute(f'SELECT {projection} FROM "{table}"')
                if table in source_tables
                else []
            )
            new = {tuple(r[i] for i in keys): tuple(r) for r in rows}
            diff[table] = difference(old, new, old.keys() - new.keys())
            contents[table] = (names, ",".join("?" for _ in cols), new.values())
    if any(row["added"] + row["updated"] + row["removed"] for row in diff.values()):
        db.execute("PRAGMA defer_foreign_keys=ON")
        for table in contents:
            db.execute(f'DELETE FROM "{table}"')
        for table, (names, marks, rows) in contents.items():
            db.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', rows)
    return diff
