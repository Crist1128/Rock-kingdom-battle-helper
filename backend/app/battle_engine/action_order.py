"""按行动类型、速度优先级和面板速度比较双方行动。"""

from dataclasses import dataclass
from typing import Literal

ActionKind = Literal["switch", "skill"]
OrderResult = Literal["first", "second", "manual"]


@dataclass(frozen=True)
class ActionOrderInput:
    """一次行动顺序比较所需的最小冻结事实。"""

    kind: ActionKind
    speed: int
    priority: int = 0


def compare_actions(
    left: ActionOrderInput,
    right: ActionOrderInput,
    *,
    slower_first: bool = False,
) -> OrderResult:
    """比较行动先后。切换先于技能，正优先级先于普通速度比较。"""

    if left.kind == "switch" and right.kind == "skill":
        return "first"
    if right.kind == "switch" and left.kind == "skill":
        return "second"
    if left.kind == right.kind == "switch":
        return "manual"

    if left.priority != right.priority:
        return "first" if left.priority > right.priority else "second"
    if left.speed != right.speed:
        return "first" if (left.speed > right.speed) != slower_first else "second"
    return "manual"
