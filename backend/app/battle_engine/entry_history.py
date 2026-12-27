"""按战斗开始和入场分开结算，队伍历史只读取入场之前的成功使用。"""

import re
from typing import Literal

from pydantic import Field

from app.battle_engine.schema import ElementUses, Frozen
from app.battle_engine.trait_growth import entry_discount
from app.core.element_aliases import canonical_element_type


class EntryReward(Frozen):
    """同一动作可按单系、多个系别合计，或已使用的不同系别数计算。"""

    field: Literal[
        "effect_trait_entry_cost",
        "effect_trait_power",
        "effect_trait_armor_five",
        "effect_trait_stats_five",
        "effect_trait_dual_attack",
        "effect_trait_dual_defense",
        "effect_trait_entry_speed",
        "energy",
        "hp_percent",
    ]
    elements: tuple[Literal["water", "fire", "ice", "earth", "fighting", "grass"], ...]
    amount: int = Field(strict=True, gt=0)
    limit: int | None = Field(default=None, strict=True, gt=0)

    def value(self, history: tuple[ElementUses, ...]) -> int:
        if self.elements:
            count = sum(row.count for row in history if row.element in self.elements)
        else:
            count = len({row.element for row in history if row.count})
        return self.amount * (min(count, self.limit) if self.limit else count)


def entry_rewards(text: str) -> list[EntryReward]:
    """精确识别整句，只有明确写出初始资源的条目同时触发开局规则。"""

    def reward(field, elements, amount=1, limit=None):
        return EntryReward(field=field, elements=elements, amount=amount, limit=limit)

    if water := entry_discount(text):
        return [reward("effect_trait_entry_cost", ("water",), water[1])]
    if m := re.fullmatch(
        r"己方精灵每使用1次火系技能，自己入场时获得全技能威力\+(\d+)(和物防\+5%)?。?", text
    ):
        power = int(m[1])
        if not power or power % 10:
            return []
        result = [reward("effect_trait_power", ("fire",), power // 10)]
        if m[2]:
            result.append(reward("effect_trait_armor_five", ("fire",)))
        return result
    if text == "己方精灵每使用过1个不同系别的技能，自己入场时获得双攻+10%。":
        return [reward("effect_trait_dual_attack", ())]
    if text == "己方精灵每使用1次武系或地系技能，自己入场时获得攻防+5%。":
        return [reward("effect_trait_stats_five", ("fighting", "earth"))]
    if text == "入场前己方精灵每使用1次火系技能，获得攻防+10%，速度+10。（最多触发10次）":
        return [
            reward("effect_trait_" + field, ("fire",), limit=10)
            for field in ("dual_attack", "dual_defense", "entry_speed")
        ]
    if m := re.fullmatch(
        r"初始能量为0，入场前己方精灵每放1次([地冰火])系技能，回复([1-9]\d*)能量。", text
    ):
        return [reward("energy", (canonical_element_type(m[1]),), int(m[2]))]
    if text == "初始生命为10%，入场前己方精灵每使用1次草系技能，回复30%生命。":
        return [reward("hp_percent", ("grass",), 30)]
    return []


def initial_resource(text: str) -> Literal["energy", "hp_percent"] | None:
    for item in entry_rewards(text):
        if item.field in ("energy", "hp_percent"):
            return item.field
    return None
