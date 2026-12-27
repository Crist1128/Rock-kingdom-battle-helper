"""生命代付的选择报价与释放结算。只返回结果，不直接写生命、能量或死亡事件。"""

from dataclasses import dataclass

from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.cost import preview_cost
from app.battle_engine.planner import Decision, plan
from app.battle_engine.schema import ActionFacts, Use


@dataclass(frozen=True)
class PaymentQuote:
    fingerprint: str
    before: Use
    hp: int
    maximum: int
    energy: int
    energy_cost: int
    hp_cost: int
    percent: int | None
    protected_failure: bool
    survives_payment: bool = False


@dataclass(frozen=True)
class PaymentResult:
    energy_spent: int
    hp_spent: int
    hp_after: int
    skill_released: bool
    defeated: bool


def _resources(hp: int, maximum: int, energy: int) -> None:
    if (any(type(n) is not int for n in (hp, maximum, energy))
            or maximum <= 0 or not 0 < hp <= maximum or energy < 0):
        raise ValueError("支付需要当前存活生命、正整数最大生命和非负能量")


def _health_cost(
    hp_cost: int, hp: int, maximum: int, decisions: tuple[Decision, ...], use: Use,
    *, extra_fee: bool,
) -> tuple[int, bool]:
    """按彼岸之手的低血观察处理代付，不把基础能耗误判为额外加费。"""
    units = {d.change.unit for d in decisions if d.change}
    observed_v3 = "health_payment_low_hp_observation" in units
    observed_v4 = "health_payment_low_hp_confirmed" in units
    survives = observed_v3 or observed_v4 or "health_payment_keep_one" in units
    if observed_v3 and hp_cost and hp * 100 <= maximum * 10:
        if hp * 100 == maximum * 10:
            raise MissingFact("彼岸之手恰好 10% 生命是否扣血仍待确认")
        slot = next(s for s in use.slots if s.slot_id == use.used_slot)
        delta = use.conditions.external_cost_delta if use.conditions else None
        if (delta is not None and delta > 0) or slot.energy_is_runtime or extra_fee:
            raise MissingFact("彼岸之手低血时额外加费或运行时费用覆盖的代付仍待确认")
        hp_cost = 0
    if observed_v4 and hp_cost and hp * 100 <= maximum * 10:
        if hp * 100 == maximum * 10:
            hp_cost = 0
        elif not extra_fee:
            hp_cost = 0
        else:
            # 有额外费用时不应用低血免扣观察，也不套用“至少留 1 血”的保命规则。
            survives = False
    return (min(hp_cost, hp - 1) if survives else hp_cost), survives


def _has_extra_fee(use: Use, *, base_cost: int, computed_cost: int) -> bool:
    """只识别高于基础费用的明确加费或槽位运行时覆盖。"""
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    external_delta = use.conditions.external_cost_delta if use.conditions else None
    return slot.energy_is_runtime or computed_cost > base_cost or (external_delta or 0) > 0


def quote_payment(program: Program, use: Use, *, hp: int, maximum: int) -> PaymentQuote:
    """普通代付须留血，彼岸之手保命并按版本应用已确认低血观察。"""
    facts = use.conditions
    if facts is None or facts.actor_energy is None:
        raise MissingFact("缺少选择技能时的已确认能量")
    _resources(hp, maximum, facts.actor_energy)
    use = Use.model_validate({**use.model_dump(), "conditions": facts.model_copy(update={
        "actor_hp_percent": hp * 100 / maximum,
    })})
    cost = preview_cost(program, use)
    amount = cost.adjusted_cost if cost.adjusted_cost is not None else cost.cost
    if amount is None:
        raise MissingFact("技能费用尚未确定，不能生成生命代付报价")
    result = plan(program, use)
    rates = {d.change.value for d in result.proposed if d.change
             and d.change.unit == "health_percent_per_missing_energy"}
    if len(rates) > 1:
        raise MissingFact("多个生命代付比例冲突，需要确认优先级")
    percent = next(iter(rates), None)
    missing = max(0, amount - facts.actor_energy)
    if missing and percent is None:
        raise ValueError("能量不足且没有生命代付能力")
    hp_cost = (maximum * percent // 100) * missing if percent is not None else 0
    hp_cost, survives_payment = _health_cost(
        hp_cost,
        hp,
        maximum,
        result.proposed,
        use,
        extra_fee=_has_extra_fee(use, base_cost=cost.base, computed_cost=amount),
    )
    if not survives_payment and hp <= hp_cost:
        raise ValueError("选择时生命不足，支付后必须至少保留 1 点生命")
    protected_failure = survives_payment or any(
        d.change and d.change.unit == "health_payment_failure_guard" for d in result.proposed
    )
    return PaymentQuote(program.fingerprint, use, hp, maximum, facts.actor_energy,
                        amount, hp_cost, percent, protected_failure, survives_payment)


def resolve_payment(
    program: Program, quote: PaymentQuote, *, hp: int, energy: int, release: Use | None = None,
) -> PaymentResult:
    """按释放时重算。普通代付不足死亡，彼岸之手新口径保 1 血仍释放。"""
    _resources(hp, quote.maximum, energy)
    if quote.fingerprint != program.fingerprint or quote != quote_payment(
        program, quote.before, hp=quote.hp, maximum=quote.maximum,
    ):
        raise ValueError("支付报价与原始冻结输入或规则版本不符")
    current = release or quote.before
    identity = ("battle_id", "action_id", "actor_id", "side", "used_slot", "use_index")
    if any(getattr(current, key) != getattr(quote.before, key) for key in identity):
        raise ValueError("释放快照不属于选定的同一次行动")
    original = next(s for s in quote.before.slots if s.slot_id == quote.before.used_slot)
    selected = next(s for s in current.slots if s.slot_id == current.used_slot)
    if current.trigger != "skill" or original.skill_id != selected.skill_id:
        raise MissingFact("释放前所选技能已变化，需要确认实际释放技能")
    if quote.before.history and (
        not current.history or current.history.turn != quote.before.history.turn
    ):
        raise ValueError("释放快照与选择时的实际回合不一致")
    if release and (not release.conditions or release.conditions.actor_energy != energy):
        raise ValueError("释放快照能量与实际待支付能量不符")
    facts = (current.conditions or ActionFacts()).model_copy(update={
        "actor_hp_percent": hp * 100 / quote.maximum, "actor_energy": energy,
    })
    current = Use.model_validate({**current.model_dump(), "conditions": facts})
    cost = preview_cost(program, current)
    amount = cost.adjusted_cost if cost.adjusted_cost is not None else cost.cost
    if amount is None:
        raise MissingFact("释放时技能费用尚未确定")
    decisions = plan(program, current).proposed
    rates = {d.change.value for d in decisions if d.change
             and d.change.unit == "health_percent_per_missing_energy"}
    guarded = any(d.change and d.change.unit == "health_payment_failure_guard" for d in decisions)
    if rates != ({quote.percent} if quote.percent is not None else set()):
        raise MissingFact("释放时生命代付来源变化，需要重新确认")
    missing = max(0, amount - energy)
    if missing and quote.percent is None:
        raise MissingFact("释放时能量不足且没有生命代付能力")
    hp_cost = ((quote.maximum * quote.percent // 100) * missing
               if quote.percent is not None else 0)
    hp_cost, _ = _health_cost(
        hp_cost,
        hp,
        quote.maximum,
        decisions,
        current,
        extra_fee=_has_extra_fee(current, base_cost=cost.base, computed_cost=amount),
    )
    if hp <= hp_cost and guarded:
        return PaymentResult(0, 0, hp, False, False)
    failed = hp <= hp_cost
    return PaymentResult(min(energy, amount), min(hp, hp_cost), max(0, hp - hp_cost),
                         not failed, failed)
