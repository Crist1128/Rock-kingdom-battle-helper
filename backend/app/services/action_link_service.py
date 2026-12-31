"""按单次出招关联补录伤害，避免同名行动互相吞掉或每段扣费。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import BattleEventType as Kind
from app.models.event import BattleEvent
from app.schemas.event import DamageEventCreate
from app.utils.json import loads_json


def _data(event: BattleEvent) -> dict:
    value = loads_json(event.payload_json, {})
    return value if isinstance(value, dict) else {}


def _cancelled(data: dict) -> bool:
    runtime = data.get("skill_runtime") or {}
    return (
        data.get("skill_completion") == "interrupted"
        or data.get("charge_release_outcome") in ("interrupted", "defeated")
        or (runtime.get("charge") or {}).get("phase")
        in ("charge_started", "blocked_different_skill_charged")
    )


def skill_segment_origin(db: Session, event: BattleEvent, data: dict) -> BattleEvent | None:
    """技能页的连击事实顺序补齐，首段独立计费，后续段不再被当成新技能。"""
    data.pop("action_event_id", None)
    index = data.get("hit_index")
    if not index or not event.skill_confirmed or not event.skill_id:
        return None
    rows = db.scalars(select(BattleEvent).where(
        BattleEvent.battle_id == event.battle_id,
        BattleEvent.turn_number == event.turn_number,
        BattleEvent.actor_side == event.actor_side,
        BattleEvent.actor_elf_id == event.actor_elf_id,
        BattleEvent.skill_id == event.skill_id,
        BattleEvent.skill_confirmed.is_(True),
        BattleEvent.event_type == Kind.SKILL_USE,
        BattleEvent.is_voided.is_(False),
        BattleEvent.deleted_at.is_(None),
        BattleEvent.event_id != event.event_id,
    ).order_by(BattleEvent.created_at.desc()))
    previous = next((row for row in rows if _data(row).get("hit_index")), None)
    prior = _data(previous) if previous else {}
    open_action = previous and not _cancelled(prior) and (
        prior.get("hit_index") != prior.get("hit_count")
    )
    if index == 1 and not open_action:
        data["action_event_id"] = event.event_id
        return None
    if (
        not open_action or prior.get("hit_index") != index - 1
        or prior.get("hit_count") != data.get("hit_count")
    ):
        raise ValueError("技能连击请从第 1 段连续录入，不能重复段号或变更总段数")
    root = db.get(BattleEvent, prior.get("action_event_id") or previous.event_id)
    if (
        not root or root.is_voided or root.deleted_at or root.battle_id != event.battle_id
        or root.turn_number != event.turn_number or root.skill_id != event.skill_id
        or root.actor_side != event.actor_side or root.actor_elf_id != event.actor_elf_id
        or _data(root).get("hit_index") != 1 or _cancelled(_data(root))
    ):
        raise ValueError("该连击的首段已经失效")
    data["action_event_id"] = root.event_id
    return root


def damage_origin(
    db: Session,
    battle_id: str,
    turn: int,
    payload: DamageEventCreate,
) -> tuple[BattleEvent | None, list[dict], bool]:
    """返回唯一原行动、同目标已记录段、本笔是否已从技能页结算吸血。"""
    if not payload.skill_confirmed or not payload.skill_id or payload.formula_type == "status":
        return None, [], False
    if payload.new_action:
        if (payload.hit_index or 1) != 1:
            raise ValueError("独立连击请从第 1 段开始记录")
        return None, [], False
    rows = db.scalars(
        select(BattleEvent)
        .where(
            BattleEvent.battle_id == battle_id,
            BattleEvent.turn_number == turn,
            BattleEvent.actor_side == payload.attacker_side,
            BattleEvent.actor_elf_id == payload.attacker_elf_id,
            BattleEvent.skill_id == payload.skill_id,
            BattleEvent.skill_confirmed.is_(True),
            BattleEvent.event_type.in_((Kind.SKILL_USE, Kind.DAMAGE, Kind.COMBO_DAMAGE)),
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
        )
        .order_by(BattleEvent.created_at)
    ).all()
    origins = {}
    settled_hits: dict[str, set[int]] = {}
    recorded: dict[str, list[dict]] = {}
    for row in rows:
        data = _data(row)
        if row.event_type == Kind.SKILL_USE:
            if hit := data.get("dedication_drain_hit"):
                root = data.get("action_event_id") or row.event_id
                settled_hits.setdefault(root, set()).add(hit)
            if _cancelled(data) or data.get("action_event_id") not in (None, row.event_id):
                continue
            origins[row.event_id] = row
        elif root := data.get("action_event_id"):
            if root == row.event_id and data.get("hit_index"):
                origins[root] = row
            recorded.setdefault(root, []).append(data)
    if payload.action_event_id and payload.action_event_id not in origins:
        raise ValueError("所选行动已失效或与对局、回合、精灵、技能不符")

    available = []
    for key, origin in origins.items():
        if payload.action_event_id and key != payload.action_event_id:
            continue
        entries = recorded.get(key, [])
        index = payload.skill_use_index
        if index is not None:
            runtime = _data(origin).get("skill_runtime") or {}
            uses = runtime.get("s6_uses") or (runtime.get("live_rule") or {}).get("uses") or []
            if origin.event_type != Kind.SKILL_USE or index > len(uses):
                raise ValueError("所选出招没有对应的使用次数记录")
            if any(d.get("skill_use_index") is None for d in entries):
                raise ValueError("已记录整招伤害，不能混用逐次补录")
            entries = [d for d in entries if d["skill_use_index"] == index]
        elif any(d.get("skill_use_index") is not None for d in entries):
            continue
        if entries:
            if any(_cancelled(d) for d in entries):
                continue
            if any(not d.get("hit_index") for d in entries) or not payload.hit_index:
                continue
            if any(d.get("hit_count") != payload.hit_count for d in entries):
                continue
            if len(entries) + 1 != payload.hit_index or sorted(
                d["hit_index"] for d in entries
            ) != list(range(1, len(entries) + 1)):
                continue
        elif (payload.hit_index or 1) != 1:
            continue
        expected = _data(origin).get("hit_count")
        if index and uses[index - 1].get("hits"):
            expected = uses[index - 1]["hits"]
        if payload.hit_index and expected not in (None, payload.hit_count):
            continue
        available.append(origin)

    if len(available) > 1:
        raise ValueError("同回合有多次同名行动，请指定本次伤害对应的出招")
    if available:
        origin = available[0]
        paid = settled_hits.get(origin.event_id, set())
        if paid and not payload.hit_index:
            count = payload.hit_count or _data(origin).get("hit_count") or 1
            if len(paid) != count or min(paid) != 1 or max(paid) != count:
                raise ValueError("已有部分段吸血，请逐段补录以免重复治疗")
        return origin, [
            d for d in recorded.get(origin.event_id, [])
            if d.get("defender_side") == payload.defender_side
            and d.get("defender_elf_id") == payload.defender_elf_id
        ], (payload.skill_use_index or 1) == 1 and (payload.hit_index or 1) in paid
    if payload.action_event_id or (payload.hit_index and origins):
        raise ValueError("该行动已记录伤害或段数不符，请检查重复段、总段数和录入顺序")
    if payload.hit_index and payload.hit_index != 1:
        raise ValueError("请先记录本次行动的第 1 段")
    # 旧客户端没有关联字段。已有已结算技能时不静默重扣费用。
    if any(row.event_type == Kind.SKILL_USE for row in origins.values()):
        raise ValueError("该技能已记录过伤害，如再次使用请选新行动")
    return None, [], False
