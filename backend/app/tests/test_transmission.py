"""传动规则的只读预演测试。"""

from app.api.v1.endpoints.rule_preview import preview_transmission_rule
from app.battle_engine.schema import Slot, TransmissionSlot, TransmissionSnapshot, Use
from app.battle_engine.transmission import (
    ability_transmission_layers,
    apply_transmission_to_use,
    preview_transmission,
    skill_transmission_layers,
)
from app.models.battle import BattleSkillSlot
from app.models.event import BattleEvent
from app.services.event_replay_service import EventReplayService
from app.utils.json import dumps_json


def transmission(*layers: int, locked: int | None = None) -> TransmissionSnapshot:
    return TransmissionSnapshot(
        slots=tuple(
            TransmissionSlot(
                slot_id=slot_id,
                skill_id=f"skill_{slot_id}",
                layers=layer,
                locked=index == locked,
            )
            for index, (slot_id, layer) in enumerate(zip("abcd", layers, strict=True))
        )
    )


def test_transmission_without_layers_keeps_order_and_exhausts():
    result = preview_transmission(transmission(0, 0, 0, 0))

    assert result.final_slots == result.initial.slots
    assert result.steps == ()
    assert result.exhausted is True


def test_single_first_slot_moves_down_one_position():
    result = preview_transmission(transmission(1, 0, 0, 0))

    assert [slot.slot_id for slot in result.final_slots] == ["b", "a", "c", "d"]
    assert result.steps[0].mask == "1000"
    assert result.exhausted is True


def test_three_adjacent_slots_follow_guide_mask():
    result = preview_transmission(transmission(1, 1, 1, 0))

    assert [slot.slot_id for slot in result.final_slots] == ["d", "a", "b", "c"]
    assert result.steps[0].mask == "1110"


def test_example_with_multiple_layers_repeats_until_zero():
    result = preview_transmission(transmission(2, 1, 1, 0))

    assert [
        [*step.after_slot_ids] for step in result.steps
    ] == [["d", "a", "b", "c"], ["d", "b", "a", "c"]]
    assert result.steps[-1].remaining_layers == (0, 0, 0, 0)
    assert result.exhausted is True


def test_apply_transmission_reorders_use_without_changing_skill_slots():
    use = Use(
        battle_id="battle",
        action_id="turn1.action1",
        side="self",
        actor_id="actor",
        opponent_id="opponent",
        form_id="elf",
        used_slot="a",
        confirmed=True,
        slots=tuple(
            Slot(slot_id=slot_id, skill_id=f"skill_{slot_id}", power=10, confirmed=True)
            for slot_id in "abcd"
        ),
    )
    result = preview_transmission(transmission(1, 0, 0, 0))

    updated = apply_transmission_to_use(use, result)

    assert [slot.slot_id for slot in updated.slots] == ["b", "a", "c", "d"]
    assert updated.used_slot == "a"
    assert [slot.skill_id for slot in updated.slots] == [
        "skill_b",
        "skill_a",
        "skill_c",
        "skill_d",
    ]
    assert [slot.slot_id for slot in use.slots] == ["a", "b", "c", "d"]


def test_locked_or_main_axis_stays_fixed_while_other_three_slots_move():
    locked = preview_transmission(transmission(1, 1, 0, 0, locked=0))
    main_axis = preview_transmission(
        TransmissionSnapshot(
            slots=transmission(1, 1, 0, 0).slots,
            main_axis_slot_id="a",
        )
    )

    assert [slot.slot_id for slot in locked.final_slots] == ["a", "c", "b", "d"]
    assert locked.steps[0].mask == "0100"
    assert locked.exhausted is True
    assert [slot.slot_id for slot in main_axis.final_slots] == ["a", "c", "b", "d"]
    assert main_axis.steps[0].mask == "0100"
    assert main_axis.exhausted is True


def test_rule_preview_endpoint_returns_serializable_explanation():
    response = preview_transmission_rule(transmission(1, 0, 0, 0))

    assert response.final_slots[0].slot_id == "b"
    assert response.steps[0].after_slot_ids == ("b", "a", "c", "d")
    assert response.model_dump(mode="json")["exhausted"] is True


def test_transmission_layers_parse_skill_text_and_slot_scoped_ability():
    assert skill_transmission_layers("造成物伤，传动1，额外传动2") == 1
    ability = "1号和2号位技能获得传动1和威力+30。"
    assert ability_transmission_layers(ability, 0) == 1
    assert ability_transmission_layers(ability, 1) == 1
    assert ability_transmission_layers(ability, 2) == 0
    assert ability_transmission_layers("1号位技能获得迅捷和传动1。", 0) == 1


def test_event_replay_restores_turn_start_slot_order():
    slots = {
        f"slot_{index}": BattleSkillSlot(
            slot_id=f"slot_{index}",
            battle_id="battle",
            side="self",
            elf_id="elf",
            slot_index=index,
            skill_id=f"skill_{index}",
        )
        for index in range(4)
    }
    event = BattleEvent(
        event_id="turn_start_event",
        battle_id="battle",
        turn_number=1,
        event_type="turn_start",
        payload_json=dumps_json(
            {
                "turn_start_transmission": [
                    {
                        "status": "applied",
                        "final_order": ["slot_1", "slot_0", "slot_2", "slot_3"],
                    }
                ]
            }
        ),
    )

    assert EventReplayService._apply_turn_start_slot_order(slots, event) is True
    assert [slots[f"slot_{index}"].slot_index for index in range(4)] == [1, 0, 2, 3]
