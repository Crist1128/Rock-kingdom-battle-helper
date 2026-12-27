"""已核实的整招组操作。候选生成与正式执行共用完整描述匹配。"""

from typing import Literal

WISH = "造成魔伤，双方已有的印记层数+1。"
DUALITY = "敌方获得3层星陨印记，应对防御：额外使敌方星陨印记层数翻倍。"
BURN_MARKS = "驱散双方所有印记，每驱散1层，敌方获得5层灼烧。"
DOUBLE_NEGATIVE = "使敌方精灵减益的层数翻倍。"
POISON_BUFFS = "将敌方所有增益，转化为相同层数的中毒。"
COMBUSTION = "使敌方身上的灼烧翻倍，并触发1次灼烧伤害。"
BLOOD = "减伤60%，应对攻击：本回合受到致命伤害时，保留1生命值。"

GroupSkill = Literal[
    "add_marks", "starfall_response", "burn_marks", "double_negative", "poison_buffs",
    "combustion",
    "blood",
]
_RULES: dict[str, GroupSkill] = {
    WISH: "add_marks",
    DUALITY: "starfall_response",
    BURN_MARKS: "burn_marks",
    DOUBLE_NEGATIVE: "double_negative",
    POISON_BUFFS: "poison_buffs",
    COMBUSTION: "combustion",
    BLOOD: "blood",
}


def group_skill(text: str) -> GroupSkill | None:
    """只接受完整已核实语句，不吞掉未来赛季追加的未知子句。"""
    return _RULES.get(text.strip())
