"""奉献局内确认和状态快照测试。"""

from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.battle_engine.dedication import snapshot_from_effects
from app.core.enums import BattlePhase
from app.data_pipeline.effects.importer import import_effect_definitions
from app.db.base import Base
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.battle import Battle
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent
from app.schemas.dedication import (
    DedicationAllocationInput,
    RandomDedicationSubmitInput,
)
from app.services.dedication_service import DedicationService


@pytest.fixture()
def db_session() -> Iterator[Session]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    session.add(Battle(battle_id="battle_1", phase=BattlePhase.BATTLE.value, turn_number=3))
    import_effect_definitions(session, [_effect_row(kind) for kind in _KINDS])
    session.commit()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


_KINDS = ("power", "hits", "poison", "energy", "lifesteal")


def test_random_dedication_requires_confirmed_distribution(db_session: Session) -> None:
    payload = RandomDedicationSubmitInput(
        side="self",
        expected_layers=2,
        allocations=[DedicationAllocationInput(kind="power", layers=2)],
    )

    with pytest.raises(ValueError, match="尚未确认"):
        DedicationService(db_session).submit_random("battle_1", payload)

    assert db_session.scalars(select(BattleEffectInstance)).all() == []


def test_random_dedication_writes_shared_layers_and_snapshot(db_session: Session) -> None:
    payload = RandomDedicationSubmitInput(
        side="self",
        expected_layers=2,
        allocations=[
            DedicationAllocationInput(kind="power", layers=1),
            DedicationAllocationInput(kind="lifesteal", layers=1),
        ],
        confirmed=True,
    )

    result = DedicationService(db_session).submit_random("battle_1", payload)

    assert {(item.kind, item.layers) for item in result.counts} == {
        ("power", 1),
        ("lifesteal", 1),
    }
    effects = db_session.scalars(select(BattleEffectInstance)).all()
    assert {
        (item.effect_id, item.layers, item.owner_scope, item.owner_side) for item in effects
    } == {
        ("effect_dedication_power", 1, "side", "self"),
        ("effect_dedication_lifesteal", 1, "side", "self"),
    }
    assert result.latest_snapshot_id
    snapshot = db_session.get(BattleEffectSnapshot, result.latest_snapshot_id)
    assert snapshot is not None
    assert "effect_dedication_power" in (snapshot.full_snapshot_json or "")
    assert "effect_dedication_lifesteal" in (snapshot.full_snapshot_json or "")
    assert len(db_session.scalars(select(EffectChangeEvent)).all()) == 2


def test_dedication_layers_are_capped_at_ninety_nine(db_session: Session) -> None:
    DedicationService(db_session).submit_random(
        "battle_1",
        RandomDedicationSubmitInput(
            side="self",
            expected_layers=98,
            allocations=[DedicationAllocationInput(kind="power", layers=98)],
            confirmed=True,
        ),
    )
    result = DedicationService(db_session).submit_random(
        "battle_1",
        RandomDedicationSubmitInput(
            side="self",
            expected_layers=5,
            allocations=[DedicationAllocationInput(kind="power", layers=5)],
            confirmed=True,
        ),
    )
    assert result.counts[0].layers == 99
    assert db_session.scalar(
        select(BattleEffectInstance).where(
            BattleEffectInstance.effect_id == "effect_dedication_power"
        )
    ).layers == 99


def test_failed_multi_kind_dedication_rolls_back_every_change(db_session: Session) -> None:
    from app.models.static import EffectDefinition

    db_session.delete(db_session.get(EffectDefinition, "effect_dedication_lifesteal"))
    db_session.commit()
    payload = RandomDedicationSubmitInput(
        side="self",
        expected_layers=2,
        allocations=[
            DedicationAllocationInput(kind="power", layers=1),
            DedicationAllocationInput(kind="lifesteal", layers=1),
        ],
        confirmed=True,
    )

    with pytest.raises(LookupError, match="状态定义不存在"):
        DedicationService(db_session).submit_random("battle_1", payload)

    assert db_session.scalars(select(BattleEffectInstance)).all() == []
    assert db_session.scalars(select(BattleEvent)).all() == []
    assert db_session.scalars(select(EffectChangeEvent)).all() == []
    assert db_session.scalars(select(BattleEffectSnapshot)).all() == []


def test_ocr_dedication_keeps_source_and_non_manual_flag(db_session: Session) -> None:
    payload = RandomDedicationSubmitInput(
        side="enemy",
        expected_layers=1,
        allocations=[DedicationAllocationInput(kind="hits", layers=1)],
        source="ocr",
        confirmed=True,
    )

    DedicationService(db_session).submit_random("battle_1", payload)

    event = db_session.scalar(select(BattleEvent).where(BattleEvent.event_type == "effect_apply"))
    effect = db_session.scalar(select(BattleEffectInstance))
    assert event is not None and event.source == "auto_recognition"
    assert not event.manual_override
    assert effect is not None and effect.recognition_source == "auto_recognition"


def test_snapshot_from_effects_preserves_unknown_when_no_dedication_exists() -> None:
    assert snapshot_from_effects([], owner_side="self") is None
    snapshot = snapshot_from_effects(
        [
            SimpleNamespace(
                effect_id="effect_dedication_power",
                owner_scope="side",
                owner_side="self",
                layers=2,
            ),
            SimpleNamespace(
                effect_id="effect_dedication_energy",
                owner_scope="side",
                owner_side="enemy",
                layers=9,
            ),
        ],
        owner_side="self",
    )
    assert snapshot is not None
    assert snapshot.layers("power") == 2
    assert snapshot.layers("energy") == 0


def _effect_row(kind: str) -> dict:
    return {
        "effect_id": f"effect_dedication_{kind}",
        "effect_name": f"奉献·{kind}",
        "icon": None,
        "category": "special_rule",
        "polarity": "positive",
        "display_group": "dedication",
        "display_priority": 300,
        "owner_scope": "side",
        "target_scope": "side",
        "attach_target_type": "side",
        "is_visible_icon": True,
        "is_recognizable_by_icon": False,
        "recognition_alias_json": [f"奉献{kind}"],
        "default_layers": 1,
        "max_layers": 99,
        "stack_rule": "add_layers",
        "refresh_rule": None,
        "duration_type": "until_removed",
        "default_duration_turns": None,
        "default_duration_uses": None,
        "clear_on_switch": False,
        "clear_by_abnormal_cleanse": False,
        "clear_by_stat_clear": False,
        "clear_by_mark_clear": False,
        "clear_by_weather_replace": False,
        "clear_by_skill_specific": False,
        "can_be_transferred": False,
        "can_be_converted": False,
        "can_be_inherited": False,
        "can_be_stolen": False,
        "can_be_doubled": False,
        "conflict_group": None,
        "conflict_policy": None,
        "formula_hooks_json": ["dedication"],
        "stat_modifier_json": None,
        "damage_modifier_json": None,
        "skill_modifier_json": None,
        "action_modifier_json": None,
        "resource_modifier_json": None,
        "special_rule_id": f"dedication_{kind}",
        "developer_notes": "测试奉献队伍共享状态",
        "data_version": "test",
    }
