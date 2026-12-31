"""区分本回合换宠与上回合结束后自动返场，统一威力、连击、事件和状态判定。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.event import BattleEvent
from app.utils.json import loads_json


def turn_switches(db: Session, battle_id: str, turn: int) -> list[BattleEvent]:
    rows = db.scalars(
        select(BattleEvent).where(
            BattleEvent.battle_id == battle_id,
            BattleEvent.turn_number == turn,
            BattleEvent.event_type == "switch_elf",
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
            BattleEvent.actor_side.is_not(None),
        )
    )
    result = []
    for row in rows:
        payload = loads_json(row.payload_json, {})
        if isinstance(payload, dict) and payload.get("turn_end_event_id"):
            continue
        result.append(row)
    return result


def opponent_switched(db: Session, event: BattleEvent) -> bool:
    """手录换宠事实优先，缺失时只读本回合已记录的切换，不计回合末自动返场。"""
    side = "enemy" if event.actor_side == "self" else "self"
    data = loads_json(event.payload_json, {})
    for key in ("target_switched_this_turn", "defender_switched_this_turn",
                f"{side}_switched_this_turn"):
        for source in (data, data.get("manual_flags"), data.get("condition_flags")):
            if isinstance(source, dict) and type(source.get(key)) is bool:
                return source[key]
    return any(row.actor_side == side for row in turn_switches(
        db, event.battle_id, event.turn_number,
    ))
