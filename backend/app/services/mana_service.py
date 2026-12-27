"""队伍魔力由有效事件折算。力竭时冻结双方特性，旧局允许手动校准。"""

from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.mana import MAX_MANA, defeat_loss
from app.core.enums import BattleEventType
from app.models.battle import BattleElfState
from app.models.event import BattleEvent
from app.services.entry_service import current_ability
from app.utils.json import dumps_json, loads_json


def record_defeat(
    db: Session, event: BattleEvent, state: BattleElfState, was_defeated: bool,
    *, direct: bool = False, attacker: BattleElfState | None = None,
    hostile: bool | None = None,
) -> None:
    """限存活到力竭的边沿，后续连击不重复扣心，失效事件不参与读数。"""
    if was_defeated or not state.is_defeated:
        return
    if hostile is None:
        hostile = event.actor_side in ("self", "enemy") and event.actor_side != state.side
    victim = current_ability(db, state)
    source = current_ability(db, attacker) if attacker and hostile and direct else {}
    result = defeat_loss(
        victim.get("description") or "", source.get("description") or "",
        hostile=hostile, direct=direct,
    )
    data = loads_json(event.payload_json, {}) or {}
    data.setdefault("mana_losses", []).append(dict(
        side=state.side, elf_id=state.elf_id, hostile=hostile, direct=direct,
        victim_trait=victim.get("name"), attacker_trait=source.get("name"),
        amount=result.amount, **asdict(result),
    ))
    event.payload_json = dumps_json(data)


def points(db: Session, battle_id: str) -> dict[str, int]:
    """校正覆盖此前的读数，之后继续扣减。无旧记录时不从现形态猜测历史损失。"""
    result = {"self": MAX_MANA, "enemy": MAX_MANA}
    rows = db.execute(select(
        BattleEvent.event_type, BattleEvent.target_side, BattleEvent.payload_json,
    ).where(
        BattleEvent.battle_id == battle_id, BattleEvent.is_voided.is_(False),
        BattleEvent.deleted_at.is_(None),
        (BattleEvent.event_type == BattleEventType.MANA_SET)
        | BattleEvent.payload_json.contains('"mana_losses"'),
    ).order_by(BattleEvent.turn_number, BattleEvent.created_at, BattleEvent.event_id))
    for kind, side, raw in rows:
        data = loads_json(raw, {})
        if not isinstance(data, dict):
            continue
        if kind == BattleEventType.MANA_SET and side in result:
            value = data.get("mana")
            if type(value) is int and 0 <= value <= MAX_MANA:
                result[side] = value
            continue
        losses = data.get("mana_losses")
        if not isinstance(losses, list):
            continue
        for item in losses:
            if not isinstance(item, dict) or item.get("side") not in ("self", "enemy"):
                continue
            key, amount = item["side"], item.get("amount")
            if type(amount) is int and 0 <= amount <= MAX_MANA:
                result[key] = max(0, result[key] - amount)
    return result
