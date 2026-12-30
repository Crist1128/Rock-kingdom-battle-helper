"""工作台采集持续特性的即时事实，事件冻结求值结果供历史计算复用。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.conditions import MissingFact
from app.battle_engine.passive_stats import passive_stat_rule
from app.calculation.levels import GUARD, guard_bonus
from app.models.battle import Battle, BattleElfState
from app.models.event import BattleEvent
from app.services.entry_service import current_ability, precedes, resolve_entry
from app.services.event_dependency_service import EventDependencies
from app.services.level_service import guard_peak
from app.utils.json import loads_json


def entry_actions(
    db: Session, battle: Battle, actor: BattleElfState, before: BattleEvent | None = None,
) -> int | None:
    """按显式行动关联计数。连击末段前不衰减，额外使用次数不拆成新行动。"""
    entry = resolve_entry(
        db, actor, before.turn_number if before else battle.turn_number,
        order=before.action_order if before else None,
        created=before.created_at if before else None,
    )
    if not entry or not entry.entry_event_id:
        return None
    start = db.get(BattleEvent, entry.entry_event_id)
    if not start:
        return None
    graph = EventDependencies.load(db, battle.battle_id)
    invalid = graph.invalid_ids()
    if start.event_id in invalid:
        return None
    completed: set[str] = set()
    unresolved: set[str] = set()
    for event in graph.events.values():
        if (event.event_id in invalid or event.actor_side != actor.side
                or event.actor_elf_id != actor.elf_id
                or event.event_type not in ("skill_use", "damage", "combo_damage")
                or not precedes(start, event.turn_number, event.action_order, event.created_at)):
            continue
        if before and (event.event_id == before.event_id or not precedes(
            event, before.turn_number, before.action_order, before.created_at,
        )):
            continue
        if event.turn_number > battle.turn_number:
            continue
        data = loads_json(event.payload_json, {})
        if data.get("formula_type") == "status" or data.get("settlement_phase"):
            continue
        if not event.skill_id:
            continue
        if not event.skill_confirmed:
            return None
        root = data.get("action_event_id") or (
            event.event_id if event.event_type == "skill_use" else None
        )
        if root is None:
            return None
        if data.get("skill_completion") == "unknown":
            unresolved.add(root)
            continue
        # 后续补录伤害只补充同一行动的完成事实。
        if not data.get("hit_index") or data.get("hit_index") == data.get("hit_count"):
            completed.add(root)
    return None if unresolved - completed else len(completed)


def capture(
    db: Session,
    battle: Battle,
    actor: BattleElfState | None,
    effects: list[dict],
    *,
    role: str,
    before: BattleEvent | None = None,
) -> dict:
    """缺少条件只返回未知。属性贡献不创建额外状态，也不修改面板。"""
    if actor is None:
        return {}
    ability = current_ability(db, actor)
    if ability.get("name") == GUARD and role == "attacker":
        return guard_bonus(actor.side, actor.elf_id, guard_peak(db, actor))
    rule = passive_stat_rule(str(ability.get("description") or "").strip())
    if rule is None:
        return {}
    states = list(
        db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle.battle_id,
                BattleElfState.deleted_at.is_(None),
            )
        )
    )
    opponent_side = "enemy" if actor.side == "self" else "self"
    own = sum(s.is_defeated for s in states if s.side == actor.side)
    enemy = sum(s.is_defeated for s in states if s.side == opponent_side)
    costs = None
    if rule.metric == "cost_below":
        # 延迟依赖，避免把战斗业务流程放入纯算术模块。
        from app.services.battle_service import BattleService

        value = BattleService(db)._confirmed_costs(battle, actor)
        costs = tuple(value) if value is not None else None
    stars = sum(
        row.get("layers", 0)
        for row in effects
        if row.get("effect_id") == "effect_starfall_mark"
        and row.get("owner_scope") == "side"
        and row.get("owner_side") == opponent_side
    )
    facts = dict(
        energy=actor.energy,
        costs=costs,
        allies=own,
        opponents=enemy,
        starfall=stars,
        entry_actions=entry_actions(db, battle, actor, before)
        if rule.metric == "entry_actions" else None,
    )
    source = dict(
        role=role,
        side=actor.side,
        elf_id=actor.elf_id,
        source=ability.get("name"),
        stat=rule.stat,
        rule=rule.model_dump(),
        facts=facts,
    )
    try:
        return dict(source, percent=rule.evaluate(**facts), status="resolved")
    except MissingFact as exc:
        return dict(source, status="unknown", reason=str(exc))


def pair(
    db: Session,
    battle: Battle,
    actor: BattleElfState | None,
    target: BattleElfState | None,
    effects: list[dict],
    *,
    before: BattleEvent | None = None,
) -> list[dict]:
    """每个目标独立求值，场下目标不沿用当前在场对手的防御加成。"""
    return [
        value
        for state, role in ((actor, "attacker"), (target, "defender"))
        if (value := capture(db, battle, state, effects, role=role, before=before))
    ]
