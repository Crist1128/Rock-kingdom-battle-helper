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
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, EffectChangeEvent
from app.models.static import ElfDefinition, SkillDefinition
from app.schemas.battle import SkillPreviewInput
from app.schemas.dedication import (
    DedicationAllocationInput,
    RandomDedicationSubmitInput,
)
from app.schemas.event import BattleEventVoidInput, DamageEventCreate
from app.services.damage_event_service import DamageEventService
from app.services.dedication_service import DedicationService
from app.services.event_replay_service import EventReplayService
from app.tests.test_core_default_skill import _review_battle, _review_status
from app.utils.json import loads_json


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


def _dedicated_action(db, ability=""):
    _, service, cast, _ = _review_battle(db, ability)
    _review_status(db, "effect_poison")
    skill = db.get(SkillDefinition, "skill_attack")
    skill.raw_description = "造成物伤，1连击，本技能会受奉献影响，每被影响1次，能耗永久+1。"
    skill.base_energy_cost = 2
    actor = db.get(BattleElfState, "state_review_self_elf_self")
    actor.current_hp_value, actor.current_hp_percent = 300, 60
    db.commit()
    DedicationService(db).submit_random("review", RandomDedicationSubmitInput(
        side="self", confirmed=True, expected_layers=2,
        allocations=[DedicationAllocationInput(kind=k, layers=1) for k in ("poison", "lifesteal")],
    ))

    def damage(**fields):
        return DamageEventService(db).create_damage_event("review", DamageEventCreate(
            attacker_side="self", attacker_elf_id="elf_self", defender_side="enemy",
            defender_elf_id="elf_enemy", skill_id=skill.skill_id, skill_confirmed=True,
            sync_observation=False, **fields,
        )).battle_event

    def poison():
        return db.scalar(select(BattleEffectInstance.layers).where(
            BattleEffectInstance.effect_id == "effect_poison", BattleEffectInstance.is_active,
        )) or 0

    return actor, service, cast, damage, poison


def test_dedication_hit_confirmation_then_damage_and_void(db_session):
    db = db_session
    actor, service, cast, damage, poison = _dedicated_action(db, "入场时获得50%吸血。")
    first = cast(hit_count=2, hit_index=1, hit_result="connected", hit_damage=19)
    assert actor.current_hp_value == 311 and poison() == 0
    final = cast(hit_count=2, hit_index=2, hit_result="blocked", skill_completion="completed",
                 target_poison_immunity=False)
    assert poison() == 2 and final["dedication_results"][0]["status"] == "executed"
    slot = db.get(BattleSkillSlot, first["skill_runtime"]["slot_id"])
    assert slot.current_energy_cost == 3
    root = first["action_event_id"]
    row = damage(damage_display_type="single_damage", damage_value=19, action_event_id=root,
                 hit_index=1, hit_count=2, hit_result="connected")
    assert actor.current_hp_value == 311 and poison() == 2
    replay = EventReplayService(db)
    replay.replay_from_event("review", root)
    assert poison() == 2 and slot.current_energy_cost == 3
    service.void_event("review", root, BattleEventVoidInput())
    replay.replay_from_event("review", root)
    assert db.get(BattleEvent, row.event_id).is_voided
    assert not poison() and slot.current_energy_cost is None


def test_dedication_repeated_damage_floors_each_hit_and_freezes_rate(db_session):
    actor, _, cast, damage, poison = _dedicated_action(db_session, "入场时获得50%吸血。")
    cast(skill_completion="completed", target_poison_immunity=False)
    DedicationService(db_session).submit_random("review", RandomDedicationSubmitInput(
        side="self", confirmed=True, expected_layers=1,
        allocations=[DedicationAllocationInput(kind="lifesteal", layers=1)],
    ))
    damage(damage_display_type="combo_repeated_damage", per_hit_damage_value=19, hit_count=3)
    assert actor.current_hp_value == 333 and poison() == 2


@pytest.mark.parametrize("outcome,immune,expected", [
    ("completed", False, 2), ("interrupted", False, 0),
    ("completed", True, 0), ("unknown", False, 0),
])
def test_dedication_missed_still_poisons_only_on_completion(db_session, outcome, immune, expected):
    actor, _, cast, _, poison = _dedicated_action(db_session)
    cast(hit_count=1, hit_index=1, hit_result="missed", skill_completion=outcome,
         target_poison_immunity=immune)
    assert poison() == expected and actor.current_hp_value == 300


def test_dedication_independent_segments_and_total(db_session):
    actor, _, _, damage, poison = _dedicated_action(db_session)
    damage(damage_display_type="single_damage", hit_count=2, hit_index=1, damage_value=19)
    assert actor.current_hp_value == 301 and not poison()
    damage(damage_display_type="single_damage", hit_count=2, hit_index=2, damage_value=21,
           target_poison_immunity=False)
    assert actor.current_hp_value == 303 and poison() == 2
    damage(damage_display_type="visual_total_damage", final_total_damage_value=80,
           hit_count=2, new_action=True, target_poison_immunity=False)
    assert actor.current_hp_value == 303 and poison() == 4


def test_dedication_preview_runtime_and_snapshot(db_session: Session) -> None:
    """先试算临时虫群，再使用，已记录的伤害不能追用之后的奉献。"""
    db = db_session
    battle, service, cast, _ = _review_battle(db, "")
    skill = db.get(SkillDefinition, "skill_attack")
    skill.raw_description = "造成物伤，1连击，本技能会受奉献影响。"
    skill.element_type = "虫"
    skill.base_power, skill.base_energy_cost = 20, 7
    db.commit()
    trial = SkillPreviewInput(side="self", elf_id="elf_self", skill_id=skill.skill_id)
    assert service.preview_skill("review", trial)["dedication_bonus"] is None

    def add(**counts: int) -> None:
        DedicationService(db).submit_random("review", RandomDedicationSubmitInput(
            side="self", confirmed=True, expected_layers=sum(counts.values()),
            allocations=[DedicationAllocationInput(kind=k, layers=v) for k, v in counts.items()],
        ))

    add(power=7, hits=7, energy=2, poison=3, lifesteal=2)
    boosted = service.preview_skill("review", trial)
    assert boosted["dedication_bonus"] == dict(
        power_add=140, hit_count_delta=7, energy_cost_delta=-4,
        poison_layers=6, lifesteal_percent=20,
    )
    assert boosted["effective_energy_cost"] == 3
    assert boosted["power_preview"]["effective_display_power"] == 160
    target = boosted["damage_preview"]["current_target"]
    assert target["hit_count"] == 8
    assert float(target["damage_layers"]["power"]["flat"]) == 140
    assert float(target["damage_layers"]["power"]["sources"][0]["flat"]) == 140
    assert float(target["damage_layers"]["power"]["effective"]) == 160
    assert target["effective_total_damage"] == target["single_damage"] * 8
    opposite = service.preview_skill("review", trial.model_copy(
        update={"side": "enemy", "elf_id": "elf_enemy"},
    ))
    assert opposite["effective_energy_cost"] == 7
    assert opposite["damage_preview"]["current_target"]["hit_count"] == 1
    assert not db.scalar(select(BattleSkillSlot).where(BattleSkillSlot.skill_id == skill.skill_id))

    runtime = cast()["skill_runtime"]
    assert runtime["unit_energy_cost"] == 3
    assert runtime["effective_hit_count"] == 8
    add(power=2, hits=2, energy=4)
    carried = next(s for s in service.get_state(battle).skill_slots if s["side"] == "self")
    assert carried["effective_energy_cost"] == 0
    assert carried["power_preview"]["effective_display_power"] == 200
    assert carried["damage_preview"]["current_target"]["hit_count"] == 10
    result = DamageEventService(db).create_damage_event("review", DamageEventCreate(
        turn_number=battle.turn_number, attacker_side="self", attacker_elf_id="elf_self",
        defender_side="enemy", defender_elf_id="elf_enemy", skill_id=skill.skill_id,
        skill_confirmed=True, damage_display_type="combo_repeated_damage",
        per_hit_damage_value=10, hit_count=8, combo_count_source="auto_effect_prefill",
        sync_observation=False,
    ))
    old = loads_json(result.damage_event.formula_context_json, {})
    assert int(old["flat_power_bonus"]) == 140
    assert old["hit_count"] == 8
    db.get(ElfDefinition, "elf_enemy").forms_json = (
        '{"ability":{"name":"强制过滤","description":"在场时，所有精灵连击数固定为1。"}}'
    )
    db.commit()
    filtered = service.preview_skill("review", trial)
    assert filtered["damage_preview"]["current_target"]["hit_count"] == 1
    skill.raw_description = "造成物伤，己方队伍获得1次奉献。"
    db.commit()
    neutral = service.preview_skill("review", trial)
    assert "dedication_bonus" not in neutral
    assert neutral["effective_energy_cost"] == 7
    assert neutral["power_preview"]["effective_display_power"] == 20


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
