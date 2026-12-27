"""确认伤害前施加尝试。只保存阶段证据，不直接改变正式状态或技能永久数值。"""

from app.battle_engine.compiler import Program
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import PreDamageEffect, Use
from app.services.data_packages.archive import digest, encode


def confirm_pre_damage_effect(
    program: Program, use: Use, decision: Decision, *, event_id: str, added_layers: int,
    applied: frozenset[str] = frozenset(),
) -> Use:
    """同一使用只确认一次，明确零层为失败，返回新快照而不修改原输入。"""
    if (decision not in plan(program, use, applied).proposed or not decision.change
            or decision.change.unit != "request_before_damage_layers"):
        raise ValueError("需要本次尚未确认的伤害前施加提案")
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    definition = next(d for d in program.rules.definitions if d.id == slot.skill_id)
    result = PreDamageEffect(
        season=program.rules.season, version=program.rules.version,
        definition_digest=digest(encode(definition.model_dump(mode="json"))),
        event_id=event_id, battle_id=use.battle_id,
        action_id=use.action_id, use_index=use.use_index, turn=use.history.turn,
        actor_id=use.actor_id, target_id=decision.target, slot_id=slot.slot_id,
        skill_id=slot.skill_id, effect_id=decision.change.field,
        requested_layers=decision.change.value, added_layers=added_layers,
    )
    return Use.model_validate({**use.model_dump(),
                              "pre_damage_effects": (*use.pre_damage_effects, result)})
