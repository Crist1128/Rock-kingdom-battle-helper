"""生命周期的纯计算。只消费已接受提案，不写资源、状态或历史事件。"""

from app.battle_engine.planner import Plan
from app.battle_engine.rule_facts import RuleFacts

STARWATCH = "触发星陨印记时仅消耗一半层数，仍造成满层伤害。"


def starfall_remaining(layers: int, *, half_consumption: bool) -> int:
    """伤害始终读取原层数。守望星消耗向下取整，奇数层留下较大的一半。"""
    if type(layers) is not int or layers < 0:
        raise ValueError("星陨层数必须为非负整数")
    return layers - layers // 2 if half_consumption else 0


def overheal_steps(previous: int, added: int, maximum: int, *, percent: int = 5) -> int:
    """实际溢出量先累计再过门槛，不能逐段丢弃不足门槛的部分。"""
    if any(type(n) is not int for n in (previous, added, maximum, percent)):
        raise ValueError("溢出治疗必须使用整点生命")
    if previous < 0 or added < 0 or maximum <= 0 or not 1 <= percent <= 100:
        raise ValueError("溢出量须非负，最大生命须为正数")
    threshold = maximum * percent
    return (previous + added) * 100 // threshold - previous * 100 // threshold


def accepted_counters(result: Plan, accepted: frozenset[str]) -> RuleFacts:
    """从同一冻结事实产生确定的新计数，重复接受同一提案不重复扣除。"""
    values = {row.metric: row.value for row in (result.before.rule_facts or RuleFacts()).values}
    seen = set()
    for row in result.proposed:
        change = row.change
        if row.key not in accepted or row.key in seen or not change:
            continue
        seen.add(row.key)
        if change.unit not in ("reset_history_counter", "consume_history_counter"):
            continue
        if change.field not in values:
            raise ValueError("不能重置或扣除未知的历史计数")
        if change.unit == "reset_history_counter":
            values[change.field] = 0
        else:
            if not 0 <= change.value <= values[change.field]:
                raise ValueError("历史消费量超出已确认计数")
            values[change.field] -= change.value
    return RuleFacts(values=tuple(dict(metric=k, value=v) for k, v in values.items()))
