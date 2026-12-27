from app.battle_engine.action_order import ActionOrderInput, compare_actions
from app.calculation.speed_calculator import compare_action_speed


def test_switch_resolves_before_skill_even_against_skill_priority() -> None:
    assert compare_actions(
        ActionOrderInput(kind="switch", speed=1),
        ActionOrderInput(kind="skill", speed=9999, priority=3),
    ) == "first"


def test_positive_priority_beats_any_speed_and_higher_priority_wins() -> None:
    assert compare_actions(
        ActionOrderInput(kind="skill", speed=1, priority=1),
        ActionOrderInput(kind="skill", speed=9999),
    ) == "first"
    assert compare_actions(
        ActionOrderInput(kind="skill", speed=1, priority=3),
        ActionOrderInput(kind="skill", speed=9999, priority=2),
    ) == "first"


def test_equal_priority_uses_speed_and_ties_require_manual_confirmation() -> None:
    assert compare_actions(
        ActionOrderInput(kind="skill", speed=201),
        ActionOrderInput(kind="skill", speed=200),
    ) == "first"
    assert compare_actions(
        ActionOrderInput(kind="skill", speed=200),
        ActionOrderInput(kind="skill", speed=200),
    ) == "manual"


def test_negative_priority_is_below_normal_priority() -> None:
    assert compare_actions(
        ActionOrderInput(kind="skill", speed=9999, priority=-1),
        ActionOrderInput(kind="skill", speed=1),
    ) == "second"


def test_two_switches_require_manual_order() -> None:
    assert compare_actions(
        ActionOrderInput(kind="switch", speed=300),
        ActionOrderInput(kind="switch", speed=200),
    ) == "manual"


def test_speed_calculator_exposes_confirmed_action_priority() -> None:
    assert compare_action_speed(1, 9999, slower_first=True) == "self_first"
    assert compare_action_speed(1, 9999, enemy_priority=1, slower_first=True) == "enemy_first"
    assert compare_action_speed(1, 9999, enemy_is_switch=True, slower_first=True) == "enemy_first"
    assert compare_action_speed(1, 9999, self_priority=1) == "self_first"
    assert compare_action_speed(9999, 1, self_priority=-1) == "enemy_first"
    assert compare_action_speed(200, 200) == "manual_confirmation"
    assert compare_action_speed(1, 9999, self_is_switch=True) == "self_first"
