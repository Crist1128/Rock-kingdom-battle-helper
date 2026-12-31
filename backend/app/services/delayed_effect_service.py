"""下一回合才施加的眩晕和力场护盾。只消费成功出招时已冻结的预约。"""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import EventSource
from app.models.battle import Battle
from app.models.event import BattleEvent
from app.seed.s6_effects import ensure_s6_effect
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import precedes, valid_return_sources
from app.services.return_service import active_states
from app.services.s6_defense_service import FIELD
from app.utils.json import dumps_json, loads_json


def apply_due_stuns(db: Session, battle: Battle, end: BattleEvent) -> list[dict]:
    """在返场、换人和旧时限递减之后执行一次，独立关联出招与回合末。"""
    active = active_states(db, battle)
    rows = db.scalars(select(BattleEvent).where(
        BattleEvent.battle_id == battle.battle_id,
        BattleEvent.turn_number.in_((end.turn_number, battle.turn_number)),
        BattleEvent.event_type.in_(("skill_use", "damage", "combo_damage", "switch_elf")),
        BattleEvent.is_voided.is_(False), BattleEvent.deleted_at.is_(None),
    ).order_by(BattleEvent.created_at)).all()
    switches = [r for r in rows if r.event_type == "switch_elf" and valid_return_sources(db, r)]
    results = []
    for row in rows:
        if not row.skill_confirmed or row.turn_number != end.turn_number:
            continue
        data = loads_json(row.payload_json, {})
        records = data.get("live_rule_results", []) + (data.get("rule_execution") or {}).get(
            "results", [],
        )
        records += (data.get("effect_operation_results") or []) + (
            data.get("post_damage_effect_operation_results") or []
        )
        due = next((
            item for item in records if isinstance(item, dict)
            and item.get("operation") in ("schedule_stun", "schedule_field")
            and item.get("status") == "executed" and item.get("due_turn") == battle.turn_number
        ), None)
        if not due:
            continue
        shield = due["operation"] == "schedule_field"
        side = due.get("side") if shield else row.actor_side
        owner = due.get("elf_id") if shield else row.actor_elf_id
        state = active.get(side)
        if not state or state.elf_id != owner or any(
            switch.actor_side == side and precedes(
                row, switch.turn_number, switch.action_order, switch.created_at,
            ) for switch in switches
        ):
            results.append(dict(source_event_id=row.event_id, status="skipped",
                                reason="已换下、返场或力竭"))
            continue
        if shield:
            ensure_s6_effect(db, FIELD)
        effect_id = FIELD if shield else "effect_stun"
        payload = dict(trigger_type="delayed_field" if shield else "delayed_stun",
                       effect_id=effect_id,
                       source_event_id=row.event_id, turn_end_event_id=end.event_id)
        child = BattleEvent(
            event_id=f"event_{uuid4().hex}", battle_id=battle.battle_id,
            event_type="effect_trigger", turn_number=battle.turn_number,
            actor_side=state.side, actor_elf_id=state.elf_id, skill_id=row.skill_id,
            target_side=state.side, target_elf_id=state.elf_id,
            source=EventSource.SYSTEM_CALCULATED, payload_json=dumps_json(payload),
        )
        db.add(child)
        db.flush()
        result, = EffectOperationExecutor(db).execute_operations_for_event(child, [
            dict(op_type="apply_effect", effect_id=effect_id, target="actor",
                 layers=1, remaining_turns=1),
        ])
        child.payload_json = dumps_json(dict(payload, effect_operation_results=[result]))
        results.append(dict(source_event_id=row.event_id, event_id=child.event_id,
                            status=result["status"]))
    return results
