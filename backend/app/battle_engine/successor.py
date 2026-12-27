"""离场收益的待接收凭据和下一只入场确认。调用方负责校验真实事件的相邻关系。"""

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.mechanisms import SuccessorBenefit
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Frozen, Identifier, Use
from app.core.enums import Side


class SuccessorTicket(Frozen):
    """一份来源独立的下一次换入收益，不提前绑定或自动选择替补。"""

    fingerprint: Identifier
    decision_key: Identifier
    battle_id: Identifier
    side: Side
    source_id: Identifier
    trait_id: Identifier
    exit_event_id: Identifier
    exit_turn: int = Field(strict=True, ge=1)
    benefit: SuccessorBenefit
    before: Use


class SuccessorReceipt(Frozen):
    """同次接收的属性为普通增益，特性免疫独立保留到本次入场结束。"""

    ticket: SuccessorTicket
    recipient_id: Identifier
    entry_event_id: Identifier
    heal_percent: int
    stat: Identifier | None
    stat_percent: int
    immunity: Identifier
    stat_removable: bool = True
    stat_stealable: bool = True
    stat_transferable: bool = True
    immunity_transferable: bool = False
    expires_on_exit: bool = True


def queue_successor_benefit(
    program: Program, use: Use, decision: Decision, *,
    applied: frozenset[str] = frozenset(),
) -> SuccessorTicket:
    """实际离场后生成凭据，不能从出招、热门预设或无效提案生成。"""
    if (use.trigger != "exit" or decision not in plan(program, use, applied).proposed
            or not decision.change or decision.change.unit != "queue_next_entry_benefit"):
        raise ValueError("需要当前离场尚未接受的下一只入场收益提案")
    compiled = next(b for b in program.branches
                    if b.definition.id == decision.definition_id
                    and b.branch.key == decision.branch)
    return SuccessorTicket(
        fingerprint=program.fingerprint, decision_key=decision.key, battle_id=use.battle_id,
        side=use.side, source_id=use.actor_id, trait_id=decision.definition_id,
        exit_event_id=use.action_id, exit_turn=use.history.turn, benefit=compiled.mechanism,
        before=use,
    )


def receive_successor_benefit(
    program: Program, ticket: SuccessorTicket, entry: Use, *, predecessor_exit_event_id: str,
    consumed: frozenset[str] = frozenset(),
) -> SuccessorReceipt:
    """仅接受已确认的同侧下一只换入。正式调用方须从事件流提供紧邻离场 ID。"""
    if ticket.fingerprint != program.fingerprint:
        raise ValueError("入场收益与当前规则版本不符")
    if ticket.decision_key in consumed:
        raise ValueError("该份下一只入场收益已经接收")
    original = next((d for d in plan(program, ticket.before).proposed
                     if d.key == ticket.decision_key), None)
    if original is None or queue_successor_benefit(program, ticket.before, original) != ticket:
        raise ValueError("入场收益凭据与原离场快照不一致")
    context = entry.conditions.entry if entry.conditions else None
    if (entry.trigger != "entry" or not entry.confirmed or not entry.history
            or not context or context.entry_reason != "switch" or not context.entry_event_id
            or context.elapsed_turns != 0 or context.entry_turn != entry.history.turn):
        raise ValueError("需要下一只精灵实际换入时的完整确认快照")
    if (entry.battle_id != ticket.battle_id or entry.side != ticket.side
            or entry.actor_id == ticket.source_id or entry.history.turn < ticket.exit_turn
            or predecessor_exit_event_id != ticket.exit_event_id):
        raise ValueError("接收者与离场来源、阵营或相邻事件不符")
    return SuccessorReceipt(
        ticket=ticket, recipient_id=entry.actor_id, entry_event_id=context.entry_event_id,
        heal_percent=ticket.benefit.heal_percent, stat=ticket.benefit.stat,
        stat_percent=ticket.benefit.stat_percent, immunity=ticket.benefit.immunity,
    )
