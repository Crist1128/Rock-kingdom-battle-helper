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
