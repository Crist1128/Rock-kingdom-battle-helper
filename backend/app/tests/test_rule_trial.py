"""副本试写、回滚和候选封存不会修改来源数据库或覆盖旧 JSON。"""

import json
import sqlite3

import pytest

from app.services.rule_trial_service import trial


@pytest.fixture()
def trial_source(tmp_path):
    database = tmp_path / "source.db"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE skill_definition (
                skill_id TEXT PRIMARY KEY,skill_name TEXT,raw_description TEXT,
                base_power INTEGER,base_energy_cost INTEGER,skill_category TEXT,
                element_type TEXT,damage_rule_json TEXT,hit_rule_json TEXT,
                effect_operations_json TEXT,deleted_at TEXT);
            CREATE TABLE elf_definition (elf_id TEXT,forms_json TEXT,deleted_at TEXT);
            CREATE TABLE effect_definition (effect_id TEXT,owner_scope TEXT,deleted_at TEXT);
        """)
        db.execute("INSERT INTO skill_definition VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
            "attack", "试验攻击", "造成物伤。", 30, 1, "physical", "fire",
            '{"preserved":true}', None, "[]", None,
        ))
    raw = dict(
        format_version="battle-rules/1", season="T", version="trial.1", definitions=[dict(
            id="attack", name="试验攻击", kind="skill", source="test",
            branches=[dict(key="growth", phase="after_use", target="source_slot",
                           operation="slot_power", revision=1, params=dict(mode="add", value=20))],
            provenance=dict(source_key="attack", description="造成物伤。", basis=dict(
                category="physical", element="fire", energy=2, power=50, hits=1, reduction=None,
            )),
        )],
    )
    return database, raw


def test_trial_checks_writes_rollback_and_staging_idempotence(trial_source):
    database, package = trial_source
    original = database.read_bytes()
    report = trial(json.dumps(package).encode(), database)
    assert not report["errors"] and not report["activated"]
    assert report["source_read_only"] and report["dry_run"]
    assert report["summary"]["base_field_trial_writes"] == 2
    assert report["summary"]["rollback_verified"] and report["summary"]["staging_idempotent"]
    row = report["definitions"][0]
    assert row["legacy_rule_fields"] == ["damage_rule_json"]
    assert row["comparison_status"] == "unassessed"
    assert row["formal_comparison_scope"] is None
    assert row["minimum_fact_audit"]["status"] == "planned"
    assert report["summary"]["minimum_fact_audit_runtime_errors"] == 0
    assert database.read_bytes() == original
    assert sorted(path.name for path in database.parent.iterdir()) == ["source.db"]


def test_trial_reference_failure_has_no_writes(trial_source):
    database, package = trial_source
    original = database.read_bytes()
    package["definitions"][0]["name"] = "错误名称"
    report = trial(json.dumps(package).encode(), database)
    assert report["errors"] and "summary" not in report
    assert database.read_bytes() == original


def test_trial_rehearses_dedication_without_modifying_source(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.data_pipeline.effects.importer import import_effect_definitions
    from app.db.base import Base
    from app.models.static import SkillDefinition
    from app.tests.test_core_default_skill import _seed_static_rules
    from app.tests.test_dedication_service import _effect_row

    database = tmp_path / "source.db"
    engine = create_engine("sqlite:///" + database.as_posix())
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _seed_static_rules(session)
        import_effect_definitions(session, [_effect_row("power")])
        skill = session.get(SkillDefinition, "skill_attack")
        skill.raw_description = "造成物伤，己方队伍获得1次奉献：威力+20。"
        session.commit()
    engine.dispose()
    original = database.read_bytes()
    package = dict(format_version="battle-rules/1", season="T", version="trial.2",
                   definitions=[dict(
                       id="skill_attack", name="测试攻击", kind="skill", source="test",
                       branches=[dict(key="gain", phase="after_use", target="actor_side",
                                      operation="dedication_gain", revision=1,
                                      params=dict(kinds=["power"], layers=1))],
                   )])
    report = trial(json.dumps(package).encode(), database, mechanisms=True)
    assert not report["errors"] and not report["activated"]
    assert report["summary"]["duplicate_risks"] == 0
    assert report["summary"]["description_differences"] == 0
    assert report["definitions"][0]["description_matches"] is None
    assert report["rehearsal"]["rollback_verified"]
    case, = report["rehearsal"]["cases"]
    assert case["combined_status"] == "verified" and case["status"] == "matched"
    assert case["idempotent"] and case["replay_verified"] and case["void_verified"]
    assert database.read_bytes() == original


def test_trial_unknown_power_never_replaces_static_power(trial_source):
    database, package = trial_source
    package["definitions"][0]["provenance"]["basis"].update(power=None, energy=1)
    report = trial(json.dumps(package).encode(), database)
    assert report["summary"]["base_field_trial_writes"] == 0
    assert report["definitions"][0]["base_changes"] == []


@pytest.mark.parametrize("tags,expected", [('["defense"]', "compatible_storage"),
                                          ('["other"]', "requires_review")])
def test_trial_distinguishes_compatible_defense_storage(trial_source, tags, expected):
    database, package = trial_source
    with sqlite3.connect(database) as db:
        db.execute("ALTER TABLE skill_definition ADD COLUMN tags_json TEXT")
        db.execute("UPDATE skill_definition SET skill_category='status',tags_json=?", (tags,))
    basis = package["definitions"][0]["provenance"]["basis"]
    basis.update(category="defense", power=30, energy=1)
    original = database.read_bytes()
    report = trial(json.dumps(package).encode(), database)
    assert report["definitions"][0]["base_changes"][0]["classification"] == expected
    assert report["summary"]["base_changes_by_classification"] == {expected: 1}
    assert database.read_bytes() == original


def test_shared_adapter_is_only_a_comparison_scope(trial_source):
    database, package = trial_source
    from app.battle_engine.mark_rules import WISH
    package["definitions"][0]["provenance"]["description"] = WISH
    report = trial(json.dumps(package).encode(), database)
    assert report["definitions"][0]["formal_comparison_scope"] == "group_skill_service.complete"
    assert not report["definitions"][0]["description_matches"]
    assert not report["activated"] and report["activation_blockers"]


def test_starwatch_adapter_scope_requires_exact_trait_description():
    from app.battle_engine.lifecycle import STARWATCH
    from app.services.rule_trial_service import _formal_scope

    assert _formal_scope("trait", STARWATCH) == (
        "turn_settlement_service._settle_starfall_damage"
    )
    assert _formal_scope("skill", STARWATCH) is None
    assert _formal_scope("trait", STARWATCH + "未确认内容") is None


def test_legacy_inventory_reports_exact_overlap_without_claiming_safety():
    from app.services.rule_trial_service import _legacy_details, _legacy_mapping

    details = _legacy_details({
        "damage_rule_json": json.dumps({"manual_review": {"future_hooks": [
            {"hook_type": "power_add", "status": "reserved"},
        ]}}),
        "hit_rule_json": json.dumps({"hit_count": 2}),
        "effect_operations_json": json.dumps([
            {"op_type": "add_layers", "effect_id": "effect_poison"},
            {"operation": "add_layers", "effect_id": "effect_poison"},
            {"operation": "clear_effects", "effect_id": "effect_burn"},
        ]),
    }, ["add_layers", "slot_power"])

    assert details["field_keys"]["hit_rule_json"] == ["hit_count"]
    assert details["effect_operation_types"] == ["add_layers", "clear_effects"]
    assert len(details["effect_signatures"]) == 3
    assert details["future_hooks"] == [{"hook_type": "power_add", "status": "reserved"}]
    assert details["exact_operation_name_overlap"] == ["add_layers"]
    mapping = _legacy_mapping(
        ["damage_rule_json", "hit_rule_json", "effect_operations_json"],
        details["effect_operation_types"], details["future_hooks"],
        details["exact_operation_name_overlap"], None,
    )
    assert mapping["status"] == "blocked_direct_overlap"
    assert mapping["requires_event_vector"]

    semantic = _legacy_mapping(
        ["effect_operations_json"], ["apply_effect"], [], [], None, True,
    )
    assert semantic["status"] == "blocked_semantic_overlap"


@pytest.mark.parametrize(("fields", "operations", "hooks", "scope", "expected"), [
    (("damage_rule_json", "hit_rule_json"), (), (), None, "legacy_formula_compatibility"),
    (("effect_operations_json",), ("clear_effects",), (), None,
     "semantic_effect_overlap_review"),
    (("damage_rule_json",), (), ({"status": "executable"},), None,
     "executable_hook_overlap_review"),
    (("damage_rule_json",), (), ({"status": "reserved"},), None,
     "future_hook_inventory_only"),
    ((), (), (), "group_skill_service.complete", "shared_adapter_overlap_review"),
    ((), (), (), None, "candidate_only"),
])
def test_legacy_mapping_classifies_every_source_without_claiming_migration(
    fields, operations, hooks, scope, expected,
):
    from app.services.rule_trial_service import _legacy_mapping

    result = _legacy_mapping(list(fields), list(operations), list(hooks), [], scope)
    assert result["status"] == expected
    assert "reason" in result and "requires_event_vector" in result


def test_declared_dependencies_remove_only_the_dependency_warning(trial_source):
    database, package = trial_source
    package["required_capabilities"] = [dict(id="slot_power", revision=1)]
    report = trial(json.dumps(package).encode(), database)
    assert report["summary"]["declared_capabilities"] == 1
    assert not any("能力依赖" in row for row in report["activation_blockers"])
    assert any("验收向量" in row for row in report["activation_blockers"])


def test_trial_reports_a_mapping_for_every_definition(trial_source):
    database, package = trial_source
    report = trial(json.dumps(package).encode(), database)
    rows = report["definitions"]
    assert len(rows) == report["summary"]["definitions"]
    assert all({"status", "reason", "requires_event_vector"} <= row["legacy_mapping"].keys()
               for row in rows)
    assert all(row["event_vector_plan"] is None
               for row in rows if not row["legacy_mapping"]["requires_event_vector"])
    assert report["summary"]["legacy_mapping_status"] == {"legacy_formula_compatibility": 1}


def test_missing_source_is_not_created(trial_source):
    database, package = trial_source
    missing = database.with_name("missing.db")
    with pytest.raises(sqlite3.OperationalError):
        trial(json.dumps(package).encode(), missing)
    assert not missing.exists()


def test_trial_rejects_failed_embedded_acceptance_before_copying(trial_source):
    database, package = trial_source
    package["test_vectors"] = [dict(
        id="growth_must_be_50", use=dict(
            battle_id="acceptance", action_id="action", actor_id="actor", side="self",
            form_id="form", used_slot="slot", confirmed=True, skill_completion="completed",
            slots=[dict(slot_id="slot", skill_id="attack", power=30, confirmed=True)],
        ), expected_decisions=[dict(
            definition_id="attack", branch="growth", phase="after_use", status="proposed",
            target="slot", change=dict(field="current_power", value=50, unit="set"),
        )],
    )]
    assert not trial(json.dumps(package).encode(), database)["errors"]
    original = database.read_bytes()
    package["definitions"][0]["branches"][0]["params"]["value"] = 30
    with pytest.raises(ValueError, match="测试用例.*未通过"):
        trial(json.dumps(package).encode(), database)
    assert database.read_bytes() == original
