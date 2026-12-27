"""验证月陨星与木桶戏法的局内解除时点。"""

from app.battle_engine.hidden_information import (
    HiddenInformationState,
    resolve_hidden_information,
)
from app.battle_engine.rule_facts import ReactionFact


def _event(kind: str, *, event_id: str = "event", owner_id: str = "elf") -> ReactionFact:
    return ReactionFact(
        event_id=event_id,
        owner_id=owner_id,
        kind=kind,
        subject="actor",
        subject_id=owner_id,
    )


def test_own_completed_action_clears_hidden_information():
    state = HiddenInformationState("effect_moonfall", "elf", "apply")

    result = resolve_hidden_information(state, _event("own_action_finished"))

    assert not result.state.active
    assert result.removed_by_event_id == "event"


def test_enemy_attack_clears_hidden_information_without_damage_amount():
    state = HiddenInformationState("effect_wooden_barrel", "elf", "apply")

    result = resolve_hidden_information(state, _event("attack_received"))

    assert not result.state.active
    assert "受到敌方技能攻击" in result.reason


def test_other_event_or_other_owner_does_not_clear_hidden_information():
    state = HiddenInformationState("effect_moonfall", "elf", "apply")

    unrelated = resolve_hidden_information(state, _event("damage_received"))
    other_owner = resolve_hidden_information(
        state, _event("attack_received", owner_id="other")
    )

    assert unrelated.state.active and unrelated.removed_by_event_id is None
    assert other_owner.state.active and other_owner.removed_by_event_id is None
