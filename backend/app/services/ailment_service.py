"""技能异常的系别免疫与旧公共包状态定义兼容。"""

from sqlalchemy.orm import Session

from app.battle_engine.trait_growth import STATUS_TYPES
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type
from app.models.battle import Battle
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition
from app.services.return_service import active_states
from app.utils.json import dumps_json, loads_json

IMMUNITIES = dict(STATUS_TYPES.values())


def effective_definition(definition: EffectDefinition) -> EffectDefinition:
    """仅适配已知旧版寄生，不修改原数据包、用户自定义规则或已保存的伤害记录。"""
    if (definition.effect_id != "effect_leech_seed"
            or definition.data_version != "p0_manual_20260529"
            or (definition.stack_rule, definition.max_layers) not in {
                ("replace", 1), ("add_layers", 3),
            }):
        return definition
    rule = loads_json(definition.resource_modifier_json, {})
    if not isinstance(rule, dict) or rule.get("percent_per_layer") != (
        0.06 if definition.max_layers == 1 else 0.02
    ):
        return definition
    view = EffectDefinition(**{
        col.key: getattr(definition, col.key) for col in EffectDefinition.__table__.columns
    })
    view.max_layers = 99
    view.stack_rule = "add_layers"
    view.resource_modifier_json = dumps_json(dict(rule, percent_per_layer=0.02))
    return view


def opponent_immune(
    db: Session, event: BattleEvent, payload: dict, effect_id: str,
) -> bool | None:
    """手动实测中毒优先，其余按在场形态双系判断。资料不全不推定可施加。"""
    battle = db.get(Battle, event.battle_id)
    side = "enemy" if event.actor_side == "self" else "self"
    target = active_states(db, battle).get(side) if battle else None
    if not target or (event.target_elf_id and event.target_side == side
                      and target.elf_id != event.target_elf_id):
        return None
    value = payload.get("target_poison_immunity")
    if effect_id == "effect_poison" and isinstance(value, bool):
        return value
    form = db.get(ElfDefinition, target.runtime_form_elf_id or target.elf_id)
    types = loads_json(form.element_types_json, []) if form else []
    if not isinstance(types, list) or not types:
        return None
    elements = [canonical_element_type(t) for t in types]
    if IMMUNITIES[effect_id] in elements:
        return True
    return False if all(t in ELEMENT_ALIASES.values() for t in elements) else None
