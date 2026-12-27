"""特性的永久属性成长。赛季候选和战斗执行共用同一套触发描述。"""

import re
from dataclasses import dataclass
from typing import Literal

from app.core.element_aliases import ELEMENT_ALIASES, element_type_matches

STATUS_TYPES = {
    "灼烧": ("effect_burn", "fire"),
    "中毒": ("effect_poison", "poison"),
    "冻结": ("effect_freeze", "ice"),
    "寄生": ("effect_leech_seed", "grass"),
}


@dataclass(frozen=True)
class TurnGrowth:
    """本回合成长的共用规则。每层代表 10%，候选和正式结算使用相同参数。"""

    metric: Literal["turn_energy_spent", "turn_focus_count"]
    layers: int

    @property
    def effect_id(self) -> str:
        stat = "magic" if self.metric == "turn_energy_spent" else "physical"
        return f"effect_trait_{stat}_attack"


def turn_growth(text: str) -> TurnGrowth | None:
    """仅接受完整、已知时点和单位的描述，不将新语义静默当作旧规则。"""
    templates = (
        (r"自己每消耗1点能量，回合结束时获得魔攻\+(\d+)%。", "turn_energy_spent"),
        (r"自己每使用1次聚能，回合结束时获得物攻\+(\d+)%。", "turn_focus_count"),
    )
    for pattern, metric in templates:
        if match := re.fullmatch(pattern, text):
            percent = int(match[1])
            if percent > 0 and percent % 10 == 0:
                return TurnGrowth(metric, percent // 10)
    return None


def poison_from_mark(text: str) -> tuple[str | None, int] | None:
    """使用系别和层数倍率共用模板。读取对方队伍印记，不消耗印记。"""
    mark = re.fullmatch(
        r"使用(水系)?技能后，敌方获得中毒，获得层数等于中毒印记层数的(\d+)倍。",
        text,
    )
    if mark:
        return ("water" if mark[1] else None, int(mark[2]))
    return None


def inflicted_statuses(text: str) -> list[tuple[str | None, int | None, str, int]]:
    """每次成功使用触发一次，按技能系别或增减费后的单次费用筛选。"""
    if m := re.fullmatch(r"使用能耗小于等于(\d+)的技能时，敌方获得(\d+)层(中毒)。", text):
        return [(None, int(m[1]), m[3], int(m[2]))]
    if m := re.fullmatch(r"使用(.+?)系技能时，敌方获得(\d+)层(中毒|灼烧|寄生|冻结)。", text):
        if element := ELEMENT_ALIASES.get(m[1]):
            return [(element, None, m[3], int(m[2]))]
    parts = text.removesuffix("。").split("，")
    items = []
    for part in parts:
        m = re.fullmatch(r"(.+?)系技能使敌方获得(\d+)层(灼烧|冻结|寄生|中毒)", part)
        if not m or not (element := ELEMENT_ALIASES.get(m[1])):
            return []
        items.append((element, None, m[3], int(m[2])))
    return items


def leader_wish(text: str) -> str | None:
    """首槽替换在首领化时发生，与同一句中的克制奖励相互独立。"""
    match = re.search(r"(?:^|，)首个技能替换为([光草火水])系愿力冲击。$", text)
    return match[1] if match else None


def effective_reward(text: str) -> bool:
    """克制伤害只触发逐段攻防速与回能。"""
    if leader_wish(text):
        text = text.rsplit("，", 1)[0] + "。"
    return bool(re.fullmatch(r"造成克制伤害后，获得攻防速\+20%，并?回复2能量。", text))


@dataclass(frozen=True)
class Growth:
    trigger: str
    percent: int
    stats: tuple[str, ...] = ("dual_attack",)
    element: str | None = None
    cost: int | None = None

    @property
    def phase(self) -> str:
        return "entry" if self.trigger == "entry" else "after_use"

    def matches(
        self,
        element: str | None,
        unit_cost: int | None,
        response: bool,
        defeated: bool,
    ) -> bool:
        if self.element:
            return bool(element and element_type_matches(element, self.element))
        if self.cost is not None:
            return unit_cost == self.cost
        if self.trigger == "response_success":
            return response
        if self.trigger == "opponent_defeated":
            return defeated
        return self.trigger == "entry"

    def params(self, stat: str) -> dict:
        result = {"stat": stat, "percent": self.percent}
        if self.trigger != "entry" and not self.element:
            when = {"kind": self.trigger}
            if self.cost is not None:
                when["amount"] = self.cost
            result["when"] = when
        return result


def after_cost_growth(text: str) -> Growth | None:
    """鼓气也在伤害后结算，但与三鼓作气的永久层分开。"""
    if m := re.fullmatch(r"使用能耗为(\d+)的技能时，获得双攻和双防\+(\d+)%。", text):
        return Growth("unit_cost", int(m[2]), ("dual_attack", "dual_defense"), cost=int(m[1]))
    return None


def entry_discount(text: str) -> tuple[str, int, int] | None:
    """入场时按队伍历史快照减费，零费加成另按出招时的费用判断。"""
    m = re.fullmatch(
        r"己方精灵每使用1次(水)系技能，自己入场时获得全技能能耗-(\d+)"
        r"(?:，且能耗为0的技能威力\+(\d+)%)?。",
        text,
    )
    return (m[1], int(m[2]), int(m[3] or 0)) if m else None


def permanent_growth(text: str) -> Growth | None:
    if m := re.fullmatch(r"每入场1次，(?:永久获得双攻|获得双攻永久)\+(\d+)%。", text):
        return Growth("entry", int(m[1]))
    if m := re.fullmatch(r"应对成功后，永久获得双攻\+(\d+)%。", text):
        return Growth("response_success", int(m[1]))
    if m := re.fullmatch(r"主动击败敌方精灵时，自己永久获得双攻\+(\d+)%。", text):
        return Growth("opponent_defeated", int(m[1]))
    if m := re.fullmatch(r"使用(.+?)系技能后，获得双攻永久\+(\d+)%。", text):
        if element := ELEMENT_ALIASES.get(m[1]):
            return Growth("skill_element", int(m[2]), element=element)
    if m := re.fullmatch(r"使用能耗为(\d+)的技能后，获得双攻和双防永久\+(\d+)%。", text):
        return Growth("unit_cost", int(m[2]), ("dual_attack", "dual_defense"), cost=int(m[1]))
    return None
