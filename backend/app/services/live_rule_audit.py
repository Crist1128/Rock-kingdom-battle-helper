"""只读源库，在临时副本逐招核对正式分组、反向切换、重放与作废。"""

import argparse
from collections import Counter
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.static import SkillDefinition
from app.schemas.event import BattleEventCreate
from app.services.event_replay_service import EventReplayService
from app.services.live_rule_service import _MULTIHIT_COMPAT, groups, match
from app.services.rule_execution_service import RuleExecutionService
from app.services.rule_rehearsal_service import _case, _seed, _state
from app.services.rule_trial_service import snapshot
from app.utils.json import dumps_json, loads_json


def _check(db, key, definition, program, choices, flags, enabled, configured):
    """隔离命令进程中临时切换配置，不能在 HTTP 进程调用。"""
    from app.services.battle_service import BattleService

    settings.battle_rule_groups = configured if enabled else ()
    baseline = _state(db, key)
    event = BattleService(db).create_event(key, BattleEventCreate(
        event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id=key+"self",
        target_side="enemy", target_elf_id=key+"enemy", skill_id=definition.id,
        skill_confirmed=True, payload_json=dumps_json(dict(
            choices=choices, skill_completion="completed", condition_flags=flags,
        )),
    ))
    payload = loads_json(event.payload_json, {})
    live = payload["skill_runtime"].get("live_rule")
    if bool(live) != enabled:
        raise ValueError("开关未生效")
    if enabled:
        report = RuleExecutionService(db).preview_saved_skill_event(event, program)
        if report.status != "verified" or report.operations:
            raise ValueError((report.status, report.blockers, payload.get("live_rule_results")))
    after = _state(db, key)
    settings.battle_rule_groups = () if enabled else configured
    replay = EventReplayService(db)
    replay.replay_from_event(key, event.event_id, commit=False)
    if after != _state(db, key):
        raise ValueError(("重放变化", after, _state(db, key)))
    event.is_voided = True
    db.flush()
    replay.replay_from_event(key, event.event_id, commit=False)
    if baseline != _state(db, key):
        raise ValueError(("未恢复", baseline, _state(db, key)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    configured = settings.battle_rule_groups
    index = groups(configured)
    counts = Counter()
    key = "audit_" + uuid4().hex
    with TemporaryDirectory(prefix="rock-live-") as directory:
        copied = Path(directory) / "trial.db"
        snapshot(args.database, copied)
        engine = create_engine("sqlite:///" + copied.as_posix())
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                conn.exec_driver_sql("BEGIN")
                with Session(conn, join_transaction_mode="create_savepoint") as db:
                    _seed(db, key)
                    for skill_id in index:
                        # 旧公共包逐段兼容技能没有正式规则定义，只由只读
                        # 兼容视图处理，不纳入正式分组启停审计。
                        if skill_id in {*_MULTIHIT_COMPAT, "rocom_skill_b4c8cd2b16"}:
                            continue
                        skill = db.get(SkillDefinition, skill_id)
                        if not skill or not match(skill):
                            raise ValueError(f"资料缺失或原文不符 {skill_id}")
                for group, program, definition in index.values():
                    if definition.id in {*_MULTIHIT_COMPAT, "rocom_skill_b4c8cd2b16"}:
                        continue
                    options = [[dict(choice_id=c.id, option_id=o.id) for o in c.options]
                               for c in definition.choices]
                    for choices in product(*options):
                        counts["samples"] += 1
                        chosen = {c["option_id"] for c in choices}
                        targets = {b.params.get("against") or b.params.get("response")
                                   or ("defense" if "defense_response_value" in b.params else None)
                                   for b in definition.branches
                                   if not b.choice_option or b.choice_option in chosen} - {None}
                        cases = [dict()] if not targets else [
                            {f"response_{target}_success": value for target in targets}
                            for value in (False, True)
                        ]
                        if group == "switch_reaction":
                            cases = [dict(flags, target_switched_this_turn=switched)
                                     for flags, switched in product(cases, (True, False))]
                        for flags, enabled in product(cases, (True, False)):
                            try:
                                with _case(conn, key, definition) as db:
                                    _check(db, key, definition, program, choices, flags,
                                           enabled, configured)
                                counts["enabled" if enabled else "disabled"] += 1
                            except Exception as exc:
                                print(definition.name, choices, flags, enabled, str(exc)[:350])
                                counts["failed"] += 1
                            finally:
                                settings.battle_rule_groups = configured
                conn.rollback()
        finally:
            engine.dispose()
    print(len(index), dict(counts))
    return int(bool(counts["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
