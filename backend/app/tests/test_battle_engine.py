"""新规则与旧战斗并行预演，使用内存库及独立临时版本目录。"""

import json
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.battle_engine.catalog import load_version, stage, version_file
from app.battle_engine.compiler import compile_rules
from app.battle_engine.mechanisms import (
    Change,
    HealFromDamageReduced,
    NextAttackPower,
    Registry,
    SelfLeaveBattlefield,
    SlotPower,
)
from app.battle_engine.planner import plan
from app.battle_engine.replay import PreviewRecord, record_preview, replay_preview
from app.battle_engine.schema import ActiveEffect, Slot, Use
from app.core.enums import BattleEventType, Side
from app.db.base import Base
from app.models import estimate as _estimate  # noqa: F401
from app.models import event as _event  # noqa: F401
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.services.battle_service import BattleService
from app.services.entry_service import resolve_entry
from app.services.rule_preview_service import (
    capture_current_use,
    capture_event_use,
    freeze_skill_input,
    record_saved_skill_event_preview,
)
from app.utils.json import dumps_json


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()

PILOT = (Path(__file__).parents[2] / "rules/seasons/S5/pilot.json").read_bytes()
PROGRAM = compile_rules(PILOT)
BLOW, MOUNTAIN, FLAME, FROST, ICE, FOCUS = PROGRAM.rules.definitions
FORM = FLAME.elf_ids[0]


def usage(**overrides) -> Use:
    fields = dict(
        battle_id="battle",
        action_id="turn1.action1",
        side="self",
        actor_id="one",
        opponent_id="two",
        form_id=FORM,
        used_slot="a",
        confirmed=True,
        element="火系",
        slots=(
            Slot(slot_id="a", skill_id=BLOW.id, power=50, confirmed=True),
            Slot(slot_id="b", skill_id=MOUNTAIN.id, power=15, confirmed=True),
        ),
    )
    return Use.model_validate({**fields, **overrides})


def test_new_high_frequency_mechanisms_keep_manual_facts_explicit():
    hit = usage(
        hit_index=2,
        hit_count=2,
        hit_result="connected",
        hit_damage=30,
        damage_reduced=12,
        skill_completion="completed",
    )
    assert HealFromDamageReduced(percent=100).propose(hit, None) == Change(
        "hp", 1200, "actual_reduced_damage_percent"
    )
    assert NextAttackPower(value=70).propose(hit, None) == Change(
        "power", 70, "next_attack_add"
    )
    assert SelfLeaveBattlefield().propose(hit, None) == Change(
        "actor", 1, "leave_battlefield"
    )


@pytest.fixture()
def reference_db(tmp_path: Path) -> Path:
    path = tmp_path / "catalog.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE skill_definition(skill_id,skill_name,deleted_at);
        CREATE TABLE elf_definition(elf_id,forms_json,deleted_at);
        CREATE TABLE effect_definition(effect_id,owner_scope,deleted_at);
        INSERT INTO effect_definition VALUES ('effect_freeze','elf',NULL);
    """)
    db.executemany(
        "INSERT INTO skill_definition VALUES (?,?,NULL)",
        [(d.id, d.name) for d in PROGRAM.rules.definitions if d.kind == "skill"],
    )
    db.execute(
        "INSERT INTO elf_definition VALUES (?,?,NULL)",
        (FORM, json.dumps({"ability": {"name": FLAME.name}})),
    )
    db.commit()
    db.close()
    return path


def test_staging_is_explicit_and_does_not_overwrite(reference_db, tmp_path):
    folder = tmp_path / "versions"
    check = stage(PILOT, reference_db, folder)
    assert not check["errors"] and check["branches"] == 6 and not folder.exists()
    assert stage(PILOT, reference_db, folder, commit=True)["created"]
    assert stage(PILOT, reference_db, folder, commit=True)["already_staged"]
    edited = PILOT.replace(b'"value": 20', b'"value": 25')
    with pytest.raises(ValueError, match="版本或内容"):
        stage(edited, reference_db, folder, commit=True)
    assert (
        load_version(folder, "S5", "pilot.1", PROGRAM.fingerprint).fingerprint
        == check["fingerprint"]
    )
    assert stage(edited.replace(b"pilot.1", b"pilot.2"), reference_db, folder, commit=True)[
        "created"
    ]


def test_fingerprint_named_version_is_replayable_and_immutable(reference_db, tmp_path):
    path = tmp_path / f"{PROGRAM.fingerprint}.json"
    path.write_bytes(PILOT)
    assert load_version(tmp_path, "S5", "pilot.1", PROGRAM.fingerprint).rules == PROGRAM.rules
    assert stage(PILOT, reference_db, tmp_path, commit=True)["already_staged"]
    with pytest.raises(ValueError, match="版本或内容"):
        stage(PILOT.replace(b'"value": 20', b'"value": 25'), reference_db, tmp_path, commit=True)
    with pytest.raises(ValueError, match="禁止重放"):
        load_version(tmp_path, "S5", "pilot.2", PROGRAM.fingerprint)
    assert path.read_bytes() == PILOT and list(tmp_path.glob("*.json")) == [path]


def test_missing_references_prevent_staging(reference_db, tmp_path):
    db = sqlite3.connect(reference_db)
    db.executescript("""
        UPDATE effect_definition SET deleted_at=1;
        DELETE FROM elf_definition;
        UPDATE skill_definition SET deleted_at=1;
    """)
    db.commit()
    db.close()
    folder = tmp_path / "versions"
    result = stage(PILOT, reference_db, folder, commit=True)
    assert len(result["errors"]) == 8 and not folder.exists()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b'"operation": "slot_power"', b'"operation": "missing"'),
        (b'"revision": 1', b'"revision": 2'),
        (b'"revision": 1', b'"revision": 1, "revision": 1'),
        (b'"target": "source_slot"', b'"target": "opponent"'),
        (b'"phase": "after_use"', b'"phase": "on_use"'),
        (b'"value": 20', b'"value": true'),
        (b'"value": 20', b'"value": 20, "script": "run"'),
        (b'"element": "fire"', b'"element": "unknown"'),
        (b'"listen": "actor"', b'"listen": "other_slot"'),
    ],
)
def test_invalid_operation_or_condition_is_blocked(old, new):
    with pytest.raises(ValueError):
        compile_rules(PILOT.replace(old, new))


def test_rule_package_capability_requirements_are_backward_compatible():
    data = json.loads(PILOT)
    data["package_id"] = "s5-pilot"
    data["engine_min_version"] = "0.1.0"
    used = {
        (branch["operation"], branch["revision"])
        for definition in data["definitions"]
        for branch in definition["branches"]
    }
    data["required_capabilities"] = [
        {"id": operation, "revision": revision} for operation, revision in sorted(used)
    ]
    program = compile_rules(json.dumps(data).encode())
    assert program.rules.package_id == "s5-pilot"
    assert len(program.rules.payload()["required_capabilities"]) == len(used)


def test_rule_package_must_declare_every_used_capability():
    data = json.loads(PILOT)
    data["required_capabilities"] = [{"id": "slot_power", "revision": 1}]
    with pytest.raises(ValueError, match="未声明实际使用的能力"):
        compile_rules(json.dumps(data).encode())


def test_rule_package_test_vector_is_replayed_during_compile():
    data = json.loads(PILOT)
    data["test_vectors"] = [
        {
            "id": "pilot-basic-use",
            "use": {
                "battle_id": "vector",
                "action_id": "action",
                "side": "self",
                "actor_id": "actor",
                "form_id": FLAME.elf_ids[0],
                "opponent_id": "enemy",
                "used_slot": "a",
                "element": "火系",
                "confirmed": True,
                "slots": [
                    {"slot_id": "a", "skill_id": BLOW.id, "power": 50, "confirmed": True},
                    {
                        "slot_id": "b",
                        "skill_id": MOUNTAIN.id,
                        "power": 15,
                        "confirmed": True,
                    },
                ],
            },
            "expected_decisions": [
                {
                    "definition_id": BLOW.id,
                    "branch": "slot_power",
                    "phase": "after_use",
                    "status": "proposed",
                    "target": "a",
                    "change": {"field": "current_power", "value": 70, "unit": "set"},
                },
                {
                    "definition_id": MOUNTAIN.id,
                    "branch": "slot_power",
                    "phase": "after_use",
                    "status": "proposed",
                    "target": "b",
                    "change": {"field": "current_power", "value": 30, "unit": "set"},
                },
                {
                    "definition_id": FLAME.id,
                    "branch": "permanent_stat_boost",
                    "phase": "after_use",
                    "status": "proposed",
                    "target": "actor",
                    "change": {
                        "field": "dual_attack",
                        "value": 30,
                        "unit": "permanent_percent_add",
                    },
                },
            ],
        }
    ]
    assert compile_rules(json.dumps(data, ensure_ascii=False).encode()).rules.test_vectors


def test_rule_package_test_vector_mismatch_is_rejected():
    data = json.loads(PILOT)
    data["test_vectors"] = [
        {
            "id": "wrong-power",
            "use": {
                "battle_id": "vector",
                "action_id": "action",
                "side": "self",
                "actor_id": "actor",
                "form_id": FLAME.elf_ids[0],
                "opponent_id": "enemy",
                "used_slot": "a",
                "element": "火系",
                "confirmed": True,
                "slots": [
                    {"slot_id": "a", "skill_id": BLOW.id, "power": 50, "confirmed": True}
                ],
            },
            "expected_decisions": [],
        }
    ]
    with pytest.raises(ValueError, match="未通过"):
        compile_rules(json.dumps(data, ensure_ascii=False).encode())


def test_rule_package_missing_capability_is_rejected():
    data = json.loads(PILOT)
    data["required_capabilities"] = [{"id": "future_capability", "revision": 1}]
    with pytest.raises(ValueError, match="缺少规则包能力依赖"):
        compile_rules(json.dumps(data).encode())


def test_rule_package_minimum_engine_version_is_rejected():
    data = json.loads(PILOT)
    data["engine_min_version"] = "99.0.0"
    with pytest.raises(ValueError, match="要求后端"):
        compile_rules(json.dumps(data).encode())


def test_registry_capability_listing_is_safe_and_stable():
    from app.battle_engine.mechanisms import DEFAULT_REGISTRY

    capabilities = DEFAULT_REGISTRY.capabilities()
    assert capabilities == tuple(
        sorted(capabilities, key=lambda item: (item["id"], item["revision"]))
    )
    assert {item["id"] for item in capabilities} >= {
        "slot_power",
        "dedication_gain",
        "burst_use_count",
    }


def test_burst_history_is_deduplicated_by_effect_key(session_factory):
    with session_factory() as session:
        session.add(Battle(battle_id="burst-battle", phase="battle", turn_number=2))
        session.add_all(
            [
                BattleEvent(
                    event_id="burst-1",
                    battle_id="burst-battle",
                    turn_number=1,
                    event_type="effect_trigger",
                    actor_side="self",
                    actor_elf_id="elf-1",
                    payload_json=json.dumps(
                        {
                            "trigger_type": "burst",
                            "source_skill_id": "double-pulse",
                            "burst_effects": [
                                {
                                    "effect_key": "double-pulse:use_count",
                                    "modifier_type": "burst_use_count",
                                    "use_count_delta": 1,
                                }
                            ],
                        }
                    ),
                ),
                BattleEvent(
                    event_id="burst-2",
                    battle_id="burst-battle",
                    turn_number=2,
                    event_type="effect_trigger",
                    actor_side="self",
                    actor_elf_id="elf-ally",
                    payload_json=json.dumps(
                        {
                            "trigger_type": "burst",
                            "source_skill_id": "double-pulse",
                            "burst_effects": [
                                {
                                    "effect_key": "double-pulse:use_count",
                                    "modifier_type": "burst_use_count",
                                    "use_count_delta": 1,
                                }
                            ],
                        }
                    ),
                ),
            ]
        )
        session.commit()
        effects = BattleService(session)._collect_triggered_burst_effects(
            battle_id="burst-battle", actor_side="self", actor_elf_id="elf-1"
        )
        assert len(effects) == 1
        assert effects[0]["effect_key"] == "double-pulse:use_count"


def test_burst_deduplication_ignores_inheritance_listener_itself():
    effects = BattleService._dedupe_burst_effects(
        [
            {
                "effect_key": "skill:storm:inherit_all_burst",
                "source_kind": "skill",
                "field": "inherit_all",
            },
            {"effect_key": "skill:rocom_skill_a6bfdb6f16:energy:1"},
            {"modifier_type": "burst_history_inheritance"},
            {
                "effect_key": "skill:arc:power:40",
                "source_kind": "skill",
                "field": "power",
                "value": 40,
            },
            {
                "effect_key": "skill:arc:power:40",
                "source_kind": "skill",
                "field": "power",
                "value": 40,
            },
        ]
    )
    assert [effect["effect_key"] for effect in effects] == ["skill:arc:power:40"]


def test_staging_report_includes_package_dependencies(reference_db, tmp_path):
    data = json.loads(PILOT)
    data["package_id"] = "s5-pilot"
    used = {
        (branch["operation"], branch["revision"])
        for definition in data["definitions"]
        for branch in definition["branches"]
    }
    data["required_capabilities"] = [
        {"id": operation, "revision": revision} for operation, revision in sorted(used)
    ]
    report = stage(json.dumps(data).encode(), reference_db, tmp_path / "versions")
    assert report["package_id"] == "s5-pilot"
    assert len(report["required_capabilities"]) == len(used)
    assert report["test_vectors"] == 0


def test_no_duplicate_definition_binding_or_handler():
    with pytest.raises(ValueError, match="重复注册"):
        Registry(SlotPower, SlotPower)
    data = json.loads(PILOT)
    data["definitions"].append(data["definitions"][0])
    with pytest.raises(ValueError, match="定义 ID 重复"):
        compile_rules(json.dumps(data).encode())
    data["definitions"][-1] = {**data["definitions"][2], "id": "another_trait"}
    with pytest.raises(ValueError, match="重复绑定"):
        compile_rules(json.dumps(data).encode())


def test_after_use_shared_by_two_skills_and_trait():
    before = usage()
    result = plan(PROGRAM, before)
    assert [d.change for d in result.proposed] == [
        Change("current_power", 70, "set"),
        Change("current_power", 30, "set"),
        Change("dual_attack", 30, "permanent_percent_add"),
    ]
    assert [d.target for d in result.proposed] == ["a", "b", "one"]
    assert result == plan(PROGRAM, before) and before.slots[0].power == 50
    keys = frozenset(d.key for d in result.proposed)
    assert len(keys) == 3
    assert all(d.status == "duplicate" for d in plan(PROGRAM, before, keys).decisions)
    assert len(plan(PROGRAM, usage(use_index=2), keys).proposed) == 3
    assert len(plan(PROGRAM, usage(side="enemy", actor_id="two"), keys).proposed) == 3
    assert len(plan(PROGRAM, usage(form_id="different")).proposed) == 2
    assert [d.definition_id for d in plan(PROGRAM, usage(used_slot="b")).proposed] == [FLAME.id]


def test_skill_slot_position_condition_uses_current_transmitted_order():
    data = json.loads(PILOT)
    skill = next(item for item in data["definitions"] if item["id"] == BLOW.id)
    skill["branches"][0]["slot_positions"] = [2]
    program = compile_rules(json.dumps(data).encode())

    first_position = plan(program, usage())
    second_position = plan(
        program,
        usage(
            slots=(
                Slot(slot_id="x", skill_id=MOUNTAIN.id, power=15, confirmed=True),
                Slot(slot_id="a", skill_id=BLOW.id, power=50, confirmed=True),
            )
        ),
    )

    assert any(d.status == "skipped" and "1号位" in d.reason for d in first_position.decisions)
    assert any(d.status == "proposed" and d.change for d in second_position.decisions)


def test_unknown_and_hypotheses_cannot_create_effects():
    assert not plan(PROGRAM, usage(confirmed=False)).proposed
    a, b = usage().slots
    hypothetical = a.model_copy(update={"confirmed": False})
    assert not plan(PROGRAM, usage(slots=(hypothetical, b))).proposed
    unknown = plan(PROGRAM, usage(element=None))
    assert len(unknown.proposed) == 1 and unknown.decisions[-1].status == "unknown"
    assert (
        len(plan(PROGRAM, usage(slots=(a, b.model_copy(update={"confirmed": False})))).proposed)
        == 2
    )
    assert len(plan(PROGRAM, usage(element="水")).proposed) == 1


def test_same_value_two_writers_conflict_does_not_affect_other_targets():
    data = json.loads(PILOT)
    branches = data["definitions"][0]["branches"]
    branches.append({**branches[0], "key": "again"})
    data["definitions"][0]["pending"] = ["待核对另一分支"]
    result = plan(compile_rules(json.dumps(data).encode()), usage())
    assert [d.status for d in result.decisions] == ["conflict", "conflict", "proposed", "proposed"]
    assert result.pending and len(result.proposed) == 2


@pytest.mark.parametrize("layers", [None, 0, 1, 8])
def test_layers_are_distinct_from_missing_snapshot(layers):
    slot = Slot(slot_id="a", skill_id=ICE.id, confirmed=True)
    effects = (
        None
        if layers is None
        else (
            ActiveEffect(effect_id="effect_freeze", layers=layers),
            ActiveEffect(effect_id="effect_burn", layers=10),
        )
    )
    result = plan(PROGRAM, usage(slots=(slot,), element="ice", opponent_effects=effects))
    if layers is None:
        assert not result.proposed and result.decisions[0].status == "unknown"
    else:
        assert result.proposed[0].change == Change("energy", layers, "requested_gain")


def test_freeze_target_and_focus_energy():
    slot = Slot(slot_id="a", skill_id=FROST.id, confirmed=True)
    req = usage(slots=(slot,), element="ice")
    outcome = plan(PROGRAM, req).proposed[0]
    assert outcome.target == "two" and outcome.change == Change(
        "effect_freeze", 8, "requested_layers"
    )
    assert not plan(PROGRAM, req.model_copy(update={"opponent_id": None})).proposed
    focus = Slot(slot_id="a", skill_id=FOCUS.id, confirmed=True)
    energy = plan(PROGRAM, usage(slots=(focus,), element="普通")).proposed[0]
    assert energy.phase == "on_use" and energy.change == Change("energy", 5, "requested_gain")


def test_replay_is_bound_to_before_state_and_version(reference_db, tmp_path):
    stage(PILOT, reference_db, tmp_path, commit=True)
    expected, record = record_preview(PROGRAM, usage())
    saved = PreviewRecord.model_validate_json(record.model_dump_json())
    assert replay_preview(tmp_path, saved) == expected
    with pytest.raises(ValueError, match="不一致"):
        replay_preview(tmp_path, saved.model_copy(update={"before": usage(element="ice")}))
    version_file(tmp_path, "S5", "pilot.1").write_bytes(
        PILOT.replace(b'"value": 20', b'"value": 21')
    )
    with pytest.raises(ValueError, match="禁止重放"):
        replay_preview(tmp_path, saved)


def test_capture_current_battle_is_read_only_and_side_specific():
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Battle(battle_id="battle", phase="battle", turn_number=1))
        for elf in ("same", FORM):
            session.add(
                ElfDefinition(
                    elf_id=elf,
                    elf_name=elf,
                    avatar="",
                    element_types_json='["火"]',
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                )
            )
        for d, power in ((BLOW, 50), (MOUNTAIN, 15)):
            session.add(
                SkillDefinition(
                    skill_id=d.id,
                    skill_name=d.name,
                    element_type="fire",
                    base_power=power,
                    skill_category="physical",
                    base_energy_cost=1,
                    priority_modifier=0,
                )
            )
        session.flush()
        for side in Side:
            session.add(
                BattleElfState(
                    state_id=f"{side}_state",
                    battle_id="battle",
                    side=side,
                    elf_id="same",
                    elf_name="同种",
                    avatar="",
                    panel_stats_json="{}",
                    is_active_elf=True,
                    runtime_form_elf_id=FORM if side == Side.SELF else None,
                )
            )
            for index, d in enumerate((BLOW, MOUNTAIN)):
                session.add(
                    BattleSkillSlot(
                        slot_id=f"{side}{index}",
                        battle_id="battle",
                        side=side,
                        elf_id="same",
                        skill_id=d.id,
                        slot_index=index,
                        current_power=60 if index == 0 else None,
                    )
                )
        effects = (
            ("rain", "field", "weather", None),
            ("our", "side", "mark", "self"),
            ("their", "side", "mark", "enemy"),
            ("not_a_mark", "side", "skill_modifier", "enemy"),
            ("frost", "elf", "abnormal", "enemy"),
        )
        for key, scope, category, _ in effects:
            session.add(
                EffectDefinition(
                    effect_id=key,
                    effect_name=key,
                    category=category,
                    polarity="neutral",
                    display_group=category,
                    owner_scope=scope,
                    target_scope=scope,
                    attach_target_type=scope,
                )
            )
        session.flush()
        for key, scope, category, side in effects:
            session.add(
                BattleEffectInstance(
                    instance_id=key,
                    battle_id="battle",
                    owner_side=side,
                    effect_id=key,
                    owner_scope=scope,
                    category=category,
                    owner_elf_id="same" if scope == "elf" else None,
                    layers=3,
                )
            )
        session.commit()

        def capture(side, response=None):
            return capture_current_use(
                session,
                battle_id="battle",
                side=side,
                action_id="action",
                used_slot=f"{side}0",
                confirmed=True,
                response=response,
            )

        before = capture(Side.SELF)
        assert before.conditions.opponent_form_id == "same"
        assert before.conditions.weather == ("rain",)
        assert before.conditions.opponent_marks == (ActiveEffect(effect_id="their", layers=3),)
        assert before.opponent_effects == (ActiveEffect(effect_id="frost", layers=3),)
        assert capture(Side.ENEMY).conditions.opponent_form_id == FORM
        assert before.response is None and capture(Side.SELF, "failed").response == "failed"
        assert before.actor_id == "self_state" and before.opponent_id == "enemy_state"
        assert before.form_id == FORM and len(before.slots) == 2
        assert before.slots[0].power == 60
        assert before.slots[0].power_is_runtime is True
        assert before.slots[0].energy == 1
        assert before.slots[0].energy_is_runtime is False
        assert before.slots[1].power == 15
        assert before.slots[1].power_is_runtime is False
        assert [d.change.value for d in plan(PROGRAM, before).proposed] == [80, 30, 30]
        enemy = plan(PROGRAM, capture(Side.ENEMY))
        assert len(enemy.proposed) == 1 and enemy.decisions[1].status == "unknown"
        assert not session.new and not session.dirty and not session.deleted
        assert (
            session.scalar(
                select(BattleSkillSlot.current_power).where(BattleSkillSlot.slot_id == "self0")
            )
            == 60
        )


def test_capture_event_use_reuses_saved_completion_and_immunity_facts():
    """技能事件适配层必须从历史载荷读取事实，不重新猜测当前状态。"""
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Battle(battle_id="battle", phase="battle", turn_number=2))
        session.flush()
        for side in Side:
            session.add(
                ElfDefinition(
                    elf_id=f"{side}_elf",
                    elf_name=f"{side} elf",
                    avatar="",
                    element_types_json='["火"]',
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                )
            )
        session.flush()
        for side in Side:
            session.add(
                BattleElfState(
                    state_id=f"{side}_state",
                    battle_id="battle",
                    side=side,
                    elf_id=f"{side}_elf",
                    elf_name=f"{side} elf",
                    avatar="",
                    panel_stats_json="{}",
                    is_active_elf=True,
                )
            )
        session.add(
            SkillDefinition(
                skill_id=BLOW.id,
                skill_name=BLOW.name,
                element_type="fire",
                base_power=50,
                skill_category="physical",
                base_energy_cost=1,
                priority_modifier=0,
            )
        )
        session.flush()
        session.add(
            BattleSkillSlot(
                slot_id="event_slot",
                battle_id="battle",
                side=Side.SELF.value,
                elf_id="self_elf",
                skill_id=BLOW.id,
                slot_index=0,
            )
        )
        session.add(
            EffectDefinition(
                effect_id="effect_charge_ready",
                effect_name="蓄力准备",
                category="action_rule",
                polarity="neutral",
                display_group="battle",
                owner_scope="elf",
                target_scope="self",
                attach_target_type="elf",
            )
        )
        session.flush()
        session.add(
            BattleEffectInstance(
                instance_id="charge_ready",
                battle_id="battle",
                effect_id="effect_charge_ready",
                category="action_rule",
                owner_scope="elf",
                owner_side=Side.SELF.value,
                owner_elf_id="self_elf",
                source_skill_id=BLOW.id,
                applied_turn=1,
                layers=1,
                is_active=False,
            )
        )
        event = BattleEvent(
            event_id="event_skill_facts",
            battle_id="battle",
            turn_number=2,
            event_type=BattleEventType.SKILL_USE.value,
            actor_side=Side.SELF.value,
            actor_elf_id="self_elf",
            target_side=Side.ENEMY.value,
            target_elf_id="enemy_elf",
            skill_id=BLOW.id,
            skill_confirmed=True,
            payload_json=dumps_json(
                {
                    "skill_completion": "completed",
                    "target_poison_immunity": False,
                    "hit_count": 2,
                    "hit_index": 2,
                    "hit_result": "connected",
                    "hit_damage": 17,
                    "charge_release_outcome": "success",
                    "charge_received_attack": True,
                    "charge_received_attack_power": 120,
                    "skill_runtime": {
                        "slot_id": "event_slot",
                        "charge": {"phase": "charge_released", "charged_skill_id": BLOW.id},
                    },
                }
            ),
        )
        session.add(event)
        session.flush()
        saved = json.loads(event.payload_json)
        saved["skill_runtime"]["rule_input"] = freeze_skill_input(session, event, "event_slot")
        assert "unavailable" not in saved["skill_runtime"]["rule_input"]
        event.payload_json = dumps_json(saved)
        session.commit()

        use = capture_event_use(session, event)
        assert use.action_id == event.event_id
        assert use.used_slot == "event_slot"
        assert use.skill_completion == "completed"
        assert use.target_poison_immunity is False
        assert use.hit_count == 2
        assert use.hit_index == 2
        assert use.hit_result == "connected"
        assert use.hit_damage == 17
        assert use.charge is not None
        assert use.charge.outcome == "success"
        assert use.charge.ready_skill_id == BLOW.id
        assert use.charge.started_turn == 1
        assert use.charge.received_attack is True
        assert use.charge.received_attack_power == 120
        assert not session.new and not session.dirty and not session.deleted
        preview, record = record_saved_skill_event_preview(session, event, PROGRAM)
        assert preview.before.action_id == event.event_id
        assert record.before.skill_completion == "completed"
        assert record.before.hit_index == 2
        assert record.before.charge is not None
        assert record.before.charge.received_attack_power == 120
        assert record.before.charge.ready_skill_id == BLOW.id
        assert not session.new and not session.dirty and not session.deleted


        saved["skill_runtime"].pop("rule_input")
        event.payload_json = dumps_json(saved)
        session.commit()
        with pytest.raises(ValueError, match="缺少行动前冻结输入"):
            capture_event_use(session, event)


def test_capture_event_use_rejects_completed_middle_hit():
    """历史事件不能把连击中间段伪装成整招完成。"""
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Battle(battle_id="battle", phase="battle", turn_number=1))
        session.flush()
        for side in Side:
            session.add(
                ElfDefinition(
                    elf_id=f"{side}_elf",
                    elf_name=f"{side} elf",
                    avatar="",
                    element_types_json='["火"]',
                    base_hp_talent=100,
                    base_physical_attack_talent=100,
                    base_physical_defense_talent=100,
                    base_magic_attack_talent=100,
                    base_magic_defense_talent=100,
                    base_speed_talent=100,
                )
            )
        session.flush()
        for side in Side:
            session.add(
                BattleElfState(
                    state_id=f"{side}_state",
                    battle_id="battle",
                    side=side,
                    elf_id=f"{side}_elf",
                    elf_name=f"{side} elf",
                    avatar="",
                    panel_stats_json="{}",
                    is_active_elf=True,
                )
            )
        session.add(
            SkillDefinition(
                skill_id=BLOW.id,
                skill_name=BLOW.name,
                element_type="fire",
                base_power=50,
                skill_category="physical",
                base_energy_cost=1,
                priority_modifier=0,
            )
        )
        session.flush()
        session.add(
            BattleSkillSlot(
                slot_id="event_slot",
                battle_id="battle",
                side=Side.SELF.value,
                elf_id="self_elf",
                skill_id=BLOW.id,
                slot_index=0,
            )
        )
        session.add(
            BattleEvent(
                event_id="event_middle_hit",
                battle_id="battle",
                turn_number=1,
                event_type=BattleEventType.SKILL_USE.value,
                actor_side=Side.SELF.value,
                actor_elf_id="self_elf",
                target_side=Side.ENEMY.value,
                target_elf_id="enemy_elf",
                skill_id=BLOW.id,
                skill_confirmed=True,
                payload_json=dumps_json(
                    {
                        "skill_completion": "completed",
                        "hit_count": 2,
                        "hit_index": 1,
                        "skill_runtime": {"slot_id": "event_slot"},
                    }
                ),
            )
        )
        session.commit()
        with pytest.raises(ValueError, match="最后一段"):
            capture_event_use(session, session.get(BattleEvent, "event_middle_hit"))


def _history():
    effect = dict(kind="effect_added", actor_id="one", target_id="two", subject="effect_freeze")
    first = dict(**effect, event_id="first", turn=1, amount=8)
    return dict(
        battle_id="battle",
        turn=2,
        complete=["effect_added", "energy_spent", "skill_used"],
        facts=[
            first,
            first,
            dict(**effect, event_id="second", turn=2, amount=3),
            dict(first, event_id="other-target", target_id="three", amount=5),
            dict(first, event_id="other-actor", actor_id="two", amount=15),
            dict(kind="energy_spent", actor_id="one", event_id="pay", turn=1, amount=6),
            dict(
                kind="skill_used",
                actor_id="one",
                event_id="cast",
                turn=1,
                amount=1,
                subject=FOCUS.id,
            ),
        ],
    )


@pytest.mark.parametrize(
    ("metric", "scope", "target", "expected"),
    [
        ("applications", "battle", "all", 3),
        ("applications", "battle", "current_opponent", 2),
        ("layers_added", "battle", "current_opponent", 11),
        ("largest_application", "battle", "current_opponent", 8),
        ("layers_added", "turn", "current_opponent", 3),
        ("energy_spent", "battle", "all", 6),
        ("uses", "battle", "all", 1),
    ],
)
def test_history_counting(metric, scope, target, expected):
    from app.battle_engine.counters import CountGate

    gate = CountGate(
        metric=metric,
        scope=scope,
        target=target,
        minimum=1,
        subject={"energy_spent": None, "uses": FOCUS.id}.get(metric, "effect_freeze"),
    )
    assert gate.read(usage(history=_history())) == expected
    assert gate.read(usage(history=dict(_history(), complete=[]))) is None


def test_history_is_strict():
    history = _history()
    for update in [{"turn": 1}, {"battle_id": "other"}]:
        with pytest.raises(ValueError):
            usage(history={**history, **update})
    history["facts"].append(dict(history["facts"][0], amount=1))
    with pytest.raises(ValueError, match="冲突"):
        usage(history=history)


def test_new_rule_from_data_without_engine_changes(reference_db, tmp_path):
    # 人工构造测试分支，并不代表实际技能条件。
    data = json.loads(PILOT)
    data["version"] = "counter.test"
    branch = data["definitions"][0]["branches"][0]
    branch["params"]["requires"] = dict(
        metric="applications",
        subject="effect_freeze",
        scope="battle",
        target="current_opponent",
        minimum=2,
    )
    raw = json.dumps(data).encode()
    assert stage(raw, reference_db, tmp_path, commit=True)["created"]
    program = compile_rules(raw)
    assert plan(program, usage()).decisions[0].status == "unknown"
    assert plan(program, usage(history=dict(_history(), facts=[]))).decisions[0].status == "skipped"
    result, rec = record_preview(program, usage(history=_history()))
    assert result.decisions[0].status == "proposed"
    assert result.decisions[0].reason == "applications 2 / 2"
    assert replay_preview(tmp_path, rec) == result
    branch["params"]["requires"]["subject"] = "unavailable"
    report = stage(json.dumps(data).encode(), reference_db, tmp_path / "missing", commit=True)
    assert report["errors"] and not report["created"]


@pytest.mark.parametrize(
    ("forms_json", "turn_number", "expected"),
    [
        (None, 1, True),
        (None, 2, False),
        ('{"ability":{"name":"连续负荷","description":"延长迸发一回合"}}', 2, True),
        ('{"ability":{"name":"连续负荷","description":"延长迸发一回合"}}', 3, False),
    ],
)
def test_burst_window_supports_continuous_burden(
    session_factory, forms_json, turn_number, expected
):
    with session_factory() as session:
        session.add(Battle(battle_id="window-battle", phase="battle", turn_number=turn_number))
        session.add(
            ElfDefinition(
                elf_id="window-elf",
                elf_name="窗口精灵",
                avatar="",
                element_types_json='["火"]',
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
                forms_json=forms_json,
            )
        )
        session.flush()
        session.add(
            BattleElfState(
                state_id="window-state",
                battle_id="window-battle",
                side="self",
                elf_id="window-elf",
                elf_name="窗口精灵",
                avatar="",
                panel_stats_json="{}",
                is_active_elf=True,
                last_switch_turn=0,
            )
        )
        session.commit()
        context = BattleService(session)._burst_window_context(
            battle_id="window-battle",
            actor_side="self",
            actor_elf_id="window-elf",
            turn_number=turn_number,
        )
        assert context["active"] is expected
        assert context["duration_turns"] == (2 if forms_json else 1)


def test_burst_window_reopens_after_manual_switch_or_return(session_factory):
    with session_factory() as session:
        session.add(Battle(battle_id="return-battle", phase="battle", turn_number=4))
        session.add(
            ElfDefinition(
                elf_id="return-elf",
                elf_name="返场精灵",
                avatar="",
                element_types_json='["火"]',
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        session.flush()
        session.add(
            BattleElfState(
                state_id="return-state",
                battle_id="return-battle",
                side="self",
                elf_id="return-elf",
                elf_name="返场精灵",
                avatar="",
                panel_stats_json="{}",
                is_active_elf=True,
                last_switch_turn=4,
            )
        )
        session.commit()
        service = BattleService(session)
        assert service._burst_window_context(
            battle_id="return-battle", actor_side="self", actor_elf_id="return-elf", turn_number=4
        )["active"]
        assert not service._burst_window_context(
            battle_id="return-battle", actor_side="self", actor_elf_id="return-elf", turn_number=5
        )["active"]


def test_entry_context_replays_the_entry_event_before_a_later_return(session_factory):
    """历史技能应按当时的入场事件判断，不受之后返场覆盖。"""
    with session_factory() as session:
        session.add(Battle(battle_id="history-entry-battle", phase="battle", turn_number=5))
        session.add(
            ElfDefinition(
                elf_id="history-entry-elf",
                elf_name="history elf",
                avatar="",
                element_types_json='["fire"]',
                base_hp_talent=100,
                base_physical_attack_talent=100,
                base_physical_defense_talent=100,
                base_magic_attack_talent=100,
                base_magic_defense_talent=100,
                base_speed_talent=100,
            )
        )
        session.flush()
        session.add(
            BattleElfState(
                state_id="history-entry-state",
                battle_id="history-entry-battle",
                side="self",
                elf_id="history-entry-elf",
                elf_name="history elf",
                avatar="",
                panel_stats_json="{}",
                is_active_elf=True,
                last_switch_turn=5,
            )
        )
        session.add_all(
            [
                BattleEvent(
                    event_id="entry-turn-2",
                    battle_id="history-entry-battle",
                    turn_number=2,
                    event_type=BattleEventType.SWITCH_ELF.value,
                    actor_side="self",
                    target_side="self",
                    target_elf_id="history-entry-elf",
                    payload_json=json.dumps(
                        {"entry_turn": 2, "entry_reason": "switch"}
                    ),
                ),
                BattleEvent(
                    event_id="entry-turn-5",
                    battle_id="history-entry-battle",
                    turn_number=5,
                    event_type=BattleEventType.SWITCH_ELF.value,
                    actor_side="self",
                    target_side="self",
                    target_elf_id="history-entry-elf",
                    payload_json=json.dumps(
                        {
                            "entry_turn": 5,
                            "entry_reason": "return",
                            "switch_mode": "return_to_field",
                        }
                    ),
                ),
            ]
        )
        session.commit()
        state = session.get(BattleElfState, "history-entry-state")
        state.is_active_elf = False
        context = resolve_entry(session, state, 2, live=False)
        assert context.entry_turn == 2
        assert context.entry_event_id == "entry-turn-2"
        assert context.entry_reason == "switch"
        assert resolve_entry(session, state, 2) is None
        later = session.get(BattleEvent, "entry-turn-5")
        later.action_order = 3
        session.flush()
        assert resolve_entry(session, state, 5, order=2, live=False).entry_turn == 2
        assert resolve_entry(session, state, 5, order=4, live=False).entry_reason == "return"
        later.is_voided = True
        session.flush()
        assert resolve_entry(session, state, 5, live=False).entry_turn == 2
