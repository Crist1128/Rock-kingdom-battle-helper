"""用隔离战斗验证 S6 工作台取值、整招效果、补录、作废和运行时重放。"""

import pytest
from sqlalchemy import select

from app.battle_engine.s6_catalog import _REVIEWED, reviewed
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.schemas.event import BattleEventVoidInput
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.event_replay_service import EventReplayService
from app.services.grating_service import GRATING
from app.tests.test_legacy_rule_overlap import _active, _cast, _setup, session_factory
from app.tests.test_live_rule_groups import _damage, _preview
from app.utils.json import dumps_json, loads_json

__all__ = ["session_factory"]


def case_for(name):
    key, row = next((k, v) for k, v in _REVIEWED.items() if v[1] == name)
    _, _, category, element, energy, power, text = row
    basis = dict(category=category, element=element, energy=energy, power=power)
    return dict(
        candidate=dict(id=key, name=name, branches=[], provenance=dict(basis=basis)),
        legacy_description=text,
        legacy_operations=[],
    )


def setup(db, name, *effects):
    case = dict(case_for(name), legacy_effect_ids=effects)
    battle, service = _setup(db, case)
    skill = db.get(SkillDefinition, case["candidate"]["id"])
    skill.data_version = "nrc_s6_20261231"
    if name == "高能脉冲":
        skill.hit_rule_json = dumps_json(
            dict(
                hit_count=2,
                damage_display_type="combo_repeated_damage",
            )
        )
    db.commit()
    assert reviewed(skill) == name
    return battle, service, case


def state(db, side):
    return db.scalar(select(BattleElfState).where(BattleElfState.side == side))


def data(event):
    return loads_json(event.payload_json, {})


def magic(db, kind, side="enemy", suffix=""):
    db.add(
        BattleEvent(
            event_id=kind + side + suffix,
            battle_id="review",
            turn_number=1,
            actor_side=side,
            actor_elf_id="elf_" + side,
            skill_confirmed=True,
            event_type="effect_trigger" if kind == "heal" else "runtime_form_change",
            payload_json=dumps_json(
                dict(resonance_used="heal") if kind == "heal" else dict(reason="leader_resonance")
            ),
        )
    )
    db.commit()


@pytest.mark.parametrize("name,hits,bonus", [("扫描", 1, 50), ("高能脉冲", 4, 0)])
def test_resonance_stock_and_void(session_factory, name, hits, bonus):
    with session_factory() as db:
        battle, service, case = setup(db, name)
        magic(db, "heal")
        magic(db, "heal", "self")
        magic(db, "leader")
        assert _preview(service, case)["damage_preview"]["current_target"]["hit_count"] == hits
        interrupted = _cast(service, battle, case, completion="interrupted")
        assert not data(interrupted).get("completed_use")
        for i in (2, 1, 0):
            event = _cast(service, battle, case)
            runtime = data(event)["skill_runtime"]
            step = runtime["s6_uses"][0]
            assert step["conditions"]["available"] == i
            assert (step["current_attack"] or {}).get("value", 0) == (bonus if i else 0)
            assert runtime["effective_hit_count"] == (hits if i else min(hits, 2))
            if i == 1:
                second = event
        service.void_event("review", second.event_id, BattleEventVoidInput())
        assert data(_cast(service, battle, case))["completed_use"]["resonance_spent"] == 1


@pytest.mark.parametrize(
    "name,flag,cost,count",
    [
        ("玫瑰斩", True, 2, 2),
        ("玫瑰斩", False, 2, 1),
        ("怨灵", False, 7, 1),
    ],
)
def test_payment(session_factory, name, flag, cost, count):
    with session_factory() as db:
        battle, service, case = setup(db, name)
        preview = _preview(service, case)
        if name == "玫瑰斩":
            target = preview["damage_preview"]["current_target"]
            assert target["attack_options"][0]["damage"] == 2 * target["damage_value"]
        else:
            assert preview["effective_energy_cost"] == cost
        event = _cast(service, battle, case, response=flag)
        runtime = data(event)["skill_runtime"]
        assert runtime["effective_use_count"] == count
        assert runtime["effective_energy_cost"] == cost
        assert state(db, "self").energy == 10 - cost


@pytest.mark.parametrize(
    "name,side,key,layers,flags",
    [
        ("自体传播", "enemy", "effect_leech_seed", 4, {}),
        ("墓地鬼火", "self", "effect_magic_attack_up_layered", 11, {}),
        ("感光", "self", GRATING, 7, {}),
        ("绝情蛊", "enemy", "effect_poison_mark", 1, {"response_status_success": True}),
        ("花香瘴", "enemy", "effect_poison", 2, {"response_defense_success": False}),
        ("雪迷", "enemy", "effect_freeze", 8, {"target_switched_this_turn": True}),
        ("合劲", "self", "effect_physical_attack_up_layered", 8, {}),
        ("土壤液化", "enemy", "effect_switch_lock", 1, {"response_status_success": True}),
    ],
)
def test_effect_once(session_factory, name, side, key, layers, flags):
    with session_factory() as db:
        battle, service, case = setup(db, name, key)
        state(db, "enemy").energy = 3
        db.commit()
        event = _cast(service, battle, case, condition_flags=flags)
        expected = [(key, side, layers, 3 if key == "effect_switch_lock" else None)]
        assert _active(db) == expected, data(event).get("effect_operation_results")
        if name == "绝情蛊":
            _damage(db, case, action_event_id=event.event_id)
            assert _active(db) == expected
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert _active(db) == expected
        service.void_event("review", event.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert not _active(db)


def test_grating_partial_and_side_marks(session_factory):
    with session_factory() as db:
        battle, service, case = setup(
            db, "感光", "effect_dual_defense_down_layered", "effect_poison", "effect_poison_mark"
        )
        event = _cast(service, battle, case)
        ex = EffectOperationExecutor(db)

        def apply(key, layers):
            return ex.execute_operations_for_event(
                event,
                [
                    dict(
                        op_type="apply_effect",
                        effect_id=key,
                        target="actor_side",
                        layers=layers,
                    )
                ],
            )[0]

        assert apply("effect_poison_mark", 4)["status"] == "executed"
        assert apply("effect_poison", 5)["grating_absorbed"] == 5
        assert apply("effect_dual_defense_down_layered", 5)["layers_after"] == 3
        assert _active(db) == [
            ("effect_dual_defense_down_layered", "self", 3, None),
            ("effect_poison_mark", "self", 4, None),
        ]
        apply(GRATING, 90)
        apply(GRATING, 20)
        assert (GRATING, "self", 99, None) in _active(db)


@pytest.mark.parametrize(
    "name,field,after,flag",
    [
        ("全力撞击", "current_energy_cost", 4, {}),
        ("复燃", "current_power", 100, {"response_status_success": True}),
        ("流星火雨", "current_power", 170, {"post_damage_defeat_condition": True}),
    ],
)
def test_each_growth_and_replay(session_factory, name, field, after, flag):
    with session_factory() as db:
        battle, service, case = setup(db, name)
        event = _cast(service, battle, case, condition_flags=flag)
        slot = db.get(BattleSkillSlot, data(event)["skill_runtime"]["slot_id"])
        assert getattr(slot, field) == after
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert getattr(slot, field) == after


@pytest.mark.parametrize("name", ["扫描", "高能脉冲"])
def test_double_use_frozen_steps(session_factory, monkeypatch, name):
    with session_factory() as db:
        battle, service, case = setup(db, name)
        magic(db, "heal")
        monkeypatch.setattr(
            "app.services.battle_service.return_bonuses",
            lambda *a, **kw: {
                "self": {"elf_id": "elf_self", "next_use_count": 1},
            },
        )
        preview = _preview(service, case)["damage_preview"]["current_target"]
        first, second = preview["damage_by_use"]
        assert first["damage"] > second["damage"]
        assert preview["effective_total_damage"] == first["damage"] + second["damage"]
        event = _cast(service, battle, case)
        assert data(event)["completed_use"]["resonance_spent"] == 1
        magic(db, "leader")
        for i in (1, 2):
            damage = _damage(db, case, action_event_id=event.event_id, skill_use_index=i)
            ctx = loads_json(damage.damage_event.formula_context_json, {})
            if name == "扫描":
                assert int(ctx["flat_power_bonus"]) == (50 if i == 1 else 0)
            else:
                assert ctx["hit_count"] == (4 if i == 1 else 2)
        assert data(_cast(service, battle, case))["completed_use"]["resonance_spent"] == 1


@pytest.mark.parametrize("name,expected", [("复利", 130), ("捕获叶", 112)])
def test_target_power_and_frozen_damage(session_factory, name, expected):
    with session_factory() as db:
        battle, service, case = setup(db, name, "effect_leech_seed", "effect_poison_mark")
        ex = EffectOperationExecutor(db)
        event = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_start"))
        event.actor_side = "self"
        event.actor_elf_id = "elf_self"
        event.target_side = "enemy"
        event.target_elf_id = "elf_enemy"

        def layers(key, n):
            ex.execute_operations_for_event(
                event,
                [
                    dict(
                        op_type="apply_effect",
                        target="enemy_side",
                        effect_id=key,
                        layers=n,
                    )
                ],
            )

        def power():
            return float(
                _preview(service, case)["damage_preview"]["current_target"]["damage_layers"][
                    "power"
                ]["effective"]
            )

        layers("effect_poison_mark", 1)
        assert power() == 80
        layers("effect_leech_seed", 2)
        assert power() == expected
        cast = _cast(service, battle, case)
        layers("effect_leech_seed", 1)
        hit = _damage(db, case, action_event_id=cast.event_id)
        context = loads_json(hit.damage_event.formula_context_json, {})
        assert context["rule_resolution_details"]["current_attack"]["value"] == (
            50 if name == "复利" else 40
        )


def test_lantern_tie_and_cap(session_factory):
    from app.tests.test_core_default_skill import _elf_state

    with session_factory() as db:
        battle, service, case = setup(db, "灯笼果")
        from app.models.static import ElfDefinition

        db.add(
            ElfDefinition(
                elf_id="elf_friend",
                elf_name="友方",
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
        late = _elf_state("review", "self", "elf_enemy", energy=7)
        first = _elf_state("review", "self", "elf_friend", energy=7)
        late.is_active_elf = first.is_active_elf = False
        late.lineup_order, first.lineup_order = 2, 1
        db.add_all([late, first])
        db.commit()
        _cast(service, battle, case)
        assert (late.energy, first.energy) == (7, 10)


@pytest.mark.parametrize(
    "name,flags,key,layers",
    [
        ("感应起电", {}, "effect_induction", 1),
        ("暗箱操作", {"response_defense_success": True}, "effect_dual_attack_down_layered", 12),
        ("暗箱操作", {"response_defense_success": False}, "effect_dual_defense_down_layered", 5),
    ],
)
def test_branch(session_factory, name, flags, key, layers):
    with session_factory() as db:
        battle, service, case = setup(
            db,
            name,
            "effect_dual_defense_down_layered",
            "effect_dual_attack_down_layered",
        )
        event = _cast(service, battle, case, condition_flags=flags)
        side = "self" if flags.get("response_defense_success") is False else "enemy"
        assert (key, side, layers, None) in _active(db), data(event)["effect_operation_results"]


@pytest.mark.parametrize(
    "name,key,layers,response",
    [
        ("毛线团", "effect_skill_permanent_dual_attack", 5, "attack"),
        ("跃跃欲试", "effect_skill_permanent_power", 4, "defense"),
        ("撒娇", "effect_skill_permanent_power", 1, "failed"),
    ],
)
def test_grating_cancels_self_cute_before_reward(session_factory, name, key, layers, response):
    from app.core.evolution import EVOLUTION_SOURCE
    from app.models.static import ElfEvolutionChain, ElfEvolutionStage

    with session_factory() as db:
        battle, service, case = setup(db, name, "effect_cute_regression")
        db.add(ElfEvolutionChain(chain_id="c", chain_key="c", source=EVOLUTION_SOURCE))
        db.add(ElfEvolutionStage(chain_id="c", elf_id="elf_self", stage_index=3, stage_name="三"))
        event = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_start"))
        event.actor_side = "self"
        event.actor_elf_id = "elf_self"
        EffectOperationExecutor(db).execute_operations_for_event(
            event,
            [
                dict(op_type="apply_effect", target="actor_side", effect_id=GRATING, layers=1),
            ],
        )
        db.commit()
        used = _cast(service, battle, case, response=response)
        assert not _active(db)
        if name == "撒娇":
            assert data(used)["skill_runtime"]["effective_hit_count"] == 3
        _cast(service, battle, case, response=response)
        assert (key, "self", layers, None) in _active(db)


def test_dragon_charge_release_uses_release_switch(session_factory):
    from app.schemas.battle import EndTurnInput

    with session_factory() as db:
        battle, service, case = setup(db, "龙之传承", "effect_charge_ready")
        prep = _cast(service, battle, case)
        assert data(prep)["skill_runtime"]["charge"]["phase"] == "charge_started"
        service.end_turn("review", EndTurnInput())
        release = _cast(service, battle, case, condition_flags={"target_switched_this_turn": True})
        assert data(release)["skill_runtime"]["effective_energy_cost"] == 0
        assert data(release)["skill_runtime"]["s6_uses"][0]["current_attack"]["value"] == 200


def test_rose_overload_only_pays_for_original_uses(session_factory, monkeypatch):
    with session_factory() as db:
        battle, service, case = setup(db, "玫瑰斩")
        monkeypatch.setattr(
            "app.services.battle_service.return_bonuses",
            lambda *a, **kw: {
                "self": {"elf_id": "elf_self", "next_use_count": 1},
            },
        )
        preview = _preview(service, case)["damage_preview"]["current_target"]
        assert preview["attack_options"][0]["damage"] == 4 * preview["damage_value"]
        event = _cast(service, battle, case)
        rt = data(event)["skill_runtime"]
        assert (rt["effective_use_count"], rt["free_use_count"], rt["effective_energy_cost"]) == (
            4,
            2,
            4,
        )
        assert state(db, "self").energy == 6


@pytest.mark.parametrize("stage,shield,fee", [(1, False, 6), (2, False, 2), (2, True, 2)])
def test_slap_eligibility_before_grating(session_factory, stage, shield, fee):
    from app.core.evolution import EVOLUTION_SOURCE
    from app.models.static import ElfEvolutionChain, ElfEvolutionStage

    with session_factory() as db:
        battle, service, case = setup(db, "巴掌", "effect_cute_regression")
        db.add(ElfEvolutionChain(chain_id="c", chain_key="c", source=EVOLUTION_SOURCE))
        db.add(
            ElfEvolutionStage(chain_id="c", elf_id="elf_self", stage_index=stage, stage_name="阶")
        )
        if shield:
            event = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_start"))
            event.actor_side = "self"
            EffectOperationExecutor(db).execute_operations_for_event(
                event,
                [
                    dict(op_type="apply_effect", target="actor_side", effect_id=GRATING, layers=1),
                ],
            )
        db.commit()
        assert _preview(service, case)["effective_energy_cost"] == fee
        event = _cast(service, battle, case)
        assert data(event)["skill_runtime"]["effective_energy_cost"] == fee
        assert bool(_active(db)) == (stage == 2 and not shield)


def test_transfer_poison_uses_switch_snapshot(session_factory):
    from app.schemas.battle import SwitchElfInput
    from app.tests.test_core_default_skill import _elf_state

    with session_factory() as db:
        battle, service, case = setup(db, "坏死", "effect_poison")
        bench = _elf_state("review", "enemy", "elf_self", energy=7)
        bench.is_active_elf = False
        db.add(bench)
        db.commit()
        _cast(service, battle, case)
        assert _active(db) == [("effect_poison", "enemy", 3, None)]
        service.switch_elf("review", SwitchElfInput(side="enemy", elf_id="elf_self"))
        assert not _active(db)
        from app.schemas.event import BattleEventCreate

        event = service.create_event(
            "review",
            BattleEventCreate(
                event_type="skill_use",
                turn_number=1,
                actor_side="self",
                actor_elf_id="elf_self",
                target_side="enemy",
                target_elf_id="elf_self",
                skill_id=case["candidate"]["id"],
                skill_confirmed=True,
            ),
        )
        assert data(event)["skill_runtime"]["s6_effects"][0]["inherited"] == 3
        assert _active(db) == [("effect_poison", "enemy", 6, None)]


def choice(k, v):
    return dict(choice_id=k, option_id=v)


def test_three_rolls_and_authoritative_choices(session_factory):
    from app.api.v1.endpoints.rule_preview import live_choices

    with session_factory() as db:
        battle, service, case = setup(
            db,
            "测不准原理",
            "effect_skill_power_up_layered",
            "effect_hit_count_up_layered",
            "effect_energy_cost_down_layered",
        )
        (available,) = live_choices(db)
        assert len(available.choices) == 3
        assert all(len(c.options) == 3 for c in available.choices)
        _cast(
            service,
            battle,
            case,
            choices=[
                choice("random_1", "hits"),
                choice("random_2", "power"),
                choice("random_3", "hits"),
            ],
        )
        assert _active(db) == [
            ("effect_hit_count_up_layered", "self", 2, None),
            ("effect_skill_power_up_layered", "self", 1, None),
        ]


@pytest.mark.parametrize(
    "option,fee,key",
    [
        ("discount", 1, "effect_skill_power_up_layered"),
        ("permanent", 2, "effect_skill_permanent_power"),
    ],
)
def test_ultrasound_choice(session_factory, option, fee, key):
    with session_factory() as db:
        battle, service, case = setup(db, "超声波", "effect_skill_power_up_layered")
        _cast(service, battle, case, response="defense", choices=[choice("ultrasound", option)])
        assert state(db, "self").energy == 10 - fee
        assert _active(db) == [(key, "self", 2, None)]


@pytest.mark.parametrize("key,side", [(GRATING, "self"), ("effect_poison_mark", "enemy")])
def test_mark_selection_polarity(session_factory, key, side):
    from app.api.v1.endpoints.rule_preview import live_choices

    with session_factory() as db:
        battle, service, case = setup(db, "薄纱环", "effect_poison_mark")
        (available,) = live_choices(db)
        assert key in [o.id for o in available.choices[0].options]
        _cast(service, battle, case, choices=[choice("mark", key)])
        assert _active(db) == [(key, side, 1, None)]


@pytest.mark.parametrize("name", ["群飞", "迁飞扩散"])
def test_dedication_results(session_factory, name):
    from pathlib import Path

    from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows

    with session_factory() as db:
        battle, service, case = setup(db, name)
        seed = Path(__file__).parents[1] / "seed" / "dedication_effect_definitions.json"
        import_effect_definitions(db, read_effect_rows(seed))
        event = db.scalar(select(BattleEvent).where(BattleEvent.event_type == "turn_start"))
        event.actor_side = "self"
        EffectOperationExecutor(db).execute_operations_for_event(
            event,
            [
                dict(
                    op_type="apply_effect",
                    effect_id="effect_dedication_power",
                    target="actor_side",
                    layers=3,
                )
            ],
        )
        db.commit()
        opts = [choice("redistribute_energy", "1"), choice("redistribute_hits", "2")]
        _cast(
            service, battle, case, choices=opts, condition_flags={"target_switched_this_turn": True}
        )
        results = {k: n for k, _, n, _ in _active(db)}
        assert results["effect_dedication_energy"] == 1 and results["effect_dedication_hits"] == 2
        assert results.get("effect_dedication_power", 0) == (0 if name == "群飞" else 3)


@pytest.mark.parametrize("name", ["蝙蝠", "龙之突进"])
def test_skill_drain_and_no_duplicate(session_factory, name):
    with session_factory() as db:
        battle, service, case = setup(db, name)
        actor = state(db, "self")
        actor.current_hp_value, actor.current_hp_percent = 100, 20
        db.commit()
        event = _cast(service, battle, case)
        _damage(db, case, action_event_id=event.event_id)
        assert actor.current_hp_value == 105


def add_slot(db, key, index=0, elf="elf_self", power=None):
    row = BattleSkillSlot(
        slot_id=f"{elf}-{index}",
        battle_id="review",
        side="self",
        elf_id=elf,
        slot_index=index,
        skill_id=key,
        current_power=power,
    )
    db.add(row)
    db.flush()
    return row


def test_energy_gained_actual_and_void(session_factory):
    with session_factory() as db:
        battle, service, case = setup(db, "糖酵解")
        assert _preview(service, case)["power_preview"]["effective_display_power"] == 0
        source = _cast(service, battle, case_for("糖酵解"))
        action = _cast(service, battle, dict(candidate=dict(id="skill_attack")))
        EffectOperationExecutor(db)._add_resource_event_for_state(
            battle_event=action,
            state=state(db, "self"),
            resource_type="energy",
            change_type="gain",
            value=5,
            value_type="fixed",
            before_value=8,
            after_value=10,
        )
        assert data(source)["skill_runtime"]["s6_uses"][0]["conditions"]["energy_gained"] == 0
        assert _preview(service, case)["power_preview"]["flat_power_bonus"] == "30"
        cast = _cast(service, battle, case)
        dmg = _damage(db, case, action_event_id=cast.event_id)
        assert int(loads_json(dmg.damage_event.formula_context_json, {})["flat_power_bonus"]) == 30
        service.void_event("review", action.event_id, BattleEventVoidInput())
        assert _preview(service, case)["power_preview"]["flat_power_bonus"] == "0"


def test_bug_song_defeated_allies(session_factory):
    from app.tests.test_core_default_skill import _elf_state

    with session_factory() as db:
        battle, service, case = setup(db, "虫鸣")
        assert _preview(service, case)["power_preview"]["status"] == "formula_unavailable"
        ally = _elf_state("review", "self", "elf_enemy", energy=0)
        ally.is_defeated = True
        ally.is_active_elf = False
        ally.lineup_order = 2
        db.add(ally)
        for elf in ("elf_self", "elf_enemy"):
            for i in range(4):
                add_slot(db, case["candidate"]["id"] if not i else "skill_attack", i, elf)
        assert _preview(service, case)["damage_preview"]["current_target"]["hit_count"] == 3
        assert data(_cast(service, battle, case))["skill_runtime"]["effective_hit_count"] == 3


def test_chop_fixed_power_only(session_factory):
    with session_factory() as db:
        battle, service, case = setup(db, "下劈")
        slot = add_slot(db, case["candidate"]["id"], power=105)
        cast = _cast(service, battle, case)
        damage = _damage(db, case, action_event_id=cast.event_id)
        ctx = loads_json(damage.damage_event.formula_context_json, {})
        assert int(ctx["flat_power_bonus"]) == 25
        assert slot.current_power == 105


def test_dust_stacks_once_per_attack(session_factory):
    with session_factory() as db:
        battle, service, case = setup(db, "重金属粉尘", "effect_poison")
        _cast(service, battle, case, response="defense")
        _cast(service, battle, case, response=False)
        attack = dict(candidate=dict(id="skill_attack"))
        _cast(service, battle, attack, completion="interrupted")
        assert not any(row[0] == "effect_poison" for row in _active(db))
        event = _cast(service, battle, attack, hit_result="missed")
        assert ("effect_poison", "enemy", 3, None) in _active(db)
        _damage(db, attack, action_event_id=event.event_id)
        assert ("effect_poison", "enemy", 3, None) in _active(db)


def test_web(session_factory):
    from app.services.s6_defense_service import NET

    with session_factory() as db:
        battle, service, case = setup(db, "结网")
        _cast(service, battle, case, response="attack")
        assert _active(db)[0][0] == NET
        attack = dict(candidate=dict(id="skill_attack"))
        _cast(service, battle, attack, completion="interrupted")
        assert _active(db)[0][0] == NET
        _cast(service, battle, attack)
        assert not _active(db)


def test_force_field(session_factory):
    from app.schemas.battle import EndTurnInput
    from app.services.s6_defense_service import FIELD

    with session_factory() as db:
        battle, service, case = setup(db, "力场护盾")
        _cast(service, battle, case, response="attack")
        assert not _active(db)
        service.end_turn("review", EndTurnInput())
        assert _active(db) == [(FIELD, "self", 1, 1)]
        assert _preview(service, case)["cooldown_remaining"] == 1
        service.end_turn("review", EndTurnInput())
        assert not _active(db)
        assert not _preview(service, case).get("cooldown_remaining")


def test_venom_not_damage(session_factory):
    with session_factory() as db:
        battle, service, case = setup(db, "万毒鸩羽", "effect_poison", "effect_poison_mark")
        add_slot(db, case["candidate"]["id"], power=150)
        assert _preview(service, case)["damage_preview"]["status"] == "not_attack_skill"
        _cast(service, battle, case)
        assert ("effect_poison", "enemy", 15, None) in _active(db)
        assert ("effect_poison_mark", "enemy", 1, None) in _active(db)
        with pytest.raises(ValueError, match="万毒鸩羽"):
            _damage(db, case)


def test_fire_morph_keeps_original_and_replays(session_factory):
    with session_factory() as db:
        battle, service, case = setup(db, "焚尽")
        db.get(SkillDefinition, "skill_attack").element_type = "fire"
        slot = add_slot(db, case["candidate"]["id"], power=99)
        event = _cast(
            service, battle, case, choices=[dict(choice_id="morph_fire", option_id="skill_attack")]
        )
        assert slot.skill_id == "skill_attack" and slot.current_power is None
        attack = dict(candidate=dict(id="skill_attack"))
        _cast(service, battle, attack, completion="interrupted")
        assert slot.skill_id == "skill_attack"
        used = _cast(service, battle, attack)
        assert slot.current_power == 99 and slot.skill_id == case["candidate"]["id"]
        _damage(db, attack, action_event_id=used.event_id)
        assert len(db.scalars(select(BattleSkillSlot)).all()) == 1
        for _ in range(2):
            EventReplayService(db).replay_from_event("review", event.event_id)
            assert slot.current_power == 99 and slot.skill_id == case["candidate"]["id"]
        service.void_event("review", used.event_id, BattleEventVoidInput())
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert slot.skill_id == "skill_attack" and slot.current_power is None


@pytest.mark.parametrize("record_first", [False, True])
@pytest.mark.parametrize("explicit", [False, True])
def test_glass_changes_attacker_and_restores(session_factory, record_first, explicit):
    from app.schemas.event import BattleEventCreate, DamageEventCreate
    from app.services.damage_event_service import DamageEventService
    from app.services.s6_morph_service import BEAM

    with session_factory() as db:
        battle, service, case = setup(db, "玻璃珠")
        db.add(
            SkillDefinition(
                skill_id=BEAM,
                skill_name="透射",
                skill_category="physical",
                base_energy_cost=1,
                element_type="light",
                base_power=60,
                priority_modifier=0,
            )
        )
        db.flush()
        skill = db.get(SkillDefinition, case["candidate"]["id"])
        skill.damage_rule_json = dumps_json(
            dict(damage_reduction=0.7, response_rule=dict(condition="response_attack_success"))
        )
        guard = _cast(
            service,
            battle,
            case,
            response="attack" if record_first else None,
            responded_skill_id="skill_attack" if record_first else None,
        )
        enemy_slots = select(BattleSkillSlot).where(BattleSkillSlot.side == "enemy")
        if record_first:
            assert db.scalars(enemy_slots).one().skill_id == BEAM
        result = DamageEventService(db).create_damage_event(
            "review",
            DamageEventCreate(
                attacker_side="enemy",
                attacker_elf_id="elf_enemy",
                defender_side="self",
                defender_elf_id="elf_self",
                skill_confirmed=True,
                skill_id="skill_attack",
                damage_display_type="single_damage",
                damage_value=10,
                defense_skill_id=skill.skill_id if explicit else None,
            ),
        )
        slot = db.scalars(enemy_slots).one()
        assert data(result.battle_event)["skill_runtime"]["slot_id"] == slot.slot_id
        assert slot.skill_id == BEAM
        EventReplayService(db).replay_from_event("review", guard.event_id)
        assert db.scalars(enemy_slots).one().skill_id == BEAM
        service.create_event(
            "review",
            BattleEventCreate(
                event_type="skill_use",
                turn_number=1,
                actor_side="enemy",
                actor_elf_id="elf_enemy",
                target_side="self",
                target_elf_id="elf_self",
                skill_id=BEAM,
                skill_confirmed=True,
                payload_json=dumps_json(dict(skill_completion="completed")),
            ),
        )
        assert slot.skill_id == "skill_attack"


def test_force_field_consumed_and_frozen(session_factory):
    from app.schemas.battle import EndTurnInput
    from app.schemas.event import DamageEventCreate
    from app.services.damage_event_service import DamageEventService

    with session_factory() as db:
        battle, service, case = setup(db, "力场护盾")
        _cast(service, battle, case, response="attack")
        service.end_turn("review", EndTurnInput())
        for expected in (["0.6"], []):
            damage = DamageEventService(db).create_damage_event(
                "review",
                DamageEventCreate(
                    attacker_side="enemy",
                    attacker_elf_id="elf_enemy",
                    defender_side="self",
                    defender_elf_id="elf_self",
                    skill_confirmed=True,
                    skill_id="skill_attack",
                    damage_display_type="single_damage",
                    damage_value=10,
                ),
            )
            ctx = loads_json(damage.damage_event.formula_context_json, {})
            assert list(map(str, ctx["damage_reductions"])) == expected
            assert not _active(db)


def test_venom_uses_defense_first(session_factory):
    from app.schemas.event import BattleEventCreate

    with session_factory() as db:
        battle, service, case = setup(db, "万毒鸩羽", "effect_poison", "effect_poison_mark")
        add_slot(db, case["candidate"]["id"], power=150)
        db.add(
            SkillDefinition(
                skill_id="shield",
                skill_name="减伤",
                skill_category="defense",
                base_energy_cost=1,
                element_type="light",
                priority_modifier=0,
                damage_rule_json=dumps_json(
                    dict(damage_reduction=0.5, damage_type="defense_modifier")
                ),
            )
        )
        db.flush()
        service.create_event(
            "review",
            BattleEventCreate(
                event_type="skill_use",
                turn_number=1,
                actor_side="enemy",
                actor_elf_id="elf_enemy",
                target_side="enemy",
                target_elf_id="elf_enemy",
                skill_id="shield",
                skill_confirmed=True,
                payload_json=dumps_json(dict(skill_completion="completed")),
            ),
        )
        _cast(service, battle, case)
        assert _active(db) == [("effect_poison", "enemy", 7, None)]


def test_real_magic_independent_skills(session_factory):
    from app.schemas.resonance import ResonanceInput
    from app.services.resonance_service import activate

    with session_factory() as db:
        battle, service, case = setup(db, "扫描")
        other = case_for("高能脉冲")
        key = other["candidate"]["id"]
        _, name, category, element, cost, power, text = _REVIEWED[key]
        db.add(
            SkillDefinition(
                skill_id=key,
                skill_name=name,
                skill_category=category,
                base_energy_cost=cost,
                element_type=element,
                base_power=power,
                priority_modifier=0,
                raw_description=text,
                data_version="nrc_s6_20261231",
                hit_rule_json=dumps_json(
                    dict(hit_count=2, damage_display_type="combo_repeated_damage")
                ),
            )
        )
        db.commit()
        activate(
            service,
            "review",
            ResonanceInput(
                side="self", elf_id="elf_self", turn_number=1, magic="heal", activate=True
            ),
        )
        for item in (case, other):
            assert data(_cast(service, battle, item))["completed_use"]["resonance_spent"] == 1
        assert data(_cast(service, battle, case))["completed_use"]["resonance_spent"] == 0


def test_counter_damage_input_refund(session_factory):
    with session_factory() as db:
        battle, service, case = setup(db, "截拳")
        db.add(
            SkillDefinition(
                skill_id="status",
                skill_name="状态",
                skill_category="status",
                base_energy_cost=5,
                element_type="light",
                priority_modifier=0,
            )
        )
        db.flush()
        result = _damage(
            db,
            case,
            response_status_success=True,
            responded_skill_id="status",
            responded_skill_energy_cost=2,
        )
        assert data(result.battle_event)["interrupted_actions"][0]["target_skill_id"] == "status"
        assert state(db, "self").energy == 9


def test_astrology_random_input_resets(session_factory):
    from app.schemas.battle import SkillSlotRuntimeUpdateInput

    with session_factory() as db:
        battle, service, case = setup(db, "占星术")
        slot = add_slot(db, case["candidate"]["id"])
        assert _preview(service, case)["effective_energy_cost"] is None
        service.update_skill_slot_runtime(
            "review",
            slot.slot_id,
            SkillSlotRuntimeUpdateInput(current_power=110, current_energy_cost=5),
        )
        assert _preview(service, case)["damage_preview"]["current_target"]["damage_value"] > 0
        event = _cast(service, battle, case)
        assert state(db, "self").energy == 5
        assert slot.current_power is None and slot.current_energy_cost is None
        dmg = _damage(db, case, action_event_id=event.event_id)
        assert int(loads_json(dmg.damage_event.formula_context_json, {})["base_power"]) == 110
        EventReplayService(db).replay_from_event("review", event.event_id)
        assert slot.current_power is None and slot.current_energy_cost is None


def test_wind_respects_entry_protection(session_factory):
    from app.schemas.battle import EndTurnInput

    with session_factory() as db:
        battle, service, case = setup(db, "风隐")
        for status in ("protected", "ready_for_resolution"):
            event = _cast(service, battle, case)
            assert {
                row["side"]
                for row in data(event)["effect_operation_results"]
                if row.get("operation") == "wind_exit" and row["status"] == status
            } == {"self", "enemy"}
            service.end_turn("review", EndTurnInput())
