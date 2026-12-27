"""选择技能被特性追加完整使用时的安全调度计划。"""

from dataclasses import dataclass
from typing import Literal

from app.battle_engine.conditions import MissingFact
from app.battle_engine.schema import Use


@dataclass(frozen=True)
class ChoiceRepeatStep:
    """一项待执行的额外技能使用，费用与效果都需要独立结算。"""

    action_id: str
    use_index: int
    choice_id: str
    option_id: str
    original_option_id: str
    cost_is_independent: bool = True
    requires_refreshed_snapshot: bool = True


def prepare_choice_repeats(
    use: Use,
    *,
    choice_id: str,
    option_ids: tuple[str, str],
    mode: Literal["same", "opposite"],
    extra_uses: int,
) -> tuple[ChoiceRepeatStep, ...]:
    """为有求必应或一意孤行准备额外使用，不复用过期战场快照。"""
    if use.trigger != "skill" or use.skill_completion != "completed":
        raise MissingFact("选择技能必须先确认整次使用成功")
    if len(set(option_ids)) != 2 or not choice_id:
        raise ValueError("选择技能需要唯一的两个选项")
    if extra_uses not in (1, 2):
        raise ValueError("当前仅支持一次或两次额外选择使用")
    if use.choices is None:
        raise MissingFact("本次选择技能的选项尚未确认")
    selected = [row.option_id for row in use.choices if row.choice_id == choice_id]
    if len(selected) != 1:
        raise ValueError("选择记录缺失或重复")
    original = selected[0]
    if original not in option_ids:
        raise ValueError("已选选项不属于该选择技能")
    other = option_ids[1] if original == option_ids[0] else option_ids[0]
    option = original if mode == "same" else other
    return tuple(
        ChoiceRepeatStep(
            action_id=use.action_id,
            use_index=use.use_index + index,
            choice_id=choice_id,
            option_id=option,
            original_option_id=original,
        )
        for index in range(1, extra_uses + 1)
    )
