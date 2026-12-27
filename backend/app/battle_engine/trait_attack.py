"""出招瞬间求值的特性。工作台、事件录入、赛季提案共用同一份条件和数值。"""

import re
from typing import Literal

from pydantic import Field

from app.battle_engine.conditions import MissingFact
from app.battle_engine.schema import Frozen
from app.battle_engine.trait_growth import entry_discount
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type


class AttackRule(Frozen):
    kind: Literal[
        "cost_eq",
        "cost_gt",
        "non_light",
        "missing_hp",
        "cute",
        "poison",
        "starfall",
        "earth_starfall",
        "ice_blizzard",
        "bug_song",
        "off_type",
    ]
    amount: int = Field(strict=True, gt=0)
    threshold: int = Field(default=0, strict=True, ge=0)

    @property
    def field(self) -> str:
        if self.kind in {"cute", "missing_hp", "poison"}:
            return "trait_hits"
        if self.kind == "bug_song":
            return "trait_power_add"
        return "trait_power_percent"

    def evaluate(
        self,
        *,
        element: str | None,
        name: str | None,
        elements: tuple[str, ...] | None,
        hp: float | None,
        cost: int | None,
        cute: int | None,
        poison: int | None,
        starfall: int | None,
        weather: tuple[str, ...] | None,
    ) -> int:
        """缺少事实与条件不成立分开处理。"""
        kind = self.kind
        if kind in {"cost_eq", "cost_gt"}:
            if cost is None:
                raise MissingFact("缺少单次实际能耗")
            return self.amount * (
                cost == self.threshold if kind == "cost_eq" else cost > self.threshold
            )
        if kind == "missing_hp":
            if hp is None or not self.threshold:
                raise MissingFact("缺少出招时生命或缺血档位")
            return int((100 - hp) // self.threshold) * self.amount if 0 < hp <= 100 else 0
        if kind == "bug_song":
            if not name:
                raise MissingFact("缺少本次技能名称")
            return self.amount * (name == "虫鸣")
        if kind in {"non_light", "earth_starfall", "ice_blizzard", "off_type"}:
            if (
                not element
                or (key := canonical_element_type(element)) not in ELEMENT_ALIASES.values()
            ):
                raise MissingFact("缺少技能系别")
            if kind == "non_light":
                return self.amount * (key != "light")
            if kind == "off_type":
                if not elements or any(e not in ELEMENT_ALIASES for e in elements):
                    raise MissingFact("缺少出招时的精灵系别")
                return self.amount * all(key != canonical_element_type(e) for e in elements)
            if kind == "ice_blizzard":
                if key != "ice":
                    return 0
                if weather is None:
                    raise MissingFact("缺少出招时天气")
                return self.amount * ("weather_blizzard" in weather)
            if key != "earth":
                return 0
        layers = {"poison": poison, "cute": cute}.get(kind, starfall)
        if layers is None:
            raise MissingFact("缺少出招时对应状态层数")
        return self.amount * layers


def attack_rule(text: str) -> tuple[AttackRule, list[str]] | None:
    """只拆出能独立确认的子句，其余仍交给赛季审核。"""
    if m := re.fullmatch(
        r"(携带的|鸭吉吉国王的种族资质大幅增加，)能耗(为|大于)(\d+)的技能，?威力\+(\d+)%。",
        text,
    ):
        return (
            AttackRule(
                kind="cost_eq" if m[2] == "为" else "cost_gt", threshold=int(m[3]), amount=int(m[4])
            ),
            [] if m[1] == "携带的" else [m[1].rstrip("，")],
        )
    if (discount := entry_discount(text)) and discount[2]:
        return AttackRule(kind="cost_eq", amount=discount[2]), [text.split("，且")[0]]
    if m := re.fullmatch(r"自己每失去([1-9]\d*)%生命，连击数\+(\d+)。", text):
        return AttackRule(kind="missing_hp", threshold=int(m[1]), amount=int(m[2])), []
    if m := re.fullmatch(
        r"(携带的|额外获得三个未携带的随机技能，且)非光系技能，?威力\+(\d+)%。", text
    ):
        rest = [] if m[1] == "携带的" else [m[1].removesuffix("，且")]
        return AttackRule(kind="non_light", amount=int(m[2])), rest
    if m := re.fullmatch(r"(?:自己)?携带的「虫鸣」技能威力\+(\d+)(?:，(.+))?。", text):
        return AttackRule(kind="bug_song", amount=int(m[1])), [m[2]] if m[2] else []
    for pattern, kind in (
        (r"自己每有1层萌化，获得连击数\+(\d+)。", "cute"),
        (r"敌方每有1层中毒效果，自己获得连击数\+(\d+)。", "poison"),
        (r"敌方每有1层星陨印记，自己的地系技能威力\+(\d+)%。", "earth_starfall"),
        (r"敌方每有1层星陨印记，自己的技能威力\+(\d+)%。", "starfall"),
        (r"天气为暴风雪时，冰系技能威力\+(\d+)%。", "ice_blizzard"),
        (r"使用非本系技能时威力\+(\d+)%。", "off_type"),
    ):
        if m := re.fullmatch(pattern, text):
            return AttackRule(kind=kind, amount=int(m[1])), []
    return None
