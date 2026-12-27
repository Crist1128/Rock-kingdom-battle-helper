"""已确认技能的定点替换。原技能强化记录仍归原持有者与原技能。"""

from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Slot, Use


def replace_responded_skill(
    program: Program, use: Use, opponent: Use, decision: Decision,
) -> Use:
    """同时核对双边冻结身份、回合及事件。新招不继承旧槽临时面板。"""
    if (decision not in plan(program, use).proposed or not decision.change
            or decision.change.unit != "replace_responded_skill"):
        raise ValueError("缺少当前有效的被应对技能替换提案")
    if (use.battle_id != opponent.battle_id or use.opponent_id != opponent.actor_id
            or use.actor_id != opponent.opponent_id or use.side == opponent.side):
        raise ValueError("两侧冻结输入不属于同一对局的对应双方")
    if not use.history or not opponent.history or use.history.turn != opponent.history.turn:
        raise MissingFact("需确认双方同一实际回合的槽位快照")
    action = use.opponent_action
    if not action or action.action_id != opponent.action_id or not opponent.confirmed:
        raise MissingFact("敌方冻结行动与当前被应对事件不符")
    slot_id, skill_id = decision.change.related_slots
    old = next((s for s in opponent.slots if s.slot_id == slot_id), None)
    if not old or not old.confirmed or old.skill_id != skill_id or opponent.used_slot != slot_id:
        raise MissingFact("被应对原槽已变化或未确认，不能覆盖当前新技能")
    basis = next(d.provenance.basis for d in program.rules.definitions
                 if d.id == decision.change.field and d.kind == "skill")
    replacement = Slot(slot_id=slot_id, skill_id=decision.change.field,
                       power=basis.power, energy=basis.energy, confirmed=True)
    return opponent.model_copy(update={"slots": tuple(
        replacement if s.slot_id == slot_id else s for s in opponent.slots
    )})
