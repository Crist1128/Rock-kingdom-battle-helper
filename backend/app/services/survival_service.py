"""回合内致命伤害保护，复用统一效果实例和变更事件。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.battle import BattleElfState
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition
from app.services.event_dependency_service import EventDependencies

SURVIVAL = "effect_skill_survive_lethal_turn"


def active(db: Session, state: BattleElfState, turn: int) -> BattleEffectInstance | None:
    """过期、换下、死亡及来源作废均不能继续保护，不消费使用次数。"""
    if state.is_defeated or not state.is_active_elf:
        return None
    rows = db.scalars(select(BattleEffectInstance).where(
        BattleEffectInstance.battle_id == state.battle_id,
        BattleEffectInstance.effect_id == SURVIVAL,
        BattleEffectInstance.owner_scope == "elf",
        BattleEffectInstance.owner_side == state.side,
        BattleEffectInstance.owner_elf_id == state.elf_id,
        BattleEffectInstance.applied_turn == turn,
        BattleEffectInstance.layers > 0,
        BattleEffectInstance.is_active.is_(True),
        BattleEffectInstance.deleted_at.is_(None),
    )).all()
    if not rows:
        return None
    graph = EventDependencies.load(db, state.battle_id)
    invalid = graph.invalid_ids()
    return next((row for row in rows if row.source_event_id in graph.events
                 and row.source_event_id not in invalid), None)


def clamp(db: Session, state: BattleElfState, turn: int, after: int) -> tuple[int, dict | None]:
    """只修正推算的伤害结果，调用方优先保留玩家明确录入的剩余生命。"""
    if after > 0:
        return after, None
    row = active(db, state, turn)
    if row is None:
        return after, None
    return 1, dict(effect_id=SURVIVAL, effect_instance_id=row.instance_id,
                   source_event_id=row.source_event_id, hp_after=1)


def expire(db: Session, event: BattleEvent) -> list[dict]:
    """真实回合末扣除一次，与双向光速、陨落的重复次数无关。"""
    from app.services.effect_operation_executor import EffectOperationExecutor

    definition = db.get(EffectDefinition, SURVIVAL)
    if definition is None:
        return []
    results = []
    for row in db.scalars(select(BattleEffectInstance).where(
        BattleEffectInstance.battle_id == event.battle_id,
        BattleEffectInstance.effect_id == SURVIVAL,
        BattleEffectInstance.applied_turn <= event.turn_number,
        BattleEffectInstance.is_active.is_(True),
        BattleEffectInstance.deleted_at.is_(None),
    )):
        before = row.layers
        row.layers, row.is_active, row.remaining_turns = 0, False, 0
        row.last_updated_turn = event.turn_number
        EffectOperationExecutor(db)._create_effect_change_event(
            battle_event=event, definition=definition, instance=row,
            change_type="expire", layers_before=before, condition_branch=None,
            reason="survival_real_turn_end",
        )
        results.append(dict(effect_id=SURVIVAL, effect_instance_id=row.instance_id,
                            status="expired"))
    return results
