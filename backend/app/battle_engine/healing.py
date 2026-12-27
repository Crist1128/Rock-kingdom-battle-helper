"""治疗替换的纯流程。保留原始请求量，不能先按缺血量截断再结算反转。"""

from dataclasses import dataclass

from pydantic import Field

from app.battle_engine.planner import Decision, Plan
from app.battle_engine.schema import Frozen, Identifier


class HealingInversion(Frozen):
    battle_id: Identifier
    target_id: Identifier
    turn: int = Field(strict=True, ge=1)
    multiplier: int = Field(strict=True, ge=1)
    source_key: Identifier


@dataclass(frozen=True)
class HealingResult:
    recovered: int
    overheal: int
    damage: int
    hp_after: int


def accept_healing_inversion(result: Plan, decision: Decision) -> HealingInversion:
    """只能接受当前冻结行动中有效且已完成的治疗替换提案。"""
    if (decision not in result.proposed or not decision.change
            or decision.change.unit != "invert_healing_this_turn"
            or result.before.history is None or not decision.target):
        raise ValueError("缺少有效的本回合治疗替换提案")
    return HealingInversion(battle_id=result.before.battle_id, target_id=decision.target,
                            turn=result.before.history.turn, multiplier=decision.change.value,
                            source_key=decision.key)


def resolve_healing(
    *, battle_id: str, target_id: str, turn: int, hp: int, maximum: int,
    requested: int, inversions: tuple[HealingInversion, ...] = (),
) -> HealingResult:
    """仅处理指定对局、对象及实际回合，重复来源不重复翻倍。"""
    if (any(type(n) is not int for n in (turn, hp, maximum, requested))
            or turn < 1 or maximum < 1 or not 0 <= hp <= maximum or requested < 0):
        raise ValueError("治疗输入需要合法的回合、生命和非负整数请求量")
    unique = {}
    for row in inversions:
        if row.source_key in unique and unique[row.source_key] != row:
            raise ValueError("同一治疗替换来源有冲突记录")
        unique[row.source_key] = row
    active = [r for r in unique.values()
              if (r.battle_id, r.target_id, r.turn) == (battle_id, target_id, turn)]
    if len(active) > 1:
        raise ValueError("多个治疗替换同时生效，需确认覆盖或叠加顺序")
    if active:
        damage = requested * active[0].multiplier
        return HealingResult(0, 0, damage, max(0, hp - damage))
    recovered = min(requested, maximum - hp)
    return HealingResult(recovered, requested - recovered, 0, hp + recovered)
