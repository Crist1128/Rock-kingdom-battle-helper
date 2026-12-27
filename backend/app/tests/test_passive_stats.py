"""持续特性即时重算、快照冻结与候选结果回归。"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.battle_engine.attack import preview_attack
from app.battle_engine.compiler import compile_rules
from app.battle_engine.conditions import MissingFact
from app.battle_engine.passive_stats import passive_stat_rule
from app.battle_engine.planner import plan
from app.battle_engine.schema import ActionFacts
from app.calculation.modifier_resolver import ModifierResolver
from app.data_pipeline.rocom.season_rules import infer
from app.models.battle import BattleElfState
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.schemas.event import DamageEventCreate
from app.services.damage_event_service import DamageEventService
from app.services.passive_stat_service import capture, pair
from app.tests import test_core_default_skill as core
from app.tests.test_core_default_skill import (
    _elf_state,
    _review_battle,
    _review_four,
)
from app.tests.test_season_rules import _attack, _context, _use
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory

ENERGY = "每有1能量，获得双防+10%。"
COST = "总技能能耗小于4时，自己获得双防+80%。"
OWN = "己方队伍中每有1只力竭的精灵，自己获得双攻+30%。"
BOTH = "双方队伍中每有1只力竭的精灵，自己获得双攻+30%。"
STARS = "敌方每有1层星陨印记，自己获得物防+10%。"
FOCUS = "入场时，获得物攻+100%，每次行动后-20%。"


def test_focus_extra_uses_and_linked_damage_count_one_action(session_factory):
    from app.schemas.battle import EndTurnInput
    from app.services.return_service import OVERLOAD

    with session_factory() as db:
        battle, service, cast, _ = _review_battle(db, FOCUS)
        skill = db.get(SkillDefinition, "skill_attack")
        skill.raw_description, skill.skill_category = OVERLOAD, "status"
        db.commit()
        cast()
        service.end_turn("review", EndTurnInput())
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 100
        skill.raw_description, skill.skill_category = "造成物伤。", "physical"
        actor.energy = 10
        db.commit()
        result = cast()
        assert result["skill_runtime"]["effective_use_count"] == 2
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 80
        action = db.scalars(select(BattleEvent).where(
            BattleEvent.event_type == "skill_use", BattleEvent.turn_number == 2,
        )).one()
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self",
            defender_side="enemy", defender_elf_id="elf_enemy", skill_id="skill_attack",
            skill_confirmed=True, action_event_id=action.event_id, damage_value=20,
            damage_display_type="single_damage", sync_observation=False,
        ))
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 80


def test_focus_separate_combo_finishes_only_on_last_segment(session_factory):
    with session_factory() as db:
        battle, _, cast, _ = _review_battle(db, FOCUS)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        first = cast(hit_index=1, hit_count=2)
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 100
        second = cast(hit_index=2, hit_count=2)
        assert first["action_event_id"] == second["action_event_id"]
        assert second["entry_damage_bonus"]["conditional_trait_stats"][0]["percent"] == 100
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 80


def test_focus_unconfirmed_legacy_action_is_unknown(session_factory):
    with session_factory() as db:
        battle, _, cast, _ = _review_battle(db, FOCUS)
        cast()
        event = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "skill_use"))
        event.skill_confirmed = False
        db.flush()
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        assert capture(db, battle, actor, [], role="attacker")["status"] == "unknown"


def test_focus_decrements_per_action_freezes_and_resets_on_return(session_factory):
    from app.schemas.battle import SwitchElfInput
    from app.schemas.event import BattleEventVoidInput

    with session_factory() as db:
        battle, service, cast, effects = _review_battle(db, FOCUS)
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 100
        frozen = []
        for expected in (100, 80, 60, 40, 20, 0, 0):
            actor.energy = 10
            data = cast()
            row = data["entry_damage_bonus"]["conditional_trait_stats"][0]
            assert row["percent"] == expected
            assert row["stat"] == "physical_attack"
            frozen.append(row)
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 0
        assert _resolve(db, [frozen[0]])[0].stat_stage_multiplier == Decimal(2)
        assert _resolve(db, [frozen[0]], "magic")[0].stat_stage_multiplier == Decimal(1)
        service.switch_elf("review", SwitchElfInput(side="self", elf_id="elf_self"))
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 100
        actor.energy = 10
        cast()
        event = db.scalars(select(BattleEvent).where(
            BattleEvent.event_type == "skill_use",
        ).order_by(BattleEvent.created_at.desc())).first()
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 80
        service.void_event("review", event.event_id, BattleEventVoidInput(reason="撤销行动"))
        assert capture(db, battle, actor, [], role="attacker")["percent"] == 100
        assert not effects()


@pytest.mark.parametrize(
    "text,facts,value",
    [
        (ENERGY, dict(energy=10), 100),
        (ENERGY, dict(energy=0), 0),
        (ENERGY, dict(energy=11), 110),
        (COST, dict(costs=(0, 1, 1, 1)), 80),
        (COST, dict(costs=(1, 1, 1, 1)), 0),
        (OWN, dict(allies=2), 60),
        (BOTH, dict(allies=1, opponents=2), 90),
        (STARS, dict(starfall=5), 50),
        (FOCUS, dict(entry_actions=0), 100),
        (FOCUS, dict(entry_actions=3), 40),
        (FOCUS, dict(entry_actions=9), 0),
    ],
)
def test_passive_arithmetic_keeps_zero_and_missing_distinct(text, facts, value):
    rule = passive_stat_rule(text)
    assert rule.evaluate(**facts) == value
    with pytest.raises(MissingFact):
        rule.evaluate()
    assert passive_stat_rule(text + "额外未知描述") is None


def _context_rows(rows, category="physical"):
    return _context(
        attacker_side="self",
        attacker_elf_id="elf_self",
        defender_side="enemy",
        defender_elf_id="elf_enemy",
        skill_category=category,
        snapshot_payload=[],
        rule_resolution_details={"conditional_trait_stats": rows},
    )


def _resolve(db, rows, category="physical", payload=None):
    context = _context_rows(rows, category)
    details = ModifierResolver(db).resolve_formula_modifiers(context, payload or {})
    return context, details


def _panel(service, battle):
    return next(s for s in service.get_state(battle).skill_slots if s["skill_id"] == "skill_attack")


def test_defense_energy_refresh_and_frozen_action(session_factory):
    with session_factory() as db:
        battle, service, cast, effects = _review_battle(db, "", ENERGY)
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        bonus = cast()["entry_damage_bonus"]
        frozen = bonus["conditional_trait_stats"]
        assert frozen[0]["percent"] == 100
        for energy, percent in [(5, 50), (0, 0), (10, 100)]:
            target.energy = energy
            db.commit()
            rows = capture(db, battle, target, [], role="defender")
            assert rows["percent"] == percent
            context, details = _resolve(db, [rows])
            assert context.stat_stage_multiplier == Decimal(1) / (1 + Decimal(percent) / 100)
            assert details["stat_stage_multiplier"]["defense_up"] == str(Decimal(percent) / 100)
            view = _panel(service, battle)["damage_preview"]["current_target"]
            assert view["status"] == "calculated"
            power = _panel(service, battle)["power_preview"]
            assert Decimal(power["multipliers"]["stat_stage"]) == (
                (Decimal(1) / (1 + Decimal(percent) / 100)).quantize(Decimal("0.01"))
            )
        context, _ = _resolve(db, frozen)
        assert context.stat_stage_multiplier == Decimal("0.5")
        assert not effects()
        assert frozen[0]["facts"]["energy"] == 10


def test_four_costs_require_confirmed_information(session_factory):
    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, "", COST)
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        row = capture(db, battle, target, [], role="defender")
        assert row["status"] == "unknown"
        context, _ = _resolve(db, [row])
        assert context.unknown_factors
        target = _review_four(db, service, "enemy")
        for i in range(4):
            db.get(SkillDefinition, f"enemy_{i}").base_energy_cost = int(i != 0)
        db.commit()
        assert capture(db, battle, target, [], role="defender")["percent"] == 80
        db.get(SkillDefinition, "enemy_0").base_energy_cost = 1
        db.commit()
        assert capture(db, battle, target, [], role="defender")["percent"] == 0


def test_defeat_count_filters_deleted_states_and_does_not_accumulate(session_factory):
    with session_factory() as db:
        battle, service, _, _ = _review_battle(db, OWN, BOTH)
        for side, name, deleted in [
            ("self", "one", False),
            ("enemy", "two", False),
            ("self", "old", True),
        ]:
            db.add(
                ElfDefinition(
                    elf_id=name,
                    elf_name=name,
                    avatar="",
                    element_types_json="[]",
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_magic_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                )
            )
            db.flush()
            state = _elf_state("review", side, "elf_" + side, energy=0)
            state.state_id = name
            state.elf_id = name
            state.is_defeated = True
            state.is_active_elf = False
            if deleted:
                state.deleted_at = datetime.now(UTC)
            db.add(state)
        db.commit()
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        for _ in range(2):
            rows = pair(db, battle, actor, target, [])
            assert [r["percent"] for r in rows] == [30, 60]
        from app.services.resonance_service import wish_category

        db.add(
            EffectDefinition(
                effect_id="ordinary_attack",
                effect_name="普通物攻",
                category="stat_modifier",
                polarity="positive",
                owner_scope="elf",
                target_scope="single_elf",
                attach_target_type="elf",
                display_group="stat_modifier",
                stack_rule="add_layers",
                stat_modifier_json=dumps_json(
                    dict(
                        modifier_type="stat_stage",
                        stat="physical_attack",
                        value=0.5,
                    )
                ),
            )
        )
        own = db.get(BattleElfState, "one")
        own.is_defeated = False
        db.commit()
        snapshot = [
            dict(
                effect_id="ordinary_attack",
                owner_scope="elf",
                owner_side="self",
                owner_elf_id="elf_self",
                layers=1,
            )
        ]
        panel = _context().attacker_panel_stats.model_copy(update={"magic_attack": 140})
        assert wish_category(service, actor, snapshot, panel=panel) == "physical"
        own.is_defeated = True
        db.commit()
        # 同向相加后物攻 180，魔攻 182，愿力应改用魔攻。
        assert wish_category(service, actor, snapshot, panel=panel) == "magic"


def test_stars_only_enemy_side_and_physical_defense(session_factory):
    with session_factory() as db:
        battle, _, _, _ = _review_battle(db, "", STARS)
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        effects = [
            dict(effect_id="effect_starfall_mark", layers=3, owner_scope="side", owner_side="self"),
            dict(
                effect_id="effect_starfall_mark", layers=9, owner_scope="side", owner_side="enemy"
            ),
            dict(effect_id="effect_starfall_mark", layers=8, owner_scope="field"),
        ]
        row = capture(db, battle, target, effects, role="defender")
        assert row["percent"] == 30
        physical, _ = _resolve(db, [row])
        magic, _ = _resolve(db, [row], "magic")
        assert physical.stat_stage_multiplier == Decimal(1) / Decimal("1.3")
        assert magic.stat_stage_multiplier == 1
        context = _context_rows([row])
        context.stat_stage_multiplier = Decimal("1.5")
        ModifierResolver(db).resolve_formula_modifiers(context, {"stat_stage_multiplier": 1.5})
        assert context.stat_stage_multiplier == Decimal("1.5")


def _trait_program(text):
    attack = _attack("造成物伤。").rules.definitions[0].model_dump(mode="json")
    branches, pending, _ = infer(text, "trait", {}, None)
    return compile_rules(
        dumps_json(
            dict(
                format_version="battle-rules/1",
                season="T",
                version="1",
                definitions=[
                    attack,
                    dict(
                        kind="trait",
                        id="passive",
                        name="条件特性",
                        source="test",
                        elf_ids=["form"],
                        branches=branches,
                        pending=pending,
                    ),
                ],
            )
        ).encode()
    )


@pytest.mark.parametrize(
    "text,facts,expected",
    [
        (ENERGY, dict(actor_energy=3), 30),
        (COST, dict(actor_skill_costs=(0, 1, 1, 1)), 80),
        (OWN, dict(defeated_allies=1), 30),
        (BOTH, dict(defeated_allies=1, defeated_opponents=2), 90),
        (FOCUS, dict(entry_actions=2), 60),
    ],
)
def test_candidate_trait_uses_explicit_facts(text, facts, expected):
    program = _trait_program(text)
    assert not program.rules.definitions[1].pending
    use = _use().model_copy(update={"conditions": ActionFacts(**facts)})
    result = plan(program, use)
    assert result.proposed[0].change.value == expected
    assert plan(program, _use()).decisions[0].status == "unknown"


def test_candidate_attack_adds_percent_once_and_manual_multiplier_wins():
    program = _trait_program(OWN)
    use = _use().model_copy(update={"conditions": ActionFacts(defeated_allies=2)})
    result = preview_attack(program, use, _context())
    assert result.explanation["display_power"] == "48.0"
    context = _context(
        stat_stage_multiplier=Decimal("1.6"),
        rule_resolution_details={
            "conditional_trait_stats": [dict(role="attacker")],
        },
    )
    assert preview_attack(program, use, context).explanation["display_power"] == "48.0"
    manual = preview_attack(program, use, _context(stat_stage_multiplier=Decimal("1.5")))
    assert manual.explanation["display_power"] == "45.0"
    assert any("分项未知" in r for r in manual.unknown_factors)


@pytest.mark.parametrize(
    "facts",
    [
        dict(actor_skill_costs=(0, 1, 2)),
        dict(actor_skill_costs=(0, 1, 2, -1)),
        dict(defeated_allies=-1),
    ],
)
def test_new_fact_fields_reject_invalid_values(facts):
    with pytest.raises(ValidationError):
        ActionFacts(**facts)


def test_linked_damage_keeps_original_passive_conditions(session_factory):
    with session_factory() as db:
        battle, service, cast, _ = _review_battle(db, "", ENERGY)
        cast()
        action = db.query(BattleEvent).filter_by(event_type="skill_use").one()
        target = db.get(BattleElfState, "state_review_enemy_elf_enemy")
        target.energy = 0
        db.commit()
        result = DamageEventService(db).create_damage_event(
            "review",
            DamageEventCreate(
                attacker_side="self",
                attacker_elf_id="elf_self",
                defender_side="enemy",
                defender_elf_id="elf_enemy",
                skill_id="skill_attack",
                skill_confirmed=True,
                action_event_id=action.event_id,
                damage_value=20,
                damage_display_type="single_damage",
                sync_observation=False,
            ),
        )
        payload = loads_json(result.battle_event.payload_json, {})
        assert payload["entry_damage_bonus"]["conditional_trait_stats"][0]["percent"] == 100
        frozen = loads_json(result.damage_event.formula_context_json, {})
        assert frozen["rule_resolution_details"]["stat_stage_multiplier"]["defense_up"] == "1"


@pytest.mark.parametrize(
    "text,facts,extra",
    [
        (ENERGY, dict(opponent_form_id="form"), dict(opponent_energy=10)),
        (COST, dict(opponent_form_id="form", opponent_skill_costs=(0, 1, 1, 1)), {}),
        (STARS, dict(opponent_form_id="form"), {}),
    ],
)
def test_candidate_defense_uses_target_form_and_frozen_facts(text, facts, extra):
    program = _trait_program(text)
    use = _use().model_copy(
        update={
            "form_id": "attacking_form",
            "conditions": ActionFacts(**facts),
            **extra,
        }
    )
    context = _context(
        skill_category="physical",
        snapshot_payload=[
            dict(
                effect_id="effect_starfall_mark",
                owner_scope="side",
                owner_side="self",
                layers=5,
                battle_id="battle",
            ),
        ],
    )
    result = preview_attack(program, use, context)
    details = result.explanation["rule_resolution_details"]
    percent = {ENERGY: 100, COST: 80, STARS: 50}[text]
    assert details["passive_defense"]["percent"] == percent
    assert Decimal(result.explanation["display_power"]) == (
        Decimal(30) * (Decimal(1) / (1 + Decimal(percent) / 100))
    )
    use = use.model_copy(update={"conditions": ActionFacts(opponent_form_id="other")})
    assert preview_attack(program, use, context).explanation["display_power"] == "30"


def test_candidate_defense_missing_costs_never_means_zero():
    program = _trait_program(COST)
    use = _use().model_copy(
        update={
            "form_id": "attacking_form",
            "conditions": ActionFacts(opponent_form_id="form"),
        }
    )
    result = preview_attack(program, use, _context(skill_category="physical"))
    assert any("四槽" in msg for msg in result.unknown_factors)
    assert result.explanation["display_power"] == "30"


def test_candidate_own_defense_cannot_change_own_attack_multiplier():
    use = _use().model_copy(
        update={
            "conditions": ActionFacts(
                actor_energy=10,
                opponent_form_id="other",
            )
        }
    )
    result = preview_attack(
        _trait_program(ENERGY),
        use,
        _context(
            skill_category="physical",
            stat_stage_multiplier=Decimal("1.5"),
        ),
    )
    assert result.explanation["display_power"] == "45.0"
    assert not result.unknown_factors
