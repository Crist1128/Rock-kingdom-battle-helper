"""回合随机技能由玩家确认，保留原来源以便下回合重新请求。"""

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Frozen, Identifier, Slot, Use
from app.core.enums import Side


class RandomSkillRecord(Frozen):
    """一份确认仅在指定回合和技能槽生效，原槽事实不随随机结果丢失。"""

    battle_id: Identifier
    actor_id: Identifier
    turn: int = Field(strict=True, ge=1)
    source_key: Identifier
    original: Slot
    replacement: Slot
    discount: int = Field(strict=True, ge=0)


class SkillPoolMember(Frozen):
    """携带技能的局内证据，缺失敌方技能不能当作已知全集。"""

    actor_id: Identifier
    skill_id: Identifier
    side: Side


def confirm_random_skill(
    program: Program, use: Use, decision: Decision, skill_id: str, *,
    pool_members: tuple[SkillPoolMember, ...] | None = None,
) -> tuple[Use, RandomSkillRecord]:
    """校验观察到的技能身份，未观察到池或面板时保持未知。"""
    if (use.trigger != "turn_start" or decision not in plan(program, use).proposed
            or not decision.change or decision.change.unit != "request_random_skill_this_turn"
            or not use.history):
        raise ValueError("需要本回合有效的随机技能请求")
    basis = next((d.provenance.basis for d in program.rules.definitions
                  if d.kind == "skill" and d.id == skill_id and d.provenance), None)
    if basis is None:
        raise MissingFact("随机结果没有已确认的版本面板")
    pool = decision.change.field
    if pool == "not_carried":
        if len(use.slots) != 4 or any(not s.confirmed for s in use.slots):
            raise MissingFact("复写需要完整的四槽原始携带技能")
        if skill_id in {s.skill_id for s in use.slots}:
            raise ValueError("复写结果不能是自己已经携带的技能")
    else:
        if pool_members is None:
            raise MissingFact("缺少局内确认的队伍技能池")
        if any((m.side == use.side) != (pool == "other_allies") for m in pool_members):
            raise ValueError("随机池混入了其他阵营的技能")
        allowed = {m.skill_id for m in pool_members
                   if pool == "opponents" or m.actor_id != use.actor_id}
        if pool == "opponents" and any(m.actor_id == use.actor_id for m in pool_members):
            raise ValueError("敌方技能池混入了当前精灵")
        if skill_id not in allowed:
            raise ValueError("随机结果不属于已确认的对应队伍技能池")
    original = next(s for s in use.slots if s.slot_id == decision.source_slot)
    replacement = Slot(slot_id=original.slot_id, skill_id=skill_id, confirmed=True,
                       power=basis.power, energy=basis.energy)
    record = RandomSkillRecord(
        battle_id=use.battle_id, actor_id=use.actor_id, turn=use.history.turn,
        source_key=decision.key, original=original, replacement=replacement,
        discount=decision.change.value,
    )
    return use.model_copy(update={"slots": tuple(
        replacement if s.slot_id == original.slot_id else s for s in use.slots
    )}), record


def prepare_random_turn(use: Use, records: tuple[RandomSkillRecord, ...]) -> Use:
    """下回合先恢复来源再重新请求，旧回合结果不会被自动沿用。"""
    if use.trigger != "turn_start" or not use.history:
        raise ValueError("需要明确的回合开始事件")
    slots = {s.slot_id: s for s in use.slots}
    seen = set()
    for row in records:
        if (row.battle_id, row.actor_id) != (use.battle_id, use.actor_id):
            raise ValueError("随机技能记录与当前对局或精灵不符")
        if row.original.slot_id in seen:
            raise ValueError("每槽只能提供最近一次随机确认记录")
        seen.add(row.original.slot_id)
        if row.turn >= use.history.turn:
            raise ValueError("只能在后续回合重新请求随机结果")
        if slots.get(row.original.slot_id) != row.replacement:
            raise MissingFact("随机技能槽已移动或被其他机制替换，需要补录来源位置")
        slots[row.original.slot_id] = row.original
    return use.model_copy(update={"slots": tuple(slots[s.slot_id] for s in use.slots)})


def random_discount(program: Program, use: Use, records: tuple[RandomSkillRecord, ...]) -> int:
    """只对本回合确认的当前随机技能减费，重复记录不重复减费。"""
    seen = {}
    amount = 0
    matched = False
    for row in records:
        if (row.battle_id, row.actor_id) != (use.battle_id, use.actor_id):
            raise ValueError("随机技能记录与当前对局或精灵不符")
        if row.source_key in seen:
            if seen[row.source_key] != row:
                raise ValueError("同一随机结果存在冲突记录")
            continue
        seen[row.source_key] = row
        if row.replacement.slot_id != use.used_slot:
            continue
        sources = [b.mechanism for b in program.branches
                   if b.definition.id == row.original.skill_id
                   and b.branch.operation == "random_skill_offer"]
        if len(sources) != 1 or row.discount != sources[0].discount:
            raise ValueError("随机减费与原技能的版本规则不符")
        if not use.history or row.turn != use.history.turn:
            raise MissingFact("随机结果已过期或当前回合未知")
        slot = next(s for s in use.slots if s.slot_id == use.used_slot)
        if slot.skill_id != row.replacement.skill_id:
            raise MissingFact("随机技能身份与本次出招不匹配")
        if matched:
            raise ValueError("同一技能槽存在多个随机替换结果")
        matched = True
        amount = row.discount
    return amount
