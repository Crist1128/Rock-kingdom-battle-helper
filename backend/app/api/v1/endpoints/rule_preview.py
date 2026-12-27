"""规则只读预演接口。"""

from fastapi import APIRouter

from app.battle_engine.choice_repeat import prepare_choice_repeats
from app.battle_engine.mechanisms import DEFAULT_REGISTRY
from app.battle_engine.schema import TransmissionSnapshot
from app.battle_engine.transmission import preview_transmission
from app.schemas.rule_preview import (
    CapabilityOut,
    ChoiceRepeatPreviewIn,
    ChoiceRepeatPreviewOut,
    ChoiceRepeatStepOut,
)
from app.schemas.transmission import TransmissionPreviewOut, TransmissionStepOut

router = APIRouter()


@router.get("/capabilities", response_model=tuple[CapabilityOut, ...])
def list_rule_capabilities() -> tuple[CapabilityOut, ...]:
    """返回当前程序可加载的规则能力，供导入器和维护页面做兼容性检查。"""

    return tuple(CapabilityOut.model_validate(item) for item in DEFAULT_REGISTRY.capabilities())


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
