"""天气状态写入和引电结算。复用状态事件与伤害结算，按当前形态判定免疫。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.weather_rules import INDUCTION, bundled_effects
from app.core.element_aliases import element_type_matches
from app.data_pipeline.effects.importer import import_effect_definitions
from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition
from app.utils.json import loads_json


def ensure_definitions(db: Session) -> None:
    """首次开战或旧对局首次使用时只补缺失记录，不覆盖数据包。"""
    rows = bundled_effects()
    known = set(db.scalars(select(EffectDefinition.effect_id).where(
        EffectDefinition.effect_id.in_([row["effect_id"] for row in rows])
    )))
    missing = [r for r in rows if r["effect_id"] not in known]
    if missing and import_effect_definitions(db, missing)["errors"]:
        raise ValueError("天气状态定义不可用")


def induction_target(
    db: Session, battle_id: str, side: str, elf_id: str,
) -> tuple[list[str], str | None]:
    state = db.scalar(select(BattleElfState).where(
        BattleElfState.battle_id == battle_id, BattleElfState.side == side,
        BattleElfState.elf_id == elf_id, BattleElfState.deleted_at.is_(None),
    ))
    if not state or state.is_defeated or state.current_hp_percent == 0:
        return [], "目标不在场或已力竭"
    form = db.get(ElfDefinition, state.runtime_form_elf_id or state.elf_id)
    types = loads_json(form.element_types_json, []) if form else []
    if not isinstance(types, list) or not types:
        return [], "目标当前系别未知"
    if any(element_type_matches(t, "electric") for t in types):
        return types, "电系免疫引电"
    return types, None


def discharge(
    db: Session, instance: BattleEffectInstance, event: BattleEvent, types: list[str],
) -> dict | None:
    """达到阈值时只造成一次伤害。额外层数不放大伤害，结算清空全部层。"""
    if instance.effect_id != INDUCTION or not instance.is_active or instance.layers < 2:
        return None
    from app.services.turn_settlement_service import TurnSettlementService

    definition = db.get(EffectDefinition, INDUCTION)
    rule = loads_json(definition.resource_modifier_json, {})
    return TurnSettlementService(db)._settle_status_damage(
        battle=db.get(Battle, instance.battle_id), turn_number=event.turn_number,
        instance=instance, definition=definition, settlement_phase="induction",
        resource_rule=dict(rule, defender_element_types=types, induction_source=event.event_id),
    )
