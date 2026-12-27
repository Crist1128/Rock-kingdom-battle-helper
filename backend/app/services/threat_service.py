"""威胁特性的局内确认、统一属性写入与行动后离场请求。"""

from hashlib import sha256
from uuid import uuid4

from sqlalchemy.orm import Session

from app.battle_engine.schema import EntryContext
from app.battle_engine.threat import threat_rule
from app.core.enums import EventSource
from app.models.battle import Battle, BattleElfState
from app.models.event import BattleEvent
from app.models.static import EffectDefinition
from app.schemas.threat import ThreatConfirmationInput, ThreatConfirmationState
from app.services.buff_service import ensure_buff_definitions
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import current_ability, precedes, resolve_entry
from app.services.event_dependency_service import EventDependencies
from app.services.return_service import active_states
from app.services.snapshot_service import SnapshotService
from app.utils.json import dumps_json, loads_json

TRIGGER = "threat_watch"


def _blocked_reason(battle: Battle, entry: EntryContext, graph: EventDependencies) -> str | None:
    """查询与正式提交共用回合开始的录入边界。"""
    if battle.phase != "battle":
        return "只能确认进行中对局的当前回合"
    if entry.entry_turn == battle.turn_number and entry.entry_reason != "initial":
        return "本回合中途换入不能补领回合开始奖励"
    invalid = graph.invalid_ids()
    if any(row.turn_number == battle.turn_number and row.event_id not in invalid
           and row.event_type in {"skill_use", "damage", "combo_damage", "switch_elf", "turn_end"}
           for row in graph.events.values()):
        return "本回合已有行动，请先更正事件顺序再确认回合开始威胁"
    return None


def describe(db: Session, battle: Battle) -> dict[str, ThreatConfirmationState]:
    """只读查询当前有效确认，不用热门技能或理论伤害补造事实。"""
    result = {}
    graph = EventDependencies.load(db, battle.battle_id)
    invalid = graph.invalid_ids()
    for side, actor in active_states(db, battle).items():
        ability = current_ability(db, actor)
        rule = threat_rule(str(ability.get("description") or "").strip())
        if rule is None:
            continue
        entry = resolve_entry(db, actor, battle.turn_number)
        valid = bool(entry and entry.entry_event_id in graph.events
                     and entry.entry_event_id not in invalid)
        records = _records(graph, actor, entry.entry_event_id) if valid else []
        records = [row for row in records if row.turn_number <= battle.turn_number]
        current = next((row for row in records if row.turn_number == battle.turn_number), None)
        activated = bool(rule.once_per_entry and any(
            loads_json(row.payload_json).get("activated_this_entry") for row in records
        ))
        if not valid:
            reason = "威胁特性缺少有效入场凭据"
        elif current:
            reason = "本回合已确认，修改结果请到事件日志作废原确认并回放"
        elif activated:
            reason = "本次入场已激活，后续回合不重复加速"
        else:
            reason = _blocked_reason(battle, entry, graph)
        confirmed_threat = None
        if current:
            confirmed_threat = loads_json(current.payload_json).get("lethal_threat")
        result[side] = ThreatConfirmationState(
            elf_id=actor.elf_id, ability_name=str(ability.get("name") or "威胁特性"),
            entry_event_id=entry.entry_event_id if valid else None,
            turn_number=battle.turn_number, can_confirm=reason is None, reason=reason,
            lethal_threat=confirmed_threat,
            confirmation_event_id=current.event_id if current else None,
            activated_this_entry=activated, speed_bonus=rule.speed,
            dual_attack_bonus=rule.dual_attack,
        )
    return result


def _records(graph: EventDependencies, state: BattleElfState, entry_id: str) -> list[BattleEvent]:
    invalid = graph.invalid_ids()
    return [event for event in graph.events.values()
            if event.event_id not in invalid and event.event_type == "effect_trigger"
            and event.actor_side == state.side and event.actor_elf_id == state.elf_id
            and (data := loads_json(event.payload_json, {})).get("trigger_type") == TRIGGER
            and data.get("entry_source_event_id") == entry_id]


def confirm(db: Session, battle_id: str, request: ThreatConfirmationInput) -> BattleEvent:
    """确认与状态、前后快照共同提交。重试返回原事件，改答案需先撤销原记录。"""
    try:
        result = _confirm(db, battle_id, request)
        db.commit()
        db.refresh(result)
        return result
    except Exception:
        db.rollback()
        raise


def _confirm(db: Session, battle_id: str, request: ThreatConfirmationInput) -> BattleEvent:
    battle = db.get(Battle, battle_id)
    if not battle or battle.deleted_at:
        raise LookupError("战斗不存在")
    if battle.phase != "battle" or request.turn_number != battle.turn_number:
        raise ValueError("只能确认进行中对局的当前回合")
    actor = active_states(db, battle).get(request.side)
    if not actor or actor.elf_id != request.elf_id:
        raise ValueError("只能确认当前存活的场上精灵")
    entry = resolve_entry(db, actor, battle.turn_number)
    graph = EventDependencies.load(db, battle_id)
    invalid = graph.invalid_ids()
    if (not entry or entry.entry_event_id != request.entry_event_id
            or entry.entry_event_id not in graph.events or entry.entry_event_id in invalid):
        raise ValueError("本次入场凭据已经失效")
    records = _records(graph, actor, entry.entry_event_id)
    existing = [row for row in records if row.turn_number == battle.turn_number]
    if existing:
        if len(existing) == 1 and loads_json(existing[0].payload_json)["lethal_threat"] == (
            request.lethal_threat
        ):
            return existing[0]
        raise ValueError("本回合已确认不同结果，请先撤销原确认并回放")
    # 回合开始的事实不能在换入或双方出招之后按当前状态倒填。
    if reason := _blocked_reason(battle, entry, graph):
        raise ValueError(reason)
    ability = current_ability(db, actor)
    description = str(ability.get("description") or "").strip()
    rule = threat_rule(description)
    if rule is None:
        raise ValueError("当前特性没有已支持的威胁规则")
    activated = any(loads_json(row.payload_json).get("activated_this_entry") for row in records)
    reward = request.lethal_threat and not (rule.once_per_entry and activated)
    actions = []
    if reward:
        for effect, amount in (("effect_trait_entry_speed", rule.speed),
                               ("effect_trait_dual_attack", rule.dual_attack)):
            if amount:
                if amount % 10:
                    raise ValueError("当前状态单位无法精确表达该特性数值")
                actions.append(dict(op_type="apply_effect", target="actor_side",
                                    effect_id=effect, layers=amount // 10))
    ensure_buff_definitions(db, actions)
    if any((definition := db.get(EffectDefinition, action["effect_id"])) is None
           or definition.deleted_at for action in actions):
        raise ValueError("威胁特性所需状态已停用")
    event = BattleEvent(
        event_id="event_" + uuid4().hex, battle_id=battle_id, turn_number=battle.turn_number,
        event_type="effect_trigger", actor_side=actor.side, actor_elf_id=actor.elf_id,
        source=EventSource.MANUAL_INPUT, manual_override=True, notes=request.notes,
    )
    db.add(event)
    db.flush()
    before = SnapshotService(db).create_effect_snapshot(
        battle_id, battle.turn_number, source_event_id=event.event_id, commit=False,
    )
    results = EffectOperationExecutor(db).execute_operations_for_event(event, actions)
    if any(row.get("status") != "executed" for row in results):
        raise ValueError("威胁特性属性未完整写入")
    event.payload_json = dumps_json(dict(
        trigger_type=TRIGGER, entry_source_event_id=entry.entry_event_id,
        lethal_threat=request.lethal_threat,
        activated_this_entry=bool(rule.once_per_entry and (activated or reward)),
        ability=ability, rule=dict(speed=rule.speed, dual_attack=rule.dual_attack,
                                  once_per_entry=rule.once_per_entry),
        description_digest=sha256(description.encode("utf8")).hexdigest(),
        before_snapshot_id=before.snapshot_id, effect_operation_results=results,
    ))
    snapshot = SnapshotService(db).create_effect_snapshot(
        battle_id, battle.turn_number, source_event_id=event.event_id, commit=False,
    )
    event.snapshot_id = snapshot.snapshot_id
    db.flush()
    return event


def unknown_factors(
    db: Session, actor: BattleElfState, turn: int, *, field: str,
    before: BattleEvent | None = None,
) -> list[str]:
    """未确认的增量保持未知，已激活哨兵无需每回合重新确认。"""
    if not actor.is_active_elf or actor.is_defeated:
        return []
    rule = threat_rule(str(current_ability(db, actor).get("description") or "").strip())
    if not rule or (field == "attack" and not rule.dual_attack):
        return []
    graph = EventDependencies.load(db, actor.battle_id)
    entry = resolve_entry(db, actor, turn, order=before.action_order if before else None,
                          created=before.created_at if before else None)
    if not entry or entry.entry_event_id in graph.invalid_ids():
        return ["威胁特性缺少有效入场凭据"]
    if entry.entry_turn == turn and entry.entry_reason != "initial":
        return []
    records = _records(graph, actor, entry.entry_event_id)
    records = [row for row in records if row.turn_number <= turn and (
        before is None or precedes(row, turn, before.action_order, before.created_at)
    )]
    if any(row.turn_number == turn for row in records) or (
        rule.once_per_entry and any(loads_json(row.payload_json).get("activated_this_entry")
                                   for row in records)
    ):
        return []
    return ["回合开始的致命威胁尚未由玩家确认"]


def action_finished(db: Session, event: BattleEvent, actor: BattleElfState, payload: dict) -> None:
    """整次行动完成后输出既有离场待处理标记，不代选替补或绕过留场限制。"""
    rule = threat_rule(str(current_ability(db, actor).get("description") or "").strip())
    if not rule or not rule.once_per_entry or actor.is_defeated:
        return
    entry = resolve_entry(db, actor, event.turn_number)
    if not entry or not entry.entry_event_id:
        return
    graph = EventDependencies.load(db, event.battle_id)
    records = [row for row in _records(graph, actor, entry.entry_event_id)
               if precedes(row, event.turn_number, event.action_order, event.created_at)
               and loads_json(row.payload_json).get("activated_this_entry")]
    if not records:
        return
    source = min(records, key=lambda row: (row.turn_number, row.created_at))
    # 和技能自身离场共用同一请求，实际是否离场继续由局内结果确认。
    payload.setdefault("self_leave_battlefield", dict(
        status="ready_for_resolution", source_event_id=event.event_id,
        replacement_selection="manual",
    )).update(ability="哨兵", threat_source_event_id=source.event_id,
              entry_event_id=entry.entry_event_id)
