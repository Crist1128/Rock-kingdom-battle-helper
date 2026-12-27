"""面板速度和已确认行动优先级的纯函数。"""

from app.battle_engine.action_order import ActionOrderInput, compare_actions


def compare_panel_speed(self_speed: int, enemy_speed: int) -> str:
    """
    比较双方未受状态影响的面板速度。

    Returns:
        str: self_first、enemy_first 或 speed_tie。
    """
    if self_speed > enemy_speed:
        return "self_first"
    if self_speed < enemy_speed:
        return "enemy_first"
    return "speed_tie"


def compare_action_speed(
    self_speed: int,
    enemy_speed: int,
    *,
    self_priority: int = 0,
    enemy_priority: int = 0,
    self_is_switch: bool = False,
    enemy_is_switch: bool = False,
    slower_first: bool = False,
) -> str:
    """比较本回合行动，切换优先于技能，优先级再决定速度层级。"""

    result = compare_actions(
        ActionOrderInput(
            kind="switch" if self_is_switch else "skill",
            speed=self_speed,
            priority=self_priority,
        ),
        ActionOrderInput(
            kind="switch" if enemy_is_switch else "skill",
            speed=enemy_speed,
            priority=enemy_priority,
        ),
        slower_first=slower_first,
    )
    return {
        "first": "self_first",
        "second": "enemy_first",
        "manual": "manual_confirmation",
    }[result]
