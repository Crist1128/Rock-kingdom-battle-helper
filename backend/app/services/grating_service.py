"""光栅为阵营印记。只拦截自动施加的精灵减益，手动校正表示实测结果。"""

from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.models.event import BattleEvent
from app.models.static import EffectDefinition
from app.seed.s6_effects import ensure_s6_effect
from app.services.buff_service import CUTE, ordinary_modifier, protected_buff

if TYPE_CHECKING:
    from app.services.effect_operation_executor import EffectOperationExecutor

GRATING = "effect_grating_mark"


def ensure_grating(db: Session) -> None:
    ensure_s6_effect(db, GRATING)


def blocks(definition: EffectDefinition) -> bool:
    return (
        definition.polarity == "negative"
        and not protected_buff(definition)
        and (
            ordinary_modifier(definition)
            or definition.effect_id == CUTE
            or (definition.owner_scope == "elf" and definition.category == "abnormal")
        )
    )


def absorb(
    executor: "EffectOperationExecutor",
    event: BattleEvent,
    side: str,
    definition: EffectDefinition,
    layers: int,
) -> int:
    """免疫和萌化资格先判定。双防等成组属性一次扣层，余量才进入原叠层路径。"""
    if layers <= 0 or not blocks(definition):
        return 0
    shield = executor.db.get(EffectDefinition, GRATING)
    if not shield or shield.deleted_at:
        return 0
    row = executor._find_existing_instance(
        battle_id=event.battle_id,
        definition=shield,
        owner_side=side,
        owner_elf_id=None,
        owner_skill_slot_id=None,
        field_id=None,
    )
    if not row or not row.layers:
        return 0
    before = row.layers
    consumed = min(layers, before)
    row.layers -= consumed
    row.is_active = row.layers > 0
    row.last_updated_turn = event.turn_number
    executor._create_effect_change_event(
        battle_event=event,
        definition=shield,
        instance=row,
        change_type="consume",
        layers_before=before,
        condition_branch=definition.effect_id,
        reason="grating_absorb",
    )
    return consumed
