"""跨行动计数、天气时长及替换的联合预演。"""

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.battle_engine.compiler import compile_rules
from app.battle_engine.mechanisms import Change
from app.battle_engine.planner import plan
from app.battle_engine.schema import Fact, History, Slot, Use
from app.battle_engine.weather import ActiveTarget, plan_weather
from app.core.enums import Side
from app.db.base import Base
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent
from app.models.static import ElfDefinition, SkillDefinition
from app.services.rule_history_service import attach_confirmed_effects
from app.services.rule_preview_service import capture_current_use
from app.services.weather_preview_service import weather_input

PILOT = compile_rules((Path(__file__).parents[2] / "rules/seasons/S5/pilot.2.json").read_bytes())
BLUE, SNOW, ARC = PILOT.rules.definitions[-3:]
FROST = PILOT.rules.definitions[3]
FREEZE = "effect_freeze"
MARK = "effect_starfall_mark"
WEATHER = "weather_blizzard"


def fact(key, amount, subject=FREEZE, actor="self1", side="enemy"):
    return Fact(
        event_id=key,
        actor_id=actor,
        amount=amount,
        target_id=key + "target",
        target_side=side,
        turn=1,
        kind="effect_added",
        subject=subject,
    )


def use(skill=FROST, earlier=(), gained=(), complete=True):
    return Use(
        battle_id="b",
        action_id="a",
        actor_id="self1",
        side=Side.SELF,
        form_id=SNOW.elf_ids[0] if skill == FROST else ARC.elf_ids[0],
        opponent_id="new_enemy",
        used_slot="s",
        slots=(Slot(slot_id="s", skill_id=skill.id, confirmed=True),),
        confirmed=True,
        opponent_effects=(),
        history=History(
            battle_id="b", turn=1, facts=earlier, complete=("effect_added",) if complete else ()
        ),
        confirmed_effects=gained,
    )


def test_blue_persists_after_clear_and_uses_only_own_successes():
    before = (fact("first", 2, MARK), fact("second", 2, MARK))
    change = plan(PILOT, use(BLUE, before)).proposed[0]
    assert change.target == "side:enemy" and change.change == Change(MARK, 1, "requested_layers")
    assert not plan(PILOT, use(BLUE, before[:1], (fact("current", 2, MARK),))).proposed
    assert not plan(
        PILOT,
        use(
            BLUE,
            before[:1]
            + (
                fact("team", 2, MARK, "self2"),
                fact("other", 2, MARK, side="self"),
            ),
        ),
    ).proposed
    assert plan(PILOT, use(BLUE, before, complete=False)).decisions[0].status == "unknown"


@pytest.mark.parametrize("form", SNOW.elf_ids)
def test_first_crossing_uses_only_actual_gain_and_triggers_once(form):
    before = (fact("first", 6),)
    current = fact("next", 4)
    trigger = use(earlier=before, gained=(current,)).model_copy(update={"form_id": form})
    weather = plan(PILOT, trigger).proposed[-1]
    assert weather.change == Change(WEATHER, 5, "weather_turn_ends")
    assert weather.target == "field"
    assert plan(PILOT, trigger, frozenset({weather.key})).decisions[-1].status == "duplicate"
    for past, gains in [
        (before, ()),
        (before, (fact("gain", 3),)),
        (before + (current,), (fact("more", 8),)),
    ]:
        assert len(plan(PILOT, use(earlier=past, gained=gains)).proposed) == 1
    with pytest.raises(ValueError):
        use(earlier=before, gained=before)


def weather(turn, remaining, *, holder="ordinary", immune=False, other=WEATHER):
    snapshot = BattleEffectSnapshot(
        battle_id="b",
        snapshot_id=f"s{turn}",
        turn_number=turn,
        self_active_elf_id="a",
        enemy_active_elf_id="b",
        full_snapshot_json=json.dumps(
            [
                dict(
                    instance_id="snow",
                    effect_id=other,
                    owner_scope="field",
                    category="weather",
                    is_active=True,
                    remaining_turns=remaining,
                    battle_id="b",
                )
            ]
        ),
    )
    return weather_input(
        snapshot,
        weather_id=WEATHER,
        frozen_rule=dict(
            settlement_type="end_turn",
            operation="apply_effect",
            target="both_active_elves",
            effect_id=FREEZE,
            layers=2,
        ),
        friendly=ActiveTarget(elf_id="a", form_id=holder, immune_to_original=False),
        enemy=ActiveTarget(elf_id="b", form_id="opponent", immune_to_original=immune),
    )


def test_weather_five_including_current_turn_and_no_duplicate():
    activation = plan(PILOT, use(gained=(fact("new", 10),))).proposed[-1].change
    remaining = activation.value
    for turn in range(1, 6):
        start = weather(turn, remaining)
        result = plan_weather(PILOT, start)
        assert [x.change.value for x in result.targets] == [2, 2]
        retry = plan_weather(PILOT, start, frozenset({result.key}))
        assert retry.duplicate and retry.remaining == remaining and not retry.targets
        remaining = result.remaining
    assert remaining == 0 and weather(6, remaining) is None
    assert weather(2, 4, other="weather_rain") is None
    for repeats in (0, 2, 3):
        result = plan_weather(PILOT, weather(1, 5), repeats=repeats)
        assert result.remaining == 4 and len(result.targets) == 2 * repeats


@pytest.mark.parametrize("immune", [True, False, None])
@pytest.mark.parametrize("holder", ARC.elf_ids)
def test_replace_before_ice_immunity(immune, holder):
    result = plan_weather(PILOT, weather(1, 5, holder=holder, immune=immune))
    ours, theirs = result.targets
    assert ours.change == Change(FREEZE, 2, "requested_layers")
    assert theirs.change == Change(MARK, 3, "requested_layers")
    assert theirs.owner_scope == "side" and theirs.reason == ARC.id
    assert plan_weather(PILOT, weather(1, 5, immune=True)).targets[1].change is None
    assert plan_weather(PILOT, weather(1, 5, holder=None)).targets[1].owner_scope == "unknown"


def test_actual_history_from_recorded_changes_and_voided_events():
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Battle(battle_id="b", phase="battle", turn_number=1))
        db.add(
            SkillDefinition(
                skill_id=FROST.id,
                skill_name=FROST.name,
                element_type="ice",
                skill_category="status",
                base_energy_cost=2,
            )
        )
        for elf in (SNOW.elf_ids[0], "enemy"):
            db.add(
                ElfDefinition(
                    elf_id=elf,
                    elf_name=elf,
                    avatar="",
                    element_types_json="[]",
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                )
            )
        db.flush()
        for side, elf in (("self", SNOW.elf_ids[0]), ("enemy", "enemy")):
            db.add(
                BattleElfState(
                    state_id=side + "1",
                    battle_id="b",
                    side=side,
                    elf_id=elf,
                    elf_name=elf,
                    avatar="",
                    panel_stats_json="{}",
                    is_active_elf=True,
                )
            )
        db.add(
            BattleSkillSlot(
                slot_id="s",
                battle_id="b",
                side="self",
                elf_id=SNOW.elf_ids[0],
                slot_index=0,
                skill_id=FROST.id,
            )
        )

        def add(key, before, after, kind="apply", voided=False):
            db.add(
                BattleEvent(
                    event_id=key,
                    battle_id="b",
                    turn_number=1,
                    actor_side="self",
                    actor_elf_id=SNOW.elf_ids[0],
                    skill_id=FROST.id,
                    skill_confirmed=True,
                    is_voided=voided,
                    event_type="skill_use",
                )
            )
            db.flush()
            db.add(
                EffectChangeEvent(
                    event_id=key + "-delta",
                    battle_id="b",
                    battle_event_id=key,
                    turn_number=1,
                    change_type=kind,
                    effect_id=FREEZE,
                    target_side="enemy",
                    target_elf_id="enemy",
                    owner_scope="elf",
                    layers_before=before,
                    layers_after=after,
                )
            )
            db.flush()

        add("first", None, 6)
        add("void", None, 5, voided=True)
        add("immune", 6, 6, "stack")
        add("weather", 6, 8, "settlement_stack")
        add("clear", 8, 0, "clear")
        before = capture_current_use(
            db,
            battle_id="b",
            side=Side.SELF,
            action_id="second",
            used_slot="s",
            confirmed=True,
            effect_history_complete=True,
        )
        assert [x.amount for x in before.history.facts] == [6]
        add("second", 1, 5, "stack")
        current = attach_confirmed_effects(db, before, "second")
        assert plan(PILOT, current).proposed[-1].change == Change(WEATHER, 5, "weather_turn_ends")
        with pytest.raises(ValueError):
            attach_confirmed_effects(db, before, "void")
        assert not db.dirty and not db.new
