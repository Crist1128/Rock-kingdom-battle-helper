"""规则只读预演接口。"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.catalog import load_version, stored_version_file
from app.battle_engine.choice_repeat import prepare_choice_repeats
from app.battle_engine.compiler import compile_rules
from app.battle_engine.mechanisms import DEFAULT_REGISTRY
from app.battle_engine.schema import TransmissionSnapshot
from app.battle_engine.transmission import preview_transmission
from app.db.session import get_db
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.schemas.rule_preview import (
    CapabilityOut,
    ChoiceRepeatPreviewIn,
    ChoiceRepeatPreviewOut,
    ChoiceRepeatStepOut,
    RuleExecutionIn,
    RuleExecutionOut,
    SkillChoicesOut,
)
from app.schemas.transmission import TransmissionPreviewOut, TransmissionStepOut
from app.services.live_rule_service import groups, match
from app.services.rule_execution_service import RuleExecutionService

router = APIRouter()

_RULE_DIRECTORY = Path(__file__).resolve().parents[5] / "data" / "rule-candidates"


@router.get("/live-choices", response_model=list[SkillChoicesOut])
def live_choices(db: Session = Depends(get_db)) -> list[SkillChoicesOut]:
    """仅返回已启用且与当前图鉴一致的正式选择，不依赖维护用候选目录。"""
    from app.core.config import settings
    from app.services.live_rule_service import season_six
    from app.services.s6_choices import NAMES, options

    enabled = {**groups(settings.battle_rule_groups), **season_six(settings.battle_rule_groups)}
    ids = [key for key, (_, _, definition) in enabled.items() if definition.choices]
    result = []
    for skill in db.scalars(select(SkillDefinition).where(
        SkillDefinition.skill_id.in_(ids) | SkillDefinition.skill_name.in_(NAMES),
        SkillDefinition.deleted_at.is_(None),
    ).order_by(SkillDefinition.skill_id)):
        if custom := options(db, skill):
            result.append(custom)
        elif matched := match(skill):
            _, program, definition = matched
            result.append(SkillChoicesOut(
                status="available", skill_id=skill.skill_id, season=program.rules.season,
                version=program.rules.version, fingerprint=program.fingerprint,
                choices=tuple(c.model_dump() for c in definition.choices),
            ))
    return result


@router.get("/versions")
def rule_preview_versions() -> list[dict[str, str]]:
    """列出本机已封存的只读候选版本，供选择窗口读取元数据。

    这里只返回版本和指纹，不启用候选规则，也不改变战斗消费者。损坏文件会跳过，
    以免单个本地维护文件阻断正常工作台。
    """

    result: list[dict[str, str]] = []
    if not _RULE_DIRECTORY.is_dir():
        return result
    for path in _RULE_DIRECTORY.glob("*.json"):
        try:
            program = compile_rules(path.read_bytes())
        except (OSError, ValueError):
            continue
        if path != stored_version_file(
            _RULE_DIRECTORY, program.rules.season, program.rules.version, program.fingerprint,
        ):
            continue
        result.append({
            "season": program.rules.season,
            "version": program.rules.version,
            "fingerprint": program.fingerprint,
        })
    result.sort(key=lambda item: (item["season"], item["version"]), reverse=True)
    return result


@router.get("/capabilities", response_model=tuple[CapabilityOut, ...])
def list_rule_capabilities() -> tuple[CapabilityOut, ...]:
    """返回当前程序可加载的规则能力，供导入器和维护页面做兼容性检查。"""

    return tuple(CapabilityOut.model_validate(item) for item in DEFAULT_REGISTRY.capabilities())


@router.post("/execute-saved-event", response_model=RuleExecutionOut)
def execute_saved_event(
    payload: RuleExecutionIn,
    db: Session = Depends(get_db),
) -> RuleExecutionOut:
    """按指定赛季版本预演或执行已保存技能事件。

    这是第六阶段的显式维护入口。默认只读，提交模式仍要求调用方明确传入
    ``commit=true``，且规则版本必须用精确指纹加载。
    """

    event = db.get(BattleEvent, payload.event_id)
    if event is None or event.deleted_at is not None:
        raise HTTPException(status_code=404, detail="技能事件不存在")
    try:
        program = load_version(
            _RULE_DIRECTORY, payload.season, payload.version, payload.fingerprint
        )
        service = RuleExecutionService(db)
        if payload.commit:
            report = service.execute_saved_skill_event(
                event, program, frozenset(payload.applied_keys)
            )
            if report.status == "executed":
                db.commit()
            else:
                db.rollback()
        else:
            report = service.preview_saved_skill_event(
                event, program, frozenset(payload.applied_keys)
            )
            db.rollback()
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RuleExecutionOut.model_validate(report.as_dict())


@router.get("/skill-choices/{skill_id}", response_model=SkillChoicesOut)
def skill_choices(
    skill_id: str,
    season: str = Query(..., min_length=1, max_length=64),
    version: str = Query(..., min_length=1, max_length=64),
    fingerprint: str = Query(..., pattern=r"^[0-9a-f]{64}$"),
) -> SkillChoicesOut:
    """返回指定赛季规则包的技能选择元数据。

    版本和指纹必须显式提供，避免工作台误用当前候选或把历史事件绑定到错误规则。
    该接口只读，不会启用规则包，也不会执行选择效果。
    """

    try:
        program = load_version(_RULE_DIRECTORY, season, version, fingerprint)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    definition = next(
        (
            item
            for item in program.rules.definitions
            if item.kind == "skill" and item.id == skill_id
        ),
        None,
    )
    if definition is None:
        raise HTTPException(status_code=404, detail="规则包中没有该技能")
    choices = tuple(
        {
            "id": choice.id,
            "options": tuple(
                {"id": option.id, "label": option.label, "pending": option.pending}
                for option in choice.options
            ),
        }
        for choice in definition.choices
    )
    return SkillChoicesOut(
        status="available" if choices else "none",
        skill_id=skill_id,
        season=season,
        version=version,
        fingerprint=fingerprint,
        choices=choices,
    )


@router.post("/transmission", response_model=TransmissionPreviewOut)
def preview_transmission_rule(payload: TransmissionSnapshot) -> TransmissionPreviewOut:
    """按四槽位快照逐层预演传动，不写入数据库或战斗事件。"""

    result = preview_transmission(payload)
    return TransmissionPreviewOut(
        initial=result.initial,
        final_slots=result.final_slots,
        steps=tuple(
            TransmissionStepOut(
                layer=step.layer,
                mask=step.mask,
                before_slot_ids=step.before_slot_ids,
                after_slot_ids=step.after_slot_ids,
                remaining_layers=step.remaining_layers,
            )
            for step in result.steps
        ),
        exhausted=result.exhausted,
    )


@router.post("/choice-repeat", response_model=ChoiceRepeatPreviewOut)
def preview_choice_repeat(payload: ChoiceRepeatPreviewIn) -> ChoiceRepeatPreviewOut:
    """预演选择技能的追加使用次序，不写事件、资源或技能效果。"""

    steps = prepare_choice_repeats(
        payload.use,
        choice_id=payload.choice_id,
        option_ids=payload.option_ids,
        mode=payload.mode,
        extra_uses=payload.extra_uses,
    )
    return ChoiceRepeatPreviewOut(
        steps=tuple(ChoiceRepeatStepOut(**step.__dict__) for step in steps)
    )
