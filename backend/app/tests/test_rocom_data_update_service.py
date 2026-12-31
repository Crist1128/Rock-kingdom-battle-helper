"""Tests for rocom data update job safety and progress behavior."""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.data_pipeline.rocom.importer import upsert_skill
from app.db.base import Base
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.static import EffectDefinition, SkillDefinition
from app.seed.core_natures import NatureSeedResult
from app.seed.core_skills import CoreSkillSeedResult
from app.services import rocom_data_update_service as service
from app.services.rocom_data_update_service import ProjectBootstrapLocalParams, RocomUpdateParams
from app.utils.json import dumps_json, loads_json


@pytest.fixture(autouse=True)
def clear_rocom_update_jobs():
    """Keep in-memory job registry isolated between tests."""
    with service._jobs_lock:
        service._jobs.clear()
    yield
    with service._jobs_lock:
        service._jobs.clear()


@pytest.fixture()
def db_session() -> Iterator[Session]:
    """Create an isolated in-memory database for project seed import tests."""
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, future=True)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_validate_update_params_rejects_limited_commit_refresh() -> None:
    """A partial scrape must not be committed as a full static refresh."""
    params = RocomUpdateParams(commit=True, refresh_static=True, limit=3)

    with pytest.raises(ValueError):
        service._validate_update_params(params)


def test_validate_update_params_allows_limited_dry_run_refresh() -> None:
    """Limited refresh is allowed when commit is false because the transaction rolls back."""
    params = RocomUpdateParams(commit=False, refresh_static=True, limit=3)

    service._validate_update_params(params)


def test_validate_update_params_rejects_new_only_refresh_static() -> None:
    """New-only mode must not soft-delete missing rows as a full refresh."""
    params = RocomUpdateParams(update_mode="new_only", refresh_static=True)

    with pytest.raises(ValueError):
        service._validate_update_params(params)


def test_create_rocom_update_job_rejects_dangerous_params_without_polluting_jobs() -> None:
    """Dangerous params should fail before a background job is registered."""
    params = RocomUpdateParams(commit=True, refresh_static=True, limit=3)

    with pytest.raises(ValueError):
        service.create_rocom_update_job(params)

    assert service.list_rocom_update_jobs() == []


def test_rocom_update_job_progress_is_returned_in_status() -> None:
    """Progress updates should be visible through the job status payload."""
    job = service.create_rocom_update_job(RocomUpdateParams())

    service._update_job_progress(
        job["job_id"],
        {"stage": "scrape_sprites", "message": "test", "current": 1, "total": 2, "percent": 50},
    )

    status = service.get_rocom_update_job(job["job_id"])
    assert status is not None
    assert status["progress"]["stage"] == "scrape_sprites"
    assert status["progress"]["percent"] == 50


def test_create_project_bootstrap_local_job_records_job_type() -> None:
    """Empty-database bootstrap should use the shared progress job registry."""
    job = service.create_project_bootstrap_local_job(
        ProjectBootstrapLocalParams(cleaned_dir="data/rocom/cleaned", commit=False)
    )

    assert job["job_type"] == "bootstrap_local"
    assert job["status"] == "queued"
    assert job["params"]["cleaned_dir"] == "data/rocom/cleaned"


def test_import_dataset_with_transaction_can_ensure_core_in_same_transaction(monkeypatch) -> None:
    """Bootstrap core rules must be merged into the dataset import transaction."""

    class FakeSession:
        def __init__(self) -> None:
            self.events: list[str] = []

        def commit(self) -> None:
            self.events.append("commit")

        def rollback(self) -> None:
            self.events.append("rollback")

        def close(self) -> None:
            self.events.append("close")

    fake_db = FakeSession()

    monkeypatch.setattr(service, "init_db", lambda: None)
    monkeypatch.setattr(service, "SessionLocal", lambda: fake_db)
    monkeypatch.setattr(
        service,
        "ensure_core_natures",
        lambda db: db.events.append("ensure_natures")
        or NatureSeedResult(expected_count=30, created=30, updated=0, restored=0),
    )
    monkeypatch.setattr(
        service,
        "ensure_core_skills",
        lambda db: db.events.append("ensure_core_skills")
        or CoreSkillSeedResult(expected_count=1, created=1, updated=0, restored=0),
    )
    monkeypatch.setattr(
        service,
        "import_dataset",
        lambda db, dataset, refresh_static=False: db.events.append("import_dataset")
        or {"elves": {"created": 1}, "refresh_static": refresh_static},
    )
    monkeypatch.setattr(
        service,
        "import_project_seed_rules",
        lambda db: db.events.append("import_project_seed_rules") or {"effect_seed_files": []},
    )

    import_summary, project_rule_summary, transaction = service._import_dataset_with_transaction(
        dataset=object(),
        commit=True,
        refresh_static=True,
        ensure_core=True,
    )

    assert transaction == "committed"
    assert import_summary["refresh_static"] is True
    assert project_rule_summary["core_rules"]["natures"]["created"] == 30
    assert project_rule_summary["core_rules"]["core_skills"]["created"] == 1
    assert fake_db.events == [
        "ensure_natures",
        "ensure_core_skills",
        "import_dataset",
        "import_project_seed_rules",
        "commit",
        "close",
    ]


def test_import_project_seed_rules_adds_effects_and_updates_strength_skill(
    db_session: Session,
) -> None:
    """Project seed import should make cleaned rocom skill operations executable on an empty DB."""
    db_session.add(
        SkillDefinition(
            skill_id="rocom_skill_5656feeb59",
            skill_name="力量增效",
            element_type="普通",
            skill_category="status",
            base_power=None,
            base_energy_cost=1,
            priority_modifier=0,
            effect_operations_json=dumps_json(
                [
                    {
                        "operation": "apply_effect",
                        "effect_id": "effect_physical_attack_up_layered",
                        "target": "actor_side",
                        "layers": 10,
                    }
                ]
            ),
        )
    )
    db_session.commit()

    summary = service.import_project_seed_rules(db_session)

    effect = db_session.get(EffectDefinition, "effect_physical_attack_up_layered")
    skill = db_session.get(SkillDefinition, "rocom_skill_5656feeb59")
    assert effect is not None
    assert effect.owner_scope == "elf"
    assert effect.stack_rule == "add_layers"
    assert skill is not None
    operations = loads_json(skill.effect_operations_json, [])
    assert operations[0]["op_type"] == "apply_effect"
    assert operations[0]["layers"] == 10
    assert summary["effect_seed_files"]
    assert summary["skill_review_seed_files"][0]["skills_updated"] == 1


def test_s6_effects_preloaded_and_legacy_fallback_match(db_session: Session) -> None:
    """旧包自动补录与全量导入必须一致，且两者都能回滚。"""
    from app.data_pipeline.static_rule_sync import check_effect_definition_seed_sync
    from app.seed.s6_effects import S6_EFFECTS, ensure_s6_effect

    paths = [S6_EFFECTS]
    ids = {
        "effect_grating_mark", "effect_web_ignore_resistance", "effect_force_field_once",
        "effect_metal_dust_poison", "effect_same_element_only",
    }

    def pending():
        check = check_effect_definition_seed_sync(db_session, effect_json_paths=paths)
        assert not check["errors"]
        return {row["effect_id"] for row in check["pending_items"]}

    assert pending() == ids
    for key in ids:
        ensure_s6_effect(db_session, key)
    assert not pending()
    db_session.rollback()
    assert pending() == ids
    service.import_project_seed_rules(db_session)
    assert not pending()
    assert check_effect_definition_seed_sync(db_session)["pending_count"] == 0
    assert db_session.get(EffectDefinition, "effect_grating_mark").max_layers == 99
    assert db_session.get(EffectDefinition, "effect_skill_permanent_dual_attack")
    db_session.rollback()
    assert pending() == ids


def test_refresh_keeps_s6_rule_data_and_rejects_stale_input(db_session: Session) -> None:
    from app.data_pipeline.static_rule_sync import sync_structured_skill_rules

    row = dict(
        skill_id="rocom_skill_7d018a5a13", skill_name="快速移动", element_type="normal",
        skill_category="status", base_energy_cost=1, priority_modifier=0,
        raw_description="自己获得速度+70，应对防御：改为速度+140。",
        data_version="nrc_s6_20261231", effect_operations_json='[{"layers":7}]',
    )
    db_session.add(SkillDefinition(**row))
    db_session.flush()
    upsert_skill(db_session, dict(row, data_version="new", effect_operations_json=None))
    service.import_project_seed_rules(db_session)
    result = sync_structured_skill_rules(db_session, skill_ids=[row["skill_id"]], commit=True)
    assert result["applied_skill_count"] == 0
    skill = db_session.get(SkillDefinition, row["skill_id"])
    assert skill.data_version == row["data_version"]
    assert skill.effect_operations_json == row["effect_operations_json"]
    with pytest.raises(ValueError, match="快速移动"):
        upsert_skill(db_session, dict(row, raw_description="旧版技能"))


def test_full_nrc_catalog_requires_matching_skill_pools() -> None:
    catalog = [{"name": str(i)} for i in range(666)]
    service.validate_nrc_pools([{"skills": catalog}], catalog)
    with pytest.raises(ValueError, match="缺少目录"):
        service.validate_nrc_pools([{"skills": catalog[:-1] + [{"name": "错位"}]}], catalog)


def test_full_refresh_rejects_swapped_avatars_and_empty_skill_pool() -> None:
    """头像总数相同也可能错配，必须逐个来源身份检查。"""
    records = [
        {"identity_key": key, "avatar_path": f"{key}.png"} for key in ("a", "b")
    ]
    dataset = service.CleanedDataset(
        elves=[
            {
                "elf_id": key,
                "avatar": f"/api/v1/assets/rocom/raw/images/nrc_avatars/{key}.png",
                "forms_json": dumps_json({"avatar_source": {"identity_key": key}}),
            }
            for key in ("a", "b")
        ],
        elf_skills=[{"elf_id": "a"}],
        type_effectiveness_rules=[{"multiplier": 2.0}],
    )
    with pytest.raises(ValueError, match="空技能池"):
        service.validate_full_refresh(dataset, records)
    dataset.elf_skills.append({"elf_id": "b"})
    service.validate_full_refresh(dataset, records)
    a, b = dataset.elves
    a["avatar"], b["avatar"] = b["avatar"], a["avatar"]
    with pytest.raises(ValueError, match="一一对应"):
        service.validate_full_refresh(dataset, records)
