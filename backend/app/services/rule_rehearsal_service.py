"""第六阶段副本实跑。用相同的冻结输入分别观察正式消费者和候选桥接的副作用。"""

from collections import Counter
from contextlib import contextmanager
from itertools import product
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.battle_engine.catalog import load_version
from app.battle_engine.compiler import Program
from app.battle_engine.planner import plan
from app.battle_engine.schema import Definition
from app.core.default_skills import DEFAULT_INITIAL_ENERGY
from app.core.enums import Side
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import ElfDefinition, SkillDefinition
from app.schemas.battle import EndTurnInput
from app.schemas.event import BattleEventCreate
from app.services.battle_service import BattleService
from app.services.event_replay_service import EventReplayService
from app.services.rule_execution_service import RuleExecutionService, RuleOperationBlocked
from app.services.rule_preview_service import capture_current_entry
from app.utils.json import dumps_json, loads_json


def _seed(db: Session, key: str, holder: str | None = None) -> None:
    """技能用中性对局，特性用指定持有形态。两者都不读取玩家阵容与对局。"""
    stats = dict(hp=500, physical_attack=100, physical_defense=100, magic_attack=100,
                 magic_defense=100, speed=100)
    identities = {"self": holder or key+"self", "enemy": key+"enemy"}
    battle = Battle(battle_id=key, phase="preparation", turn_number=0,
                    self_active_elf_id=identities["self"], enemy_active_elf_id=identities["enemy"])
    db.add(battle)
    for side in ("self", "enemy"):
        if side == "self" and holder:
            continue
        db.add(ElfDefinition(
            elf_id=key+side, elf_name=side, avatar="", element_types_json='["normal"]',
            forms_json="{}", **{f"base_{stat}_talent": 100 for stat in stats},
        ))
    db.flush()
    for side in ("self", "enemy"):
        db.add(BattleElfState(
            state_id=key+side, battle_id=key, side=side, elf_id=identities[side], elf_name=side,
            avatar="", panel_stats_json=dumps_json(stats), current_hp_percent=100,
            current_hp_value=500 if side == "self" else None, energy=DEFAULT_INITIAL_ENERGY,
            skill_ids_json="[]", confirmed_skill_ids_json="[]",
            active_effect_instance_ids_json="[]",
            is_active_elf=True, is_defeated=False,
        ))
    db.flush()
    BattleService(db).start_battle(key)


@contextmanager
def _case(conn: Connection, key: str, definition: Definition):
    """每条用例独立回滚，业务服务内的 commit 仅释放自己的保存点。"""
    point = conn.begin_nested()
    try:
        with Session(conn, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
            db.add(BattleSkillSlot(
                slot_id=key, skill_id=definition.id, slot_index=0, side="self",
                battle_id=key, elf_id=key+"self", manual_override=True,
            ))
            db.flush()
            yield db
    finally:
        point.rollback()


def _state(db: Session, key: str) -> dict:
    db.flush()
    effects = db.scalars(select(BattleEffectInstance).where(
        BattleEffectInstance.battle_id == key, BattleEffectInstance.is_active.is_(True),
    ))
    slot = db.get(BattleSkillSlot, key)
    return {
        "effects": sorted((e.owner_side or "", e.owner_scope, e.effect_id, e.layers,
                           e.remaining_turns, e.remaining_uses) for e in effects),
        "resources": [(s.side, s.energy, s.current_hp_value, s.current_hp_percent)
                      for s in db.scalars(select(BattleElfState).where(
                          BattleElfState.battle_id == key).order_by(BattleElfState.side))],
        "slot": (slot.current_energy_cost, slot.current_power, slot.cooldown_remaining or 0),
    }


def _changes(db: Session, event: BattleEvent) -> list:
    """对照当次事件的真实变化。候选桥接不接管普通出招扣费，单列技能额外资源。"""
    effects = db.scalars(select(EffectChangeEvent).where(
        EffectChangeEvent.battle_event_id == event.event_id,
    ).order_by(EffectChangeEvent.created_at))
    resources = db.scalars(select(ResourceChangeEvent).where(
        ResourceChangeEvent.battle_event_id == event.event_id,
    ).order_by(ResourceChangeEvent.created_at))
    runtime = loads_json(event.payload_json, {}).get("skill_runtime") or {}
    paid = runtime.get("energy_consumption") or {}
    changes = [("effect", e.target_side, e.owner_scope, e.effect_id,
                e.layers_before, e.layers_after, e.duration_after) for e in effects]
    data = loads_json(event.payload_json, {})
    for item in data.get("live_rule_results", []) + (data.get("rule_execution") or {}).get(
        "results", [],
    ):
        if item.get("operation") == "schedule_stun" and item["status"] == "executed":
            changes.append(("schedule", event.actor_side, item["effect_id"], item["due_turn"]))
    for r in resources:
        if (paid and r.resource_type == "energy" and r.change_type == "consume"
                and r.target_side == "self" and r.value == runtime.get("effective_energy_cost")):
            paid = None
            continue
        change = "consume" if r.change_type == "lose" else r.change_type
        changes.append(("resource", r.target_side, r.resource_type, change,
                        r.value_type, r.value))
    slot = db.get(BattleSkillSlot, event.battle_id)
    if (slot.current_power is not None or slot.current_energy_cost is not None
            or slot.cooldown_remaining):
        changes.append(("slot", slot.current_power, slot.current_energy_cost,
                        slot.cooldown_remaining))
    return changes


def _cast(db: Session, key: str, definition: Definition, choices: list[dict]) -> BattleEvent:
    return BattleService(db).create_event(key, BattleEventCreate(
        event_type="skill_use", turn_number=1, actor_side="self", actor_elf_id=key+"self",
        target_side="enemy", target_elf_id=key+"enemy", skill_id=definition.id,
        skill_confirmed=True, payload_json=dumps_json(dict(
            choices=choices, skill_completion="completed",
        )),
    ))


def _run(conn: Connection, key: str, program: Program, definition: Definition,
         choices: list[dict]) -> dict:
    with _case(conn, key, definition) as db:
        row = _cast(db, key, definition, choices)
        payload = loads_json(row.payload_json, {})
        report = RuleExecutionService(db).preview_saved_skill_event(row, program)
        legacy = _changes(db, row)
        result = dict(legacy=legacy, combined_status=report.status,
                      duplicate_risk=bool(legacy and report.status == "planned"
                                          and report.operations),
                      combined_blockers=list(report.blockers))
        event_id = row.event_id
        mismatched = (definition.provenance and definition.provenance.description
                      != db.get(SkillDefinition, definition.id).raw_description)
    if mismatched:
        # 保留原文对照后，在单独保存点按采集原文重新冻结出招。旧 JSON 仍用于发现冲突。
        with _case(conn, key, definition) as db:
            skill = db.get(SkillDefinition, definition.id)
            result["description_change"] = dict(before=skill.raw_description,
                                                after=definition.provenance.description)
            skill.raw_description = definition.provenance.description
            db.flush()
            row = _cast(db, key, definition, choices)
            event_id, payload = row.event_id, loads_json(row.payload_json, {})
            updated = RuleExecutionService(db).preview_saved_skill_event(row, program)
            result["updated_status"] = updated.status
            result["updated_blockers"] = list(updated.blockers)
            result["updated_changes"] = _changes(db, row)
            if updated.status == "planned" and updated.operations and result["updated_changes"]:
                result["duplicate_risk"] = True
    # 第二条路径保留相同的出招输入，移除上一路径的执行结果。候选只执行明确映射。
    with _case(conn, key, definition) as db:
        skill = db.get(SkillDefinition, definition.id)
        if definition.provenance:
            skill.raw_description = definition.provenance.description
        facts = {k: v for k, v in payload.items() if k in {
            "choices", "skill_completion", "skill_runtime", "condition_flags",
            "target_poison_immunity", "completed_use",
        }}
        runtime = facts.get("skill_runtime") or {}
        for field in ("hook_results", "other_skill_use_listener_results",
                      "response_success_listener_results", "energy_consumption", "live_rule"):
            runtime.pop(field, None)
        if charge := runtime.get("charge"):
            charge.pop("state_operation_results", None)
        row = BattleEvent(
            battle_id=key, event_id=event_id, event_type="skill_use", turn_number=1,
            actor_side="self", actor_elf_id=key+"self", target_side="enemy",
            target_elf_id=key+"enemy", skill_id=definition.id, skill_confirmed=True,
            source="manual_input", payload_json=dumps_json(facts),
        )
        db.add(row)
        db.flush()
        bridge = RuleExecutionService(db)
        baseline = _state(db, key)
        plan = bridge.preview_saved_skill_event(row, program)
        if baseline != _state(db, key):
            raise ValueError("只读规划意外写入")
        if plan.status in ("verified", "blocked") or not plan.operations:
            status = plan.status if plan.status != "planned" else "no_operation"
            return dict(result, status=status, blockers=list(plan.blockers))
        try:
            applied = bridge.execute_saved_skill_event(row, program)
        except RuleOperationBlocked as exc:
            return dict(result, status="blocked", blockers=[str(exc)])
        if applied.status != "executed":
            raise ValueError("候选执行与预览状态不符")
        after, changed = _state(db, key), _changes(db, row)
        bridge.execute_saved_skill_event(row, program)
        if after != _state(db, key) or changed != _changes(db, row):
            raise ValueError("同一事件重复写入")
        replay = EventReplayService(db)
        replay.replay_from_event(key, event_id, commit=False)
        if after != _state(db, key):
            raise ValueError("候选执行重放与执行后状态不一致")
        row.is_voided = True
        db.flush()
        replay.replay_from_event(key, event_id, commit=False)
        if baseline != _state(db, key):
            raise ValueError("作废候选后未恢复原状态")
        status = "matched" if legacy == changed else "different"
        if not legacy and not changed:
            status = "no_observed_change"
        return dict(result, status=status,
                    candidate=changed, idempotent=True, replay_verified=True, void_verified=True)


def _trait(conn: Connection, key: str, program: Program, definition: Definition, elf: str) -> dict:
    """实跑持有者的首发和空回合，单列条件未触发与提案，不能冒充特性等价。"""
    point = conn.begin_nested()
    try:
        with Session(conn, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
            _seed(db, key, elf)
            entry = capture_current_entry(db, battle_id=key, side=Side.SELF)
            if entry.form_id != elf:
                raise ValueError("入场形态与特性持有者不符")
            proposals = [d.status for d in plan(program, entry).decisions
                         if d.definition_id == definition.id]
            BattleService(db).end_turn(key, EndTurnInput())
            return dict(status="sampled", entry_decisions=dict(Counter(proposals)))
    finally:
        point.rollback()


def rehearse(copied: Path, candidates: Path, program: Program) -> dict:
    """只由副本试导入入口传入临时路径。外层事务在成功或失败时一律回滚。"""
    program = load_version(candidates, program.rules.season, program.rules.version,
                           program.fingerprint)
    engine = create_engine("sqlite:///" + copied.as_posix())
    key = "trial_" + uuid4().hex
    cases = []
    traits = []
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.exec_driver_sql("BEGIN")
            try:
                with Session(conn, join_transaction_mode="create_savepoint") as db:
                    _seed(db, key)
                for definition in program.rules.definitions:
                    if definition.kind != "skill":
                        for elf in definition.elf_ids:
                            item = dict(id=definition.id, name=definition.name, elf_id=elf)
                            try:
                                item.update(_trait(conn, key+"trait", program, definition, elf))
                            except Exception as exc:
                                item.update(status="error", reason=f"{type(exc).__name__}: {exc}")
                            traits.append(item)
                        continue
                    options = [[dict(choice_id=c.id, option_id=o.id) for o in c.options]
                               for c in definition.choices]
                    for choices in product(*options):
                        item = dict(id=definition.id, name=definition.name, choices=list(choices))
                        try:
                            item.update(_run(conn, key, program, definition, list(choices)))
                        except Exception as exc:
                            item.update(status="error", reason=f"{type(exc).__name__}: {exc}")
                        cases.append(item)
            finally:
                conn.rollback()
            if conn.scalar(select(Battle.battle_id).where(
                Battle.battle_id.in_((key, key+"trait")),
            )):
                raise ValueError("副本试运行后仍残留测试对局")
    finally:
        engine.dispose()
    return dict(cases=cases, counts=dict(Counter(c["status"] for c in cases)),
                traits=traits, trait_counts=dict(Counter(c["status"] for c in traits)),
                rollback_verified=True)
