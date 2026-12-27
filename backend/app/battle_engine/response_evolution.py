"""棋子应对进度与变身的原子确认记录。变身不合成离场或入场事件。"""

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Frozen, Identifier, ResponseProgress, Use


class EvolutionRecord(Frozen):
    """同次应对只接受一次，资源恢复与目标形态属于同一变身请求。"""

    fingerprint: Identifier
    decision_key: Identifier
    action_id: Identifier
    use_index: int = Field(strict=True, ge=1)
    turn: int = Field(strict=True, ge=1)
    before: ResponseProgress
    after: ResponseProgress
    target_form: Identifier | None
    restore_hp: bool
    restore_energy: bool
    reenter: bool = False


def accept_response_evolution(
    program: Program, use: Use, decision: Decision, *,
    applied: frozenset[str] = frozenset(),
) -> EvolutionRecord:
    """记录整局累计与非入场变身意图。正式事务须同时消费资源恢复和形态切换。"""
    if (decision not in plan(program, use, applied).proposed or not decision.change
            or decision.change.unit not in (
                "persistent_response_progress", "request_response_evolution",
            ) or not use.response_progress
            or decision.definition_id != use.response_progress.trait_id):
        raise ValueError("需要当前原特性的有效应对变身或计数提案")
    transform = decision.change.unit == "request_response_evolution"
    after = use.response_progress.model_copy(update={
        "count": decision.change.value, "transformed": transform,
    })
    return EvolutionRecord(
        fingerprint=program.fingerprint, decision_key=decision.key, action_id=use.action_id,
        use_index=use.use_index, turn=use.history.turn, before=use.response_progress, after=after,
        target_form=decision.change.field.removeprefix("form:") if transform else None,
        restore_hp=transform, restore_energy=transform,
    )
