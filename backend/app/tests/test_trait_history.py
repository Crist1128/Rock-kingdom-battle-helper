"""本回合成长、历史来源有效性与出招后增益的正式路径回归。"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.battle_engine.planner import plan
from app.battle_engine.trait_growth import turn_growth
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.db.base import utc_now
from app.models.battle import BattleElfState
from app.models.event import BattleEvent, ResourceChangeEvent
from app.models.static import ElfDefinition, SkillDefinition
from app.schemas.battle import EndTurnInput
from app.schemas.event import DamageEventCreate
from app.services import trait_service
from app.services.damage_event_service import DamageEventService
from app.services.event_replay_service import EventReplayService
from app.services.passive_stat_service import capture
from app.tests import test_core_default_skill as core
from app.tests.test_supplement_rules import candidate, use_with
from app.utils.json import dumps_json, loads_json

session_factory = core.session_factory


@pytest.mark.parametrize("metric,percent", [
    ("turn_energy_spent", 10), ("turn_energy_spent", 20),
    ("turn_focus_count", 50), ("turn_focus_count", 70),
])
def test_turn_growth_season_values_agree_with_candidate_and_frozen_replay(
    session_factory, metric, percent,
):
    text = (
        f"自己每消耗1点能量，回合结束时获得魔攻+{percent}%。"
        if metric == "turn_energy_spent" else
        f"自己每使用1次聚能，回合结束时获得物攻+{percent}%。"
    )
    rule = turn_growth(text)
    assert rule.metric == metric and rule.layers == percent // 10
    with session_factory() as db:
        _, service, cast, effects = core._review_battle(
            db, text, "在场时，双方回合结束时的效果会额外触发1次。",
        )
        db.get(SkillDefinition, "skill_attack").base_energy_cost = 3
        db.add(SkillDefinition(
            skill_id=DEFAULT_COMMON_SKILL_ID, skill_name="聚能", element_type="普通",
            skill_category="status", base_energy_cost=0,
        ))
        db.commit()
        if metric == "turn_energy_spent":
            cast()
            cast()
            count = 6
        else:
            for outcome in ("completed", "completed", "interrupted"):
                service.create_event("review", core.BattleEventCreate(
                    event_type="skill_use", turn_number=1, actor_side="self",
                    actor_elf_id="elf_self", skill_id=DEFAULT_COMMON_SKILL_ID,
                    skill_confirmed=True, payload_json=dumps_json({"skill_completion": outcome}),
                ))
            count = 2
        proposed = plan(candidate(text, trait=True), use_with(
            trigger="turn_end", used_slot=None, conditions={metric: count},
        )).proposed
        assert len(proposed) == 1
        expected = proposed[0].change.value * 2
        end = service.end_turn("review", EndTurnInput()).battle_event
        assert effects()[rule.effect_id] == expected
        rows = loads_json(end.payload_json)["trait_results"]
        assert all(row["turn_growth_rule"] == dict(metric=metric, layers=percent // 10)
                   for row in rows)
        # 已结算历史重放不读取后来修改的原文，也不重新发放成长。
        db.get(ElfDefinition, "elf_self").forms_json = dumps_json({"ability": {"description": ""}})
        db.commit()
        for _ in range(2):
            EventReplayService(db).replay_from_event("review", end.event_id)
            assert effects()[rule.effect_id] == expected
        service.end_turn("review", EndTurnInput())
        assert effects()[rule.effect_id] == expected


@pytest.mark.parametrize("text", [
    "自己每消耗1点能量，回合结束时获得魔攻+15%。",
    "自己每消耗1点能量，回合结束时获得魔攻+0%。",
    "自己每消耗1点能量，回合结束时获得魔攻+20%。额外未知效果。",
    "自己每使用2次聚能，回合结束时获得物攻+50%。",
])
def test_turn_growth_never_rounds_or_accepts_unknown_semantics(text):
    assert turn_growth(text) is None


@pytest.mark.parametrize("invalid_kind", ["voided", "deleted", "missing"])
def test_trait_histories_ignore_transitively_invalid_legacy_sources(session_factory, invalid_kind):
    with session_factory() as db:
        battle, _, _, _ = core._review_battle(db, "")
        now = utc_now()
        root = BattleEvent(
            event_id="history_root", battle_id="review", turn_number=1,
            event_type="effect_trigger", is_voided=invalid_kind == "voided",
            deleted_at=now if invalid_kind == "deleted" else None,
        )
        middle = BattleEvent(
            event_id="history_middle", battle_id="review", turn_number=1,
            event_type="skill_use", payload_json=dumps_json({
                "action_event_id": "missing" if invalid_kind == "missing" else root.event_id,
            }),
        )
        leaf = BattleEvent(
            event_id="history_leaf", battle_id="review", turn_number=1,
            event_type="skill_use", actor_side="self", actor_elf_id="elf_self",
            skill_id=DEFAULT_COMMON_SKILL_ID, skill_confirmed=True,
            payload_json=dumps_json({
                "action_event_id": middle.event_id,
                "completed_use": {"element": "水", "count": 1},
                "interrupt_cooldown": dict(side="enemy", elf_id="elf_enemy",
                                           skill_id="skill_attack", available_turn=4, turns=2),
            }),
        )
        db.add_all([root, middle, leaf])
        db.flush()
        db.add(ResourceChangeEvent(
            event_id="invalid_spending", battle_id="review", battle_event_id=leaf.event_id,
            resource_type="energy", change_type="consume", target_side="self",
            target_elf_id="elf_self", value_type="value", value=2,
            before_value=10, after_value=8,
        ))
        boundary = BattleEvent(
            event_id="history_boundary", battle_id="review", turn_number=2,
            event_type="turn_end", created_at=now + timedelta(seconds=1),
        )
        db.add(boundary)
        db.commit()
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        battle.turn_number = 2
        assert trait_service.team_history(db, boundary, "self") == ()
        assert trait_service.previous_elements(db, battle) == ({}, False)
        assert trait_service.cooldowns(db, battle) == {}
        boundary.turn_number = 1
        for text in (
            "自己每消耗1点能量，回合结束时获得魔攻+10%。",
            "自己每使用1次聚能，回合结束时获得物攻+50%。",
        ):
            assert trait_service._turn_growth(db, boundary, actor, text) == (None, [])


def test_turn_growth_uses_only_evidence_before_settlement(session_factory):
    with session_factory() as db:
        _, _, cast, _ = core._review_battle(db, "")
        db.get(SkillDefinition, "skill_attack").base_energy_cost = 2
        db.commit()
        cast()
        action = db.scalars(select(BattleEvent).where(
            BattleEvent.event_type == "skill_use",
        )).one()
        boundary = BattleEvent(turn_number=1, created_at=action.created_at - timedelta(seconds=1))
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        text = "自己每消耗1点能量，回合结束时获得魔攻+10%。"
        assert trait_service._turn_growth(db, boundary, actor, text) == (None, [])
        boundary.created_at = action.created_at + timedelta(seconds=1)
        growth, evidence = trait_service._turn_growth(db, boundary, actor, text)
        assert growth["layers"] == 2 and len(evidence) == 1


@pytest.mark.parametrize("linked", [False, True])
def test_after_cost_growth_does_not_flow_back_into_own_damage(session_factory, linked):
    with session_factory() as db:
        battle, service, cast, effects = core._review_battle(
            db, "使用能耗为3的技能时，获得双攻和双防+20%。",
        )
        db.get(SkillDefinition, "skill_attack").base_energy_cost = 3
        db.commit()
        if linked:
            cast()
            assert effects()["effect_trait_dual_attack"] == 2
        result = DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type="single_damage", damage_value=10, sync_observation=False,
        ))
        first = loads_json(result.damage_event.formula_context_json)
        assert not any(row["effect_id"] == "effect_trait_dual_attack"
                       for row in first["snapshot_payload"])
        assert effects()["effect_trait_dual_attack"] == 2
        next_hit = DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            new_action=True, damage_display_type="single_damage", damage_value=10,
            sync_observation=False,
        ))
        frozen = loads_json(next_hit.damage_event.formula_context_json)
        bonus = next(row for row in frozen["snapshot_payload"]
                     if row["effect_id"] == "effect_trait_dual_attack")
        assert bonus["layers"] == 2
        assert effects()["effect_trait_dual_attack"] == 4
        EventReplayService(db).replay_from_event("review", result.battle_event.event_id)
        assert effects()["effect_trait_dual_attack"] == 4
        assert battle.turn_number == 1


def test_focus_unknown_action_completion_keeps_current_bonus_unknown(session_factory):
    with session_factory() as db:
        battle, _, cast, _ = core._review_battle(
            db, "入场时，获得物攻+100%，每次行动后-20%。",
        )
        cast(skill_completion="unknown")
        actor = db.get(BattleElfState, "state_review_self_elf_self")
        result = capture(db, battle, actor, [], role="attacker")
        assert result["status"] == "unknown"
        # 后续补录同一行动的实际伤害可消除未知，只按一次行动衰减。
        DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id="skill_attack", skill_confirmed=True,
            damage_display_type="single_damage", damage_value=10, sync_observation=False,
        ))
        result = capture(db, battle, actor, [], role="attacker")
        assert result["status"] == "resolved" and result["percent"] == 80
