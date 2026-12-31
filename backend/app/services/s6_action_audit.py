"""在临时副本核对 S6 非 JSON 组的实际出招、预览、重放和作废。"""

import argparse
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.battle_engine.s6_catalog import _REVIEWED, reviewed
from app.models.static import SkillDefinition
from app.schemas.battle import SkillPreviewInput
from app.schemas.event import BattleEventCreate, BattleEventVoidInput
from app.services.battle_service import BattleService
from app.services.event_replay_service import EventReplayService
from app.services.live_rule_service import match
from app.services.rule_rehearsal_service import _case, _seed, _state
from app.services.rule_trial_service import snapshot
from app.utils.json import dumps_json, loads_json


def check(db, key, skill_id, success):
    skill = db.get(SkillDefinition, skill_id)
    if skill_id in _REVIEWED and not reviewed(skill):
        raise ValueError("版本、技能资料或执行组未匹配")
    service = BattleService(db)
    before = _state(db, key)
    service.preview_skill(
        key, SkillPreviewInput(side="self", elf_id=key + "self", skill_id=skill_id)
    )
    if before != _state(db, key):
        raise ValueError("预览修改了运行时状态")
    flags = {
        f"response_{kind}_success": success and ("应对" + label in skill.raw_description)
        for kind, label in [("attack", "攻击"), ("status", "状态"), ("defense", "防御")]
    }
    event = service.create_event(
        key,
        BattleEventCreate(
            event_type="skill_use",
            turn_number=1,
            actor_side="self",
            actor_elf_id=key + "self",
            target_side="enemy",
            target_elf_id=key + "enemy",
            skill_id=skill_id,
            skill_confirmed=True,
            payload_json=dumps_json(dict(skill_completion="completed", condition_flags=flags)),
        ),
    )
    after = _state(db, key)
    replay = EventReplayService(db)
    replay.replay_from_event(key, event.event_id)
    if _state(db, key) != after:
        raise ValueError(("重放不一致", after, _state(db, key)))
    service.void_event(key, event.event_id, BattleEventVoidInput())
    replay.replay_from_event(key, event.event_id)
    if _state(db, key) != before:
        raise ValueError(("作废未恢复", before, _state(db, key)))
    data = loads_json(event.payload_json, {})
    notes = [
        row.get("reason") or "缺失条件"
        for row in data.get("effect_operation_results", [])
        if row.get("status") == "unknown"
    ]
    for step in (data.get("skill_runtime") or {}).get("s6_uses", []):
        notes.extend(step.get("unknown", []))
    return tuple(dict.fromkeys(notes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    key = "trial_" + uuid4().hex
    counts = Counter()
    args = parser.parse_args()
    with TemporaryDirectory(prefix="s6-audit-") as folder:
        copy = Path(folder) / "trial.db"
        snapshot(args.database, copy)
        engine = create_engine("sqlite:///" + copy.as_posix())
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                conn.exec_driver_sql("BEGIN")
                with Session(conn, join_transaction_mode="create_savepoint") as db:
                    _seed(db, key)
                    skills = {
                        s.skill_id: s.skill_name
                        for s in db.scalars(
                            select(SkillDefinition).where(
                                SkillDefinition.data_version == "nrc_s6_20261231",
                                SkillDefinition.deleted_at.is_(None),
                            )
                        )
                        if not match(s)
                    }
                if not skills or _REVIEWED.keys() - skills.keys():
                    raise ValueError("本地数据库缺少已核对的 S6 定义")
                for skill_id, name in skills.items():
                    for success in (True, False):
                        try:
                            with _case(conn, key, SimpleNamespace(id=skill_id)) as db:
                                pending = check(db, key, skill_id, success)
                            counts["verified"] += 1
                            if pending:
                                counts["with_unknown"] += 1
                                print(name, "应对" if success else "普通", "、".join(pending))
                        except Exception as exc:
                            counts["failed"] += 1
                            print(name, success, str(exc)[:300])
                conn.rollback()
        finally:
            engine.dispose()
    print(len(skills), dict(counts))
    return int(bool(counts["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
