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
from app.core.evolution import EVOLUTION_SOURCE
from app.models.static import ElfEvolutionChain, ElfEvolutionStage, SkillDefinition
from app.schemas.event import BattleEventCreate
from app.services.event_replay_service import EventReplayService
from app.services.live_rule_service import groups, match, season_six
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
    blocked = False
    if enabled:
        report = RuleExecutionService(db).preview_saved_skill_event(event, program)
        # 已声明的人工分支及缺少实际顺序的预演必须拒绝追加。单独计数，仍验重放与作废。
        if report.status == "blocked" and not report.operations and report.blockers:
            pending = {f"待确认：{definition.id} {note}" for note in definition.pending}
            blocked = set(report.blockers) <= pending
            if live.get("unknown") == ["实际攻击先后未知"]:
                blocked = set(report.blockers) == {
                    f"{definition.id}/{definition.branches[0].key}: 实际攻击先后未知",
                    "正式规则组已接管，完成事实或操作与候选不符",
                }
        if not blocked and (report.status != "verified" or report.operations):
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
    return blocked


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    configured = settings.battle_rule_groups
    baseline = {sid for sid, item in groups(configured).items() if item[2].id == sid}
    index = {}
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
                    # 给中性靶子明确的进化阶段，以便核对萌化的实际新增上限。
                    db.add(ElfEvolutionChain(chain_id=key, chain_key=key, source=EVOLUTION_SOURCE))
                    db.flush()
                    db.add(ElfEvolutionStage(
                        chain_id=key, elf_id=key+"enemy", stage_index=3, stage_name="enemy",
                    ))
                    db.flush()
                    # 逐条读取实际库版本。旧包可以没有 S6 新招，同名旧招必须继续匹配。
                    for skill_id in sorted(baseline | season_six(configured).keys()):
                        skill = db.get(SkillDefinition, skill_id)
                        if skill is None and skill_id not in baseline:
                            continue
                        if not skill or not (item := match(skill)):
                            raise ValueError(f"资料缺失或原文不符 {skill_id}")
                        index[skill_id] = item
                    # 释放测试会话的保存点，避免关闭会话时丢掉刚建的靶子进化阶段。
                    # 外层事务仍在临时数据库中，所有用例结束后统一回滚。
                    db.commit()
                for group, program, definition in index.values():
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
                                    blocked = _check(db, key, definition, program, choices, flags,
                                                     enabled, configured)
                                if blocked:
                                    counts["blocked"] += 1
                                else:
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
