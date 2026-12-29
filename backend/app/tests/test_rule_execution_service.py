"""第六阶段规则执行桥接测试。"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.router import api_router
from app.api.v1.endpoints import rule_preview as rule_preview_endpoint
from app.battle_engine.catalog import version_file
from app.battle_engine.compiler import compile_rules
from app.battle_engine.schema import DedicationSnapshot, Slot, Use
from app.core.enums import BattlePhase
from app.db.base import Base
from app.db.session import get_db
from app.models import battle as _battle_models  # noqa: F401
from app.models import effect as _effect_models  # noqa: F401
from app.models import event as _event_models  # noqa: F401
from app.models import static as _static_models  # noqa: F401
from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, EffectChangeEvent
from app.models.static import EffectDefinition
from app.schemas.event import SkillChoiceSelectionInput, SkillUseEventCreate
from app.services.data_packages.archive import encode
from app.services.rule_execution_service import RuleExecutionService
from app.services.rule_preview_service import capture_event_use
from app.utils.json import dumps_json


@pytest.fixture()
def session_factory() -> sessionmaker[Session]:
    """为执行桥接创建独立内存数据库。"""

    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    Base.metadata.create_all(engine)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def _seed_runtime_db(db: Session) -> BattleEvent:
    db.add(Battle(
        battle_id="battle_rules",
        phase=BattlePhase.BATTLE.value,
        turn_number=1,
        self_active_elf_id="elf_self",
        enemy_active_elf_id="elf_enemy",
    ))
    db.add_all([
        _elf("elf_self", "己方测试精灵"),
        _elf("elf_enemy", "敌方测试精灵"),
    ])
    db.flush()
    db.add_all([
        BattleElfState(
            state_id="state_self", battle_id="battle_rules", side="self", elf_id="elf_self",
            elf_name="己方测试精灵", avatar="", panel_stats_json=dumps_json({"hp": 500}),
            current_hp_value=500, current_hp_percent=100, energy=1, is_active_elf=True,
            is_defeated=False, manual_override=True,
        ),
        BattleElfState(
            state_id="state_enemy", battle_id="battle_rules", side="enemy", elf_id="elf_enemy",
            elf_name="敌方测试精灵", avatar="", panel_stats_json=dumps_json({"hp": 500}),
            current_hp_value=500, current_hp_percent=100, energy=0, is_active_elf=True,
            is_defeated=False, manual_override=True,
        ),
    ])
    db.add(EffectDefinition(
        effect_id="effect_burn", effect_name="灼烧", category="abnormal", polarity="negative",
        owner_scope="elf", target_scope="single_elf", attach_target_type="elf",
        display_group="abnormal", stack_rule="add_layers", duration_type="until_removed",
        clear_on_switch=True, is_visible_icon=True, is_recognizable_by_icon=True,
    ))
    db.add_all([
        EffectDefinition(
            effect_id=effect_id, effect_name=name, category="special_rule", polarity="positive",
            owner_scope="side", target_scope="side", attach_target_type="side",
            display_group="dedication", stack_rule="add_layers", duration_type="until_removed",
            max_layers=99, is_visible_icon=True, is_recognizable_by_icon=False,
        )
        for effect_id, name in (
            ("effect_dedication_power", "奉献·威力"),
            ("effect_dedication_hits", "奉献·连击"),
        )
    ])
    db.flush()
    use = _use()
    event = BattleEvent(
        event_id="event_rules", battle_id="battle_rules", turn_number=1,
        event_type="skill_use", actor_side="self", actor_elf_id="elf_self",
        target_side="enemy", target_elf_id="elf_enemy", skill_id="skill_rules",
        skill_confirmed=True,
        payload_json=dumps_json({
            "skill_completion": "completed",
            "skill_runtime": {"slot_id": "slot_attack", "rule_input": use.model_dump(mode="json")},
        }),
    )
    db.add(event)
    db.flush()
    return event


def _elf(elf_id: str, name: str):
    from app.models.static import ElfDefinition

    return ElfDefinition(
        elf_id=elf_id, elf_name=name, avatar="", element_types_json=dumps_json(["火"]),
        base_hp_talent=100, base_physical_attack_talent=100, base_physical_defense_talent=100,
        base_magic_attack_talent=100, base_magic_defense_talent=100, base_speed_talent=100,
    )


def _use() -> Use:
    return Use(
        battle_id="battle_rules",
        action_id="event_rules",
        side="self",
        actor_id="state_self",
        form_id="elf_self",
        opponent_id="state_enemy",
        slots=(
            Slot(
                slot_id="slot_attack",
                skill_id="skill_rules",
                power=50,
                energy=1,
                confirmed=True,
            ),
        ),
        used_slot="slot_attack",
        trigger="skill",
        skill_completion="completed",
        confirmed=True,
        element="fire",
    )


def _program(*, unsupported: bool = False):
    operation = "slot_power" if unsupported else "add_layers"
    params = (
        {"mode": "multiply", "value": 2}
        if unsupported
        else {"effect_id": "effect_burn", "layers": 2}
    )
    return compile_rules(
        json.dumps(
            {
                "format_version": "battle-rules/1",
                "season": "S5",
                "version": "execution-test.1",
                "definitions": [
                    {
                        "kind": "skill",
                        "id": "skill_rules",
                        "name": "规则测试技能",
                        "source": "test",
                        "branches": [
                            {
                                "key": "burn",
                                "phase": "after_use",
                                "target": "source_slot" if unsupported else "opponent",
                                "listen": "used_slot",
                                "operation": operation,
                                "revision": 1,
                                "params": params,
                            }
                        ],
                        "provenance": {
                            "source_key": "skill_rules",
                            "description": "规则测试技能",
                            "basis": {
                                "category": "physical",
                                "element": "fire",
                                "energy": 1,
                                "power": 50,
                                "hits": 1,
                                "reduction": None,
                            },
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ).encode()
    )


def _choice_program():
    program = _program()
    payload = program.rules.payload()
    payload["definitions"][0]["pending"] = ["待确认效果"]
    payload["definitions"][0]["choices"] = [{
        "id": "choice_1",
        "options": [
            {"id": "option_1", "label": "选项一", "pending": []},
            {"id": "option_2", "label": "选项二", "pending": ["待确认效果"]},
        ],
    }]
    return compile_rules(json.dumps(payload, ensure_ascii=False).encode())


def _multi_dedication_program():
    return compile_rules(json.dumps({
        "format_version": "battle-rules/1",
        "season": "S5",
        "version": "execution-test.dedication-multi",
        "definitions": [{
            "kind": "skill", "id": "skill_rules", "name": "多类奉献测试技能", "source": "test",
            "branches": [{
                "key": "gain", "phase": "after_use", "target": "actor_side",
                "operation": "dedication_gain", "revision": 1,
                "params": {"kinds": ["power", "hits"], "layers": 2},
            }],
        }],
    }, ensure_ascii=False).encode())


def _event() -> BattleEvent:
    return BattleEvent(
        event_id="event_rules",
        battle_id="battle_rules",
        turn_number=1,
        event_type="skill_use",
        actor_side="self",
        actor_elf_id="elf_self",
        target_side="enemy",
        target_elf_id="elf_enemy",
        skill_id="skill_rules",
        skill_confirmed=True,
    )


def test_supported_status_change_is_translated_to_unified_operation():
    service = RuleExecutionService(None)  # _prepare 本身不访问数据库
    report = service._prepare(_event(), _program(), _use(), applied=frozenset(), dry_run=True)

    assert report.status == "planned"
    assert report.operations == (
        {
            "op_type": "apply_effect",
            "effect_id": "effect_burn",
            "target": "opponent",
            "layers": 2,
            "condition": "always",
        },
    )


def test_dedication_gain_is_translated_to_side_effect_operation():
    service = RuleExecutionService(None)
    program = compile_rules(json.dumps({
        "format_version": "battle-rules/1",
        "season": "S5",
        "version": "execution-test.dedication",
        "definitions": [{
            "kind": "skill", "id": "skill_rules", "name": "奉献测试技能", "source": "test",
            "branches": [{
                "key": "gain", "phase": "after_use", "target": "actor_side",
                "operation": "dedication_gain", "revision": 1,
                "params": {"kinds": ["power"], "layers": 2},
            }],
        }],
    }, ensure_ascii=False).encode())
    report = service._prepare(_event(), program, _use(), applied=frozenset(), dry_run=True)
    assert report.status == "planned"
    assert report.operations == ({
        "op_type": "apply_effect",
        "effect_id": "effect_dedication_power",
        "target": "actor_side",
        "layers": 2,
        "condition": "always",
    },)


def test_multi_kind_dedication_gain_is_split_into_auditable_operations():
    service = RuleExecutionService(None)
    program = _multi_dedication_program()
    report = service._prepare(_event(), program, _use(), applied=frozenset(), dry_run=True)
    assert report.status == "planned"
    assert report.operations == (
        {"op_type": "apply_effect", "effect_id": "effect_dedication_power",
         "target": "actor_side", "layers": 2, "condition": "always"},
        {"op_type": "apply_effect", "effect_id": "effect_dedication_hits",
         "target": "actor_side", "layers": 2, "condition": "always"},
    )


def test_multi_kind_dedication_execution_is_idempotent(session_factory):
    with session_factory() as db:
        event = _seed_runtime_db(db)
        db.commit()
        service = RuleExecutionService(db)
        program = _multi_dedication_program()

        report = service.execute_saved_skill_event(event, program)
        assert report.status == "executed"
        db.commit()

        instances = db.scalars(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == "battle_rules",
            BattleEffectInstance.effect_id.in_(
                ("effect_dedication_power", "effect_dedication_hits")
            ),
        )).all()
        assert {item.effect_id: item.layers for item in instances} == {
            "effect_dedication_power": 2,
            "effect_dedication_hits": 2,
        }
        changes = db.scalars(select(EffectChangeEvent).where(
            EffectChangeEvent.battle_event_id == event.event_id,
            EffectChangeEvent.effect_id.in_(
                ("effect_dedication_power", "effect_dedication_hits")
            ),
        )).all()
        assert len(changes) == 2

        repeated = service.execute_saved_skill_event(event, program)
        assert repeated.status == "executed"
        db.commit()
        db.refresh(instances[0])
        assert len(db.scalars(select(EffectChangeEvent).where(
            EffectChangeEvent.battle_event_id == event.event_id,
            EffectChangeEvent.effect_id.in_(
                ("effect_dedication_power", "effect_dedication_hits")
            ),
        )).all()) == 2
        assert {item.effect_id: item.layers for item in instances} == {
            "effect_dedication_power": 2,
            "effect_dedication_hits": 2,
        }


def test_dedication_skill_growth_is_translated_to_slot_energy_operation():
    service = RuleExecutionService(None)
    program = compile_rules(json.dumps({
        "format_version": "battle-rules/1",
        "season": "S5",
        "version": "execution-test.dedication-growth",
        "definitions": [{
            "kind": "skill", "id": "skill_rules", "name": "奉献成长测试技能", "source": "test",
            "branches": [{
                "key": "growth", "phase": "after_use", "target": "source_slot",
                "operation": "dedication_skill_growth", "revision": 1,
                "params": {"field": "energy", "delta": 1},
            }],
            "provenance": {"source_key": "skill_rules", "description": "奉献成长测试", "basis": {
                "category": "physical", "element": "fire", "energy": 1, "power": 50,
                "hits": 1, "reduction": None,
            }},
        }],
    }, ensure_ascii=False).encode())
    use = _use().model_copy(update={"dedications": DedicationSnapshot(
        counts=[{"kind": "power", "layers": 1}],
    )})
    report = service._prepare(_event(), program, use, applied=frozenset(), dry_run=True)
    assert report.status == "planned"
    assert report.operations == ({
        "op_type": "modify_skill_slots",
        "target": "source_skill",
        "slot_id": "slot_attack",
        "energy_delta": 1,
        "condition": "always",
    },)


def test_skill_choice_metadata_is_version_bound(tmp_path, monkeypatch):
    program = _choice_program()
    rule_directory = tmp_path / "rule-candidates"
    rule_directory.mkdir()
    version_file(rule_directory, program.rules.season, program.rules.version).write_bytes(
        encode(program.rules.payload())
    )
    monkeypatch.setattr(rule_preview_endpoint, "_RULE_DIRECTORY", rule_directory)
    result = rule_preview_endpoint.skill_choices(
        "skill_rules", program.rules.season, program.rules.version, program.fingerprint
    )
    assert result.status == "available"
    assert result.choices[0].options[1].pending == ("待确认效果",)


def test_unsupported_proposed_branch_fails_closed():
    service = RuleExecutionService(None)
    report = service._prepare(
        _event(), _program(unsupported=True), _use(), applied=frozenset(), dry_run=True
    )

    assert report.status == "blocked"
    assert any("未接入执行映射" in item for item in report.blockers)
    assert report.operations == ()


def test_execute_saved_event_persists_effect_change_and_is_idempotent(session_factory):
    """桥接执行应写入状态、变化事件和快照，重复调用不得重复叠层。"""

    with session_factory() as db:
        event = _seed_runtime_db(db)
        db.commit()
        service = RuleExecutionService(db)
        report = service.execute_saved_skill_event(event, _program())
        assert report.status == "executed"
        db.commit()

        instance = db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == "battle_rules",
            BattleEffectInstance.effect_id == "effect_burn",
        ))
        assert instance is not None
        assert instance.layers == 2
        assert db.scalar(select(EffectChangeEvent).where(
            EffectChangeEvent.battle_event_id == "event_rules",
        )) is not None
        assert event.snapshot_id

        second = service.execute_saved_skill_event(event, _program())
        assert second.status == "executed"
        db.commit()
        db.refresh(instance)
        assert instance.layers == 2


def test_execute_saved_event_rolls_back_when_operation_is_blocked(session_factory):
    """未接入分支只能返回阻断报告，不应产生状态副作用。"""

    with session_factory() as db:
        event = _seed_runtime_db(db)
        db.commit()
        report = RuleExecutionService(db).execute_saved_skill_event(
            event, _program(unsupported=True)
        )
        assert report.status == "blocked"
        assert db.scalar(select(BattleEffectInstance)) is None


def test_execute_saved_event_rejects_executor_skip(session_factory):
    """静态状态缺失时不能把执行器的 skipped 伪装成成功。"""

    with session_factory() as db:
        event = _seed_runtime_db(db)
        db.commit()
        program = compile_rules(
            json.dumps({
                "format_version": "battle-rules/1",
                "season": "S5",
                "version": "execution-test.missing-effect",
                "definitions": [{
                    "kind": "skill", "id": "skill_rules", "name": "规则测试技能",
                    "source": "test",
                    "branches": [{
                        "key": "missing", "phase": "after_use", "target": "opponent",
                        "operation": "add_layers", "revision": 1,
                        "params": {"effect_id": "effect_missing", "layers": 1},
                    }],
                }],
            }, ensure_ascii=False).encode()
        )
        with pytest.raises(ValueError, match="规则操作未执行"):
            RuleExecutionService(db).execute_saved_skill_event(event, program)
        db.rollback()
        assert db.scalar(select(BattleEffectInstance)) is None


def test_execute_saved_event_api_defaults_to_dry_run(session_factory, tmp_path, monkeypatch):
    """维护路由默认只预演，显式提交才允许产生副作用。"""

    program = _program()
    rule_directory = tmp_path / "rule-candidates"
    rule_directory.mkdir()
    version_file(rule_directory, program.rules.season, program.rules.version).write_bytes(
        encode(program.rules.payload())
    )
    monkeypatch.setattr(rule_preview_endpoint, "_RULE_DIRECTORY", rule_directory)

    with session_factory() as seed_db:
        event = _seed_runtime_db(seed_db)
        seed_db.commit()
        event_id = event.event_id

    app = FastAPI()
    app.include_router(api_router, prefix="/api")

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/rule-preview/execute-saved-event",
            json={
                "event_id": event_id,
                "season": program.rules.season,
                "version": program.rules.version,
                "fingerprint": program.fingerprint,
            },
        )
    assert response.status_code == 200
    assert response.json()["status"] == "planned"
    with session_factory() as db:
        assert db.scalar(select(BattleEffectInstance)) is None


def test_saved_choice_selection_is_frozen_and_replayed_from_event_payload(session_factory):
    """选择结果必须从历史载荷恢复，不能从当前技能定义猜测。"""

    with session_factory() as db:
        event = _seed_runtime_db(db)
        payload = {
            "choices": [{"choice_id": "choice_1", "option_id": "option_2"}],
            "skill_completion": "completed",
            "skill_runtime": {
                "slot_id": "slot_attack",
                "rule_input": _use().model_dump(mode="json"),
            },
        }
        event.payload_json = dumps_json(payload)
        db.flush()
        captured = capture_event_use(db, event)
        assert captured.choices is not None
        assert captured.choices[0].choice_id == "choice_1"
        assert captured.choices[0].option_id == "option_2"


def test_skill_choice_input_rejects_duplicate_choice_ids():
    with pytest.raises(ValueError, match="不能重复"):
        SkillUseEventCreate(
            skill_id="skill_rules",
            choices=[
                SkillChoiceSelectionInput(choice_id="choice_1", option_id="option_1"),
                SkillChoiceSelectionInput(choice_id="choice_1", option_id="option_2"),
            ],
        )
