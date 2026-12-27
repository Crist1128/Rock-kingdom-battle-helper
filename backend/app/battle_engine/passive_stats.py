"""持续条件特性只生成当前属性贡献，不写入可清除的普通增益。"""

import re
from typing import Literal

from pydantic import Field

from app.battle_engine.conditions import MissingFact
from app.battle_engine.schema import Frozen


class PassiveStatRule(Frozen):
    """以已经确认的局内事实求值，不累加历史已发放的层数。"""

    metric: Literal[
        "energy", "cost_below", "allies_defeated", "all_defeated", "starfall", "entry_actions",
    ]
    amount: int = Field(strict=True, gt=0)
    threshold: int = Field(default=0, strict=True, ge=0)

    @property
    def stat(self) -> str:
        if self.metric == "entry_actions":
            return "physical_attack"
        if self.metric in ("energy", "cost_below"):
            return "dual_defense"
        return "physical_defense" if self.metric == "starfall" else "dual_attack"

    def evaluate(
        self,
        *,
        energy: int | None = None,
        costs: tuple[int, ...] | None = None,
        allies: int | None = None,
        opponents: int | None = None,
        starfall: int | None = None,
        entry_actions: int | None = None,
    ) -> int:
        if self.metric == "entry_actions":
            if entry_actions is None:
                raise MissingFact("本次入场后的已完成行动数未确认")
            return max(0, self.threshold - self.amount * entry_actions)
        value = {
            "energy": energy,
            "allies_defeated": allies,
            "starfall": starfall,
        }.get(self.metric)
        if self.metric == "cost_below":
            if costs is None or len(costs) != 4:
                raise MissingFact("本方四槽实际单次费用未确认")
            value = int(sum(costs) < self.threshold)
        elif self.metric == "all_defeated":
            if allies is None or opponents is None:
                raise MissingFact("双方力竭数量未确认")
            value = allies + opponents
        if value is None:
            raise MissingFact(
                {
                    "energy": "当前能量未确认",
                    "allies_defeated": "本方力竭数量未确认",
                    "starfall": "敌方星陨印记未确认",
                }.get(self.metric, "特性条件未确认")
            )
        return value * self.amount


def passive_stat_rule(text: str) -> PassiveStatRule | None:
    """完整匹配持续属性条件及入场后行动衰减。"""
    rules = (
        (r"每有1能量，获得双防\+(\d+)%。", "energy"),
        (r"己方队伍中每有1只力竭的精灵，自己获得双攻\+(\d+)%。", "allies_defeated"),
        (r"双方队伍中每有1只力竭的精灵，自己获得双攻\+(\d+)%。", "all_defeated"),
        (r"敌方每有1层星陨印记，自己获得物防\+(\d+)%。", "starfall"),
    )
    for pattern, metric in rules:
        if match := re.fullmatch(pattern, text):
            return PassiveStatRule(metric=metric, amount=int(match[1]))
    if match := re.fullmatch(r"总技能能耗小于(\d+)时，自己获得双防\+(\d+)%。", text):
        return PassiveStatRule(metric="cost_below", threshold=int(match[1]), amount=int(match[2]))
    if text == "入场时，获得物攻+100%，每次行动后-20%。":
        return PassiveStatRule(metric="entry_actions", threshold=100, amount=20)
    return None
