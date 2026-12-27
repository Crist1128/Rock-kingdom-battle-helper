"""选择技能额外完整使用的顺序、费用次数与快照边界。"""

import pytest

from app.api.v1.endpoints.rule_preview import preview_choice_repeat
from app.battle_engine.choice_repeat import prepare_choice_repeats
from app.battle_engine.conditions import MissingFact
from app.battle_engine.schema import ChoiceSelection
from app.schemas.rule_preview import ChoiceRepeatPreviewIn
from app.tests.test_supplement_rules import use_with


def _selected_use(*, completed: str | None = "completed"):
    use = use_with(
        choices=(ChoiceSelection(choice_id="choice", option_id="left"),),
        skill_completion=completed,
    )
    return use


def test_opposite_choice_adds_one_independently_paid_use():
    steps = prepare_choice_repeats(
        _selected_use(),
        choice_id="choice",
        option_ids=("left", "right"),
        mode="opposite",
        extra_uses=1,
    )

    assert [(step.use_index, step.option_id) for step in steps] == [(2, "right")]
    assert steps[0].cost_is_independent and steps[0].requires_refreshed_snapshot


def test_same_choice_adds_two_independently_paid_uses():
    steps = prepare_choice_repeats(
        _selected_use(),
        choice_id="choice",
        option_ids=("left", "right"),
        mode="same",
        extra_uses=2,
    )

    assert [(step.use_index, step.option_id) for step in steps] == [
        (2, "left"),
        (3, "left"),
    ]


def test_choice_repeat_rejects_unknown_or_unfinished_primary_action():
    with pytest.raises(MissingFact):
        prepare_choice_repeats(
            _selected_use(completed="unknown"),
            choice_id="choice",
            option_ids=("left", "right"),
            mode="same",
            extra_uses=1,
        )


def test_read_only_endpoint_returns_choice_repeat_schedule():
    result = preview_choice_repeat(
        ChoiceRepeatPreviewIn(
            use=_selected_use(),
            choice_id="choice",
            option_ids=("left", "right"),
            mode="same",
            extra_uses=2,
        )
    )

    assert result.status == "planned"
    assert [step.use_index for step in result.steps] == [2, 3]
    assert all(step.requires_refreshed_snapshot for step in result.steps)
