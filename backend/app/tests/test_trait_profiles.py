"""入场效果表、骰子在场来源、双边行动及历史兼容的离线验收。"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.battle_engine.compiler import compile_rules
from app.battle_engine.cost import preview_cost
from app.battle_engine.planner import plan
from app.battle_engine.profile_rules import load_profiles, profile_branches
from app.battle_engine.replay import _summary, record_preview
from app.battle_engine.schema import Use
from app.data_pipeline.rocom.season_profiles import extract_profiles
from app.services.data_packages.archive import digest, encode
from app.tests.test_season_rules import _attack, _use

TABLE = Path(__file__).parents[2] / "rules/seasons/S5/entry-profiles.1.json"
PROFILES = load_profiles(TABLE.read_bytes(), "S5")
FLOWER = "trait_skill_000121"
BALL = "trait_skill_000056"
D20 = "trait_dc5g_cde402e5e70b3f"
D6 = "trait_dc5g_b94c4ce38083a1"


def program_for(trait_id):
    profile = PROFILES[trait_id]
    data = _attack("造成物伤。").rules.payload()
    branches, pending = profile_branches(profile)
    data["definitions"].append(dict(
        kind="trait", id=trait_id, name=profile.name, elf_ids=["form"], source=profile.source,
        branches=branches, pending=pending,
    ))
    return compile_rules(encode(data))


def profile_use(trait_id, value, trigger="entry", **kwargs):
    data = _use().model_dump()
    data.update(opponent_id="enemy", trigger=trigger,
                used_slot="one" if trigger == "skill" else None,
                conditions=dict(entry=dict(entry_turn=1, entry_event_id="entry", elapsed_turns=0,
                                           entry_reason="switch")),
                trait_profile=dict(trait_id=trait_id, owner_id="self", entry_event_id="entry",
                                   value=value, active=True))
    data.update(kwargs)
    return Use.model_validate(data)


def changes(result):
    return {(d.target, d.change.field, d.change.value, d.change.unit) for d in result.proposed}


def test_all_source_tables_are_bound_and_random_ball_is_a_bundle():
    assert {k: len(p.cases) for k, p in PROFILES.items()} == {FLOWER: 21, BALL: 30, D20: 20, D6: 6}
    assert all(not c.pending for p in PROFILES.values() for c in p.cases)
    assert not profile_branches(PROFILES[BALL])[1]
    row = next(c for c in PROFILES[BALL].cases if c.key == "soft_6_1")
    assert {(e.field, e.value) for e in row.effects} == {("speed", -40), ("hits", -2)}


@pytest.mark.parametrize("trait_id", list(PROFILES))
def test_every_confirmed_option_has_exactly_its_declarative_effects(trait_id):
    program = program_for(trait_id)
    for case in PROFILES[trait_id].cases:
        for stage, trigger in (("entry", "entry"), ("presence", "skill"),
                               ("turn_end", "turn_end"), ("action_finished", "reaction")):
            event = dict(event_id="finished", owner_id="self", kind="action_finished",
                         subject="actor", subject_id="self") if trigger == "reaction" else None
            result = plan(program, profile_use(trait_id, case.key, trigger, reaction=event))
            expected = {({"actor": "self", "opponent": "enemy", "actor_side": "side:self",
                          "opponent_side": "side:enemy"}[e.target], e.field, e.value, e.unit)
                        for e in case.effects if e.stage == stage}
            assert changes(result) == expected, (trait_id, case.key, stage)
            assert not any(d.status in ("unknown", "conflict") for d in result.decisions)


def test_opponent_penalties_are_ordinary_and_self_bonuses_are_protected():
    flower = program_for(FLOWER)
    assert changes(plan(flower, profile_use(FLOWER, "earth"))) == {
        ("enemy", "speed", -60, "ordinary_flat_until_exit"),
        ("enemy", "hits", -3, "ordinary_flat_until_exit"),
    }
    assert changes(plan(flower, profile_use(FLOWER, "light"))) == {
        ("self", "magic_attack", 80, "trait_percent_until_exit"),
    }
    assert changes(plan(flower, profile_use(FLOWER, "electric"))) == {
        ("self", "speed", 100, "trait_flat_until_exit"),
    }


def test_both_sides_get_energy_loss_not_a_sign_flipped_gain():
    result = plan(program_for(D20), profile_use(D20, "roll_10", "turn_end"))
    assert changes(result) == {("self", "energy", 2, "requested_energy_loss"),
                               ("enemy", "energy", 2, "requested_energy_loss")}


def test_starfall_references_side_scope_and_never_elf_scope():
    program = program_for(D20)
    result = plan(program, profile_use(D20, "roll_19", "turn_end"))
    assert changes(result) == {("side:self", "effect_starfall_mark", 2, "requested_layers"),
                               ("side:enemy", "effect_starfall_mark", 2, "requested_layers")}
    for item in program.branches:
        if (item.branch.operation == "profile_effect"
                and item.mechanism.field == "effect_starfall_mark"):
            assert item.mechanism.references(item.branch.target) == (
                ("effect_starfall_mark", "side"),
            )


@pytest.mark.parametrize("point,effect,layers", [(3, "effect_burn", 6), (7, "effect_poison", 2)])
@pytest.mark.parametrize("subject,subject_id", [("actor", "self"), ("opponent", "enemy")])
def test_either_action_triggers_both_targets_once_per_real_action(point, effect, layers,
                                                               subject, subject_id):
    program = program_for(D20)
    use = profile_use(D20, f"roll_{point}", "reaction", reaction=dict(
        event_id="finished", owner_id="self", kind="action_finished",
        subject=subject, subject_id=subject_id,
    ))
    result = plan(program, use)
    assert changes(result) == {("self", effect, layers, "requested_layers"),
                               ("enemy", effect, layers, "requested_layers")}
    applied = frozenset(d.key for d in result.proposed)
    retry = plan(program, use.model_copy(update={"action_id": "another_wrapper"}), applied)
    assert not retry.proposed
    next_action = use.reaction.model_copy(update={"event_id": "next_action"})
    following = plan(program, use.model_copy(update={"reaction": next_action}), applied)
    assert len(following.proposed) == 2


def test_own_action_channel_does_not_repeat_the_general_action_channel():
    result = plan(program_for(D20), profile_use(D20, "roll_3", "reaction", reaction=dict(
        event_id="finished", owner_id="self", kind="own_action_finished", subject="actor",
        subject_id="self",
    )))
    assert not result.proposed
    assert all(d.status == "skipped" for d in result.decisions)


@pytest.mark.parametrize("change", [
    {"trait_profile": None},
    {"trait_profile": dict(trait_id=D6, owner_id="self", entry_event_id="old_entry",
                           value="roll_6", active=True)},
    {"trait_profile": dict(trait_id=D6, owner_id="self", entry_event_id="entry",
                           value="roll_9", active=True)},
    {"conditions": None},
])
def test_missing_stale_and_unknown_results_cannot_be_guessed(change):
    use = Use.model_validate({**profile_use(D6, "roll_6", "skill").model_dump(), **change})
    result = plan(program_for(D6), use)
    assert not result.proposed and all(d.status == "unknown" for d in result.decisions)


def test_source_exit_removes_aura_and_presence_is_not_an_entry_reward():
    program = program_for(D6)
    use = profile_use(D6, "roll_6", "skill")
    assert changes(plan(program, use)) == {("self", "speed", 50, "presence_flat"),
                                          ("enemy", "speed", 50, "presence_flat")}
    inactive = use.model_copy(update={"trait_profile": use.trait_profile.model_copy(
        update={"active": False},
    )})
    assert not plan(program, inactive).proposed
    assert not plan(program, profile_use(D6, "roll_6")).proposed


def test_entry_award_dedupes_wrappers_and_reentry_is_independent():
    program = program_for(FLOWER)
    use = profile_use(FLOWER, "light")
    result = plan(program, use)
    applied = frozenset(d.key for d in result.proposed)
    assert not plan(program, use.model_copy(update={"action_id": "retry"}), applied).proposed
    next_entry = use.model_dump()
    next_entry["conditions"]["entry"]["entry_event_id"] = "new_entry"
    next_entry["trait_profile"]["entry_event_id"] = "new_entry"
    assert plan(program, Use.model_validate(next_entry), applied).proposed


@pytest.mark.parametrize("mutation", [
    {"target": "field"}, {"phase": "after_use"}, {"listen": "used_slot"},
    {"params.trait_id": "another_trait"}, {"params.unit": "permanent_add"},
    {"params.values": {"not_an_option": 10}}, {"params.source_digest": "unverified"},
])
def test_compiler_rejects_wrong_source_scope_timing_and_units(mutation):
    data = program_for(FLOWER).rules.payload()
    branch = data["definitions"][1]["branches"][0]
    for key, value in mutation.items():
        if key.startswith("params."):
            branch["params"][key.split(".")[1]] = value
        else:
            branch[key] = value
    with pytest.raises(ValueError):
        compile_rules(encode(data))


def test_profile_owner_cannot_point_to_another_elf():
    data = profile_use(FLOWER, "fire").model_dump()
    data["trait_profile"]["owner_id"] = "another"
    with pytest.raises(ValidationError, match="当前持有者"):
        Use.model_validate(data)


def test_catalog_rejects_duplicate_json_keys_and_wrong_season():
    with pytest.raises(ValueError, match="重复"):
        load_profiles(b'{"season":"S5","season":"S6"}', "S5")
    with pytest.raises(ValueError, match="赛季"):
        load_profiles(TABLE.read_bytes(), "S6")


def test_parser_rejects_missing_pages_or_corrupt_source_before_importing():
    with pytest.raises(ValueError, match="来源不完整"):
        extract_profiles(encode(dict(records=[], errors=[])))
    rows = [dict(page=name, html="altered", sha256=digest(b"original")) for name in (
        "稀兽花宝", "契约的形状", "游戏的本质（滴廿豚）", "游戏的本质（滴溜豚）",
    )]
    with pytest.raises(ValueError, match="摘要不符"):
        extract_profiles(encode(dict(records=rows, errors=[])))


def test_old_preview_digest_is_unchanged_without_profile_input():
    result, _ = record_preview(_attack("造成物伤。"), _use())
    assert "trait_profile" in result.before.model_dump()
    # 同一兼容清理函数读取不含新字段的旧对象，结果仍应一致。
    class LegacyUse:
        def model_dump(self, **kwargs):
            data = result.before.model_dump(**kwargs)
            data.pop("trait_profile")
            return data
    from dataclasses import replace

    assert _summary(result) == _summary(replace(result, before=LegacyUse()))


def test_table_is_plain_json_with_frozen_source_hashes():
    data = json.loads(TABLE.read_bytes())
    assert len({p["html_sha256"] for p in data["profiles"]}) == 4
    assert all(p["source"].startswith("https://wiki.biligame.com/nrc/") for p in data["profiles"])


def test_unconnected_profile_effects_cannot_silently_produce_payment_or_damage():
    from app.battle_engine.attack import preview_attack
    from app.tests.test_season_rules import _context

    program = program_for(FLOWER)
    use = profile_use(FLOWER, "water", "skill")
    cost = preview_cost(program, use)
    assert cost.cost is None and cost.adjusted_cost is None
    assert any("快照消费者" in s for s in cost.unknown_factors)
    attack = preview_attack(program, use, _context())
    assert "trait_profile_adapter" in attack.missing_parts
