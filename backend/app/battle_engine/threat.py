"""威胁特性的数值解析与哨兵本次入场激活确认。"""

import re
from dataclasses import dataclass

from app.battle_engine.compiler import Program
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Use


@dataclass(frozen=True)
class ThreatRule:
    """参数来自完整描述，作用时点和生命周期不由自由文本推断。"""

    speed: int
    dual_attack: int = 0
    once_per_entry: bool = False


def threat_rule(text: str) -> ThreatRule | None:
    """共用正式结算与规则清洗，赛季微调不增加特性名称分支。"""
    if match := re.fullmatch(
        r"若敌方技能足够击败自己，回合开始时自己获得速度\+(\d+)"
        r"(?:，双攻\+(\d+)%)?。", text,
    ):
        return ThreatRule(int(match[1]), int(match[2] or 0)) if int(match[1]) else None
    if match := re.fullmatch(
        r"回合开始时若敌方技能足够击败自己，自己获得速度\+(\d+)，行动后脱离。", text,
    ):
        return ThreatRule(int(match[1]), once_per_entry=True) if int(match[1]) else None
    return None


def confirm_sentry_activation(
    program: Program, use: Use, decision: Decision, *, applied: frozenset[str] = frozenset(),
) -> Use:
    """仅接受当前有效的速度奖励，实际属性与激活标志仍待正式事务共同提交。"""
    if (decision not in plan(program, use, applied).proposed
            or decision.phase != "turn_start" or not decision.change
            or decision.change.field != "speed"):
        raise ValueError("需要本次回合开始尚未接受的哨兵速度提案")
    item = next(b for b in program.branches
                if (b.definition.id, b.branch.key) == (decision.definition_id, decision.branch))
    if item.branch.operation != "threat_watch" or not item.mechanism.once_per_entry:
        raise ValueError("只有哨兵使用本次入场激活记录")
    fact = use.threat_assessment.model_copy(update={"activated_this_entry": True})
    return Use.model_validate({**use.model_dump(), "threat_assessment": fact})
