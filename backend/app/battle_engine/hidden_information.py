"""局内隐藏信息状态的确认与解除规则。"""

from dataclasses import dataclass

from app.battle_engine.rule_facts import ReactionFact


@dataclass(frozen=True)
class HiddenInformationState:
    """月陨星与木桶戏法共用的短期信息遮蔽状态。"""

    effect_id: str
    owner_id: str
    source_event_id: str
    active: bool = True


@dataclass(frozen=True)
class HiddenInformationResolution:
    """只记录是否解除以及证据，不负责持久化状态事件。"""

    state: HiddenInformationState
    removed_by_event_id: str | None
    reason: str


def resolve_hidden_information(
    state: HiddenInformationState,
    event: ReactionFact,
) -> HiddenInformationResolution:
    """自身完成行动或被敌方技能攻击时解除信息遮蔽。"""
    if not state.active:
        return HiddenInformationResolution(state, None, "状态已解除")
    if event.owner_id != state.owner_id:
        return HiddenInformationResolution(state, None, "结果来源不属于状态持有者")
    if event.subject_id != state.owner_id:
        return HiddenInformationResolution(state, None, "结果事件未指向状态持有者")
    if event.kind == "own_action_finished" and event.subject == "actor":
        reason = "持有者完成行动，隐藏信息解除"
    elif event.kind == "attack_received":
        reason = "持有者受到敌方技能攻击，隐藏信息解除"
    else:
        return HiddenInformationResolution(state, None, "该结果不触发隐藏信息解除")
    return HiddenInformationResolution(
        HiddenInformationState(
            effect_id=state.effect_id,
            owner_id=state.owner_id,
            source_event_id=state.source_event_id,
            active=False,
        ),
        event.event_id,
        reason,
    )
