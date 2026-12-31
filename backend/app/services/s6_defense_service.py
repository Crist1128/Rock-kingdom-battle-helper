"""S6 防御奖励和携带攻击附毒。使用标准精灵状态，命中补录沿用原快照。"""

from decimal import Decimal
from math import prod

from app.calculation.attack_damage import effective_power, merge_power_modifiers
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.modifier_resolver import ModifierResolver
from app.utils.json import loads_json

NET = "effect_web_ignore_resistance"
DUST = "effect_metal_dust_poison"
FIELD = "effect_force_field_once"
LOCK = "effect_same_element_only"


def attack_effects(service, event, payload, runtime, skill, actor):
    """消耗防守方一次护盾，攻击附毒按成功使用次数结算，命中段不会重复触发。"""
    from app.services.effect_operation_executor import EffectOperationExecutor
    from app.services.live_rule_service import execute_with_immunity
    from app.services.s6_skill_service import opponent

    if skill.battle_category not in ("physical", "magic"):
        return []
    target = opponent(service.db, service.require_battle(event.battle_id), actor.side)
    if not target or event.target_elf_id and target.elf_id != event.target_elf_id:
        return []
    results = []
    for item in service._active_effect_snapshot_payload(event.battle_id):
        if (
            item["effect_id"] == FIELD
            and item["owner_side"] == target.side
            and item["owner_elf_id"] == target.elf_id
        ):
            results.extend(
                service.consume_skill_modifier_effect_uses(
                    event,
                    [dict(effect_instance_id=item["instance_id"], remaining_uses=1)],
                    reason="力场护盾抵挡下一次攻击",
                )
            )
    layers = sum(
        int(Decimal(row["layers"]))
        for row in runtime.get("skill_modifier", [])
        if row.get("effect_id") == DUST
    )
    if layers:
        for _ in range(runtime["effective_use_count"]):
            results.extend(
                execute_with_immunity(
                    EffectOperationExecutor(service.db),
                    event,
                    payload,
                    [
                        dict(
                            op_type="apply_effect",
                            effect_id="effect_poison",
                            target="enemy_side",
                            layers=layers,
                        )
                    ],
                )
            )
    return results


def venom(service, event, skill, slot, modifier):
    """万毒鸩羽只取威力层和减伤，不引入本系、克制和攻防倍率。"""
    from app.services import trait_service
    from app.services.damage_event_service import DamageEventService
    from app.services.s6_skill_service import opponent

    db = service.db
    target = opponent(db, service.require_battle(event.battle_id), event.actor_side)
    if not target:
        return dict(unknown="敌方精灵未知")
    bonus = loads_json(event.payload_json, {}).get("entry_damage_bonus") or {}
    if bonus.get("trait_unknown"):
        return dict(unknown="影响万毒鸩羽的威力条件不全")
    context = DamageFormulaContext(
        battle_id=event.battle_id,
        attacker_side=event.actor_side,
        attacker_elf_id=event.actor_elf_id,
        defender_side=target.side,
        defender_elf_id=target.elf_id,
        skill_id=skill.skill_id,
        skill_category=skill.battle_category,
        skill_element_type=skill.element_type,
        base_power=slot.current_power if slot.current_power is not None else skill.base_power,
        snapshot_payload=service._active_effect_snapshot_payload(event.battle_id),
    )
    defense = DamageEventService(db)._resolve_defense_response_context(
        battle_id=event.battle_id,
        turn_number=event.turn_number,
        defender_side=target.side,
        defender_elf_id=target.elf_id,
        explicit_defense_skill_id=None,
        explicit_response_flags={},
    )
    ModifierResolver(db).resolve_formula_modifiers(context, defense)
    merge_power_modifiers(
        context,
        modifier,
        trait_service.power_multiplier(bonus),
        Decimal(str(bonus.get("power_add", 0))),
    )
    if any("damage_reduction" in item for item in context.unknown_factors):
        return dict(unknown="敌方减伤尚未确认")
    power = max(Decimal(0), effective_power(context))
    remaining = power * prod(1 - Decimal(str(n)) for n in context.damage_reductions)
    return dict(
        power=str(power),
        after_reduction=str(remaining),
        poison=int(remaining // 10),
        marks=int(remaining // 100),
        **defense,
    )
