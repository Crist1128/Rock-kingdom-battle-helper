"""人工确认的槽位排列和双边技能交换。随机结果不代抽，确认不写正式状态。"""

from collections import Counter

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import Frozen, Identifier, Slot, Use

FourSlots = tuple[Slot, Slot, Slot, Slot]


class PermutationRecord(Frozen):
    """同一实际回合的原槽与最终排列，技能身份和运行时覆盖值随原槽移动。"""

    fingerprint: Identifier
    battle_id: Identifier
    actor_id: Identifier
    turn: int = Field(strict=True, ge=1)
    trait_id: Identifier
    decision_key: Identifier
    before: FourSlots
    after: FourSlots


class LoadoutExchangeRecord(Frozen):
    """同时接受双方结果所需的冻结证据，不把交换结果倒灌成原行动技能。"""

    fingerprint: Identifier
    battle_id: Identifier
    actor_id: Identifier
    opponent_id: Identifier
    action_id: Identifier
    use_index: int = Field(strict=True, ge=1)
    turn: int = Field(strict=True, ge=1)
    decision_key: Identifier
    actor_before: FourSlots
    opponent_before: FourSlots
    actor_after: FourSlots
    opponent_after: FourSlots


def _request(program: Program, use: Use, decision: Decision, unit: str,
             applied: frozenset[str]) -> None:
    if (decision not in plan(program, use, applied).proposed
            or not decision.change or decision.change.unit != unit):
        raise ValueError("需要当前冻结输入中尚未接受的有效提案")


def confirm_permutation(
    program: Program, use: Use, decision: Decision, order: tuple[str, ...], *,
    applied: frozenset[str] = frozenset(),
) -> PermutationRecord:
    """局内录入原槽 ID 的完整排列，重复技能仍可区分，恒等排列也是合法结果。"""
    _request(program, use, decision, "request_observed_permutation", applied)
    slots = {s.slot_id: s for s in use.slots}
    if len(order) != 4 or len(set(order)) != 4 or set(order) != set(slots):
        raise ValueError("需提供原四槽 ID 的完整唯一排列")
    return PermutationRecord(
        fingerprint=program.fingerprint, battle_id=use.battle_id, actor_id=use.actor_id,
        turn=use.history.turn, trait_id=decision.definition_id, decision_key=decision.key,
        before=use.slots, after=tuple(slots[key] for key in order),
    )


def confirm_loadout_exchange(
    program: Program, use: Use, opponent: Use, decision: Decision, *,
    actor_skills: tuple[str, ...], opponent_skills: tuple[str, ...],
    applied: frozenset[str] = frozenset(),
) -> LoadoutExchangeRecord:
    """双方完整技能已知后校验观察结果，不假定交换后的槽序，不复制对方临时数值。"""
    _request(program, use, decision, "request_observed_loadout_exchange", applied)
    if (use.battle_id != opponent.battle_id or use.opponent_id != opponent.actor_id
            or use.actor_id != opponent.opponent_id or use.side == opponent.side):
        raise ValueError("两侧冻结输入不属于同一对局的对应双方")
    if not opponent.history or use.history.turn != opponent.history.turn:
        raise MissingFact("需确认双方同一实际回合的携带技能")
    if (not opponent.confirmed or len(opponent.slots) != 4
            or any(not s.confirmed for s in opponent.slots)):
        raise MissingFact("敌方四槽未录齐，不能用热门技能参考代替已知技能")
    if (len(actor_skills) != 4 or len(opponent_skills) != 4
            or Counter(actor_skills) != Counter(s.skill_id for s in opponent.slots)
            or Counter(opponent_skills) != Counter(s.skill_id for s in use.slots)):
        raise ValueError("观察结果必须分别是对方原四槽技能，且保留重复技能数量")

    def swapped(before: tuple[Slot, ...], skills: tuple[str, ...]) -> tuple[Slot, ...]:
        result = []
        for original, skill_id in zip(before, skills, strict=True):
            basis = next((d.provenance.basis for d in program.rules.definitions
                          if d.kind == "skill" and d.id == skill_id and d.provenance), None)
            if basis is None:
                raise MissingFact("交换结果缺少已确认的版本化技能面板")
            result.append(Slot(slot_id=original.slot_id, skill_id=skill_id,
                               power=basis.power, energy=basis.energy, confirmed=True))
        return tuple(result)

    return LoadoutExchangeRecord(
        fingerprint=program.fingerprint, battle_id=use.battle_id, actor_id=use.actor_id,
        opponent_id=opponent.actor_id, action_id=use.action_id, use_index=use.use_index,
        turn=use.history.turn, decision_key=decision.key,
        actor_before=use.slots, opponent_before=opponent.slots,
        actor_after=swapped(use.slots, actor_skills),
        opponent_after=swapped(opponent.slots, opponent_skills),
    )
