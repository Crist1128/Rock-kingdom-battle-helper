"""成功使用整招后才触发的规则，出招、独立伤害和分段末段共用。"""

import re

SUN_GROWTH = "造成魔伤，每次击败敌方，本技能威力永久翻倍。"
INFECTION = "造成魔伤，若击败敌方则将中毒转化为中毒印记。"
GRAVITY_DEFLECT = "减伤80%，应对攻击：以魔法伤害触发敌方的星陨效果。"

FEARLESS = "减伤100%，应对攻击：减免的伤害变为回复自己生命，且本技能能耗永久+2。"
WARMUP = "下一次攻击时，技能威力翻倍，应对防御：改为威力变为4倍。"
RETREATS = {
    "自己脱离。",
    "造成物伤，2连击，自己脱离。",
    "造成魔伤，自己脱离。",
    "造成物伤，自己脱离。",
    "自己回复15%生命，随后脱离。",
    "自己脱离，下个入场精灵继承自己增益。",
    "自己脱离，替换入场的精灵回复8能量。",
    "自己脱离，更换入场的精灵以月陨星状态登场。",
}


def next_power(text: str) -> dict | None:
    """完整语句由此接管，旧包的通用威力层、翻倍效果不再重复执行。"""
    if text == WARMUP:
        return dict(mode="multiply", value=2, condition="response_defense_success", alternate=4)
    match = re.fullmatch(
        r"(?:(?:造成魔伤|减伤\d+%)，应对(攻击|状态)：)?"
        r"下(?:一)?次攻击(?:时，)?技能威力(?:\+(\d+)|翻倍)。",
        text,
    )
    if not match:
        return None
    rule = dict(mode="add", value=int(match[2])) if match[2] else dict(mode="multiply", value=2)
    if match[1]:
        rule["condition"] = (
            "response_attack_success" if match[1] == "攻击" else ("response_status_success")
        )
    return rule


def completed_operation(text: str, flags: dict) -> dict | None:
    """应对未确认时不猜测二选一倍率。其它分支沿用执行器的条件检查。"""
    if rule := next_power(text):
        if "alternate" in rule:
            value = flags.get(rule.pop("condition"))
            if type(value) is not bool:
                return dict(
                    status="unknown",
                    operation="next_attack_power",
                    reason="response_defense_unconfirmed",
                )
            alternate = rule.pop("alternate")
            if value:
                rule["value"] = alternate
        return dict(op_type="next_attack_power", target="actor_side", **rule)
    if text in RETREATS:
        return dict(op_type="self_leave_battlefield")
    if text == "减伤80%，应对攻击：自己脱离。":
        return dict(op_type="self_leave_battlefield", condition="response_attack_success")
    return None


def infection_poison_mark(text: str, *, defeated: bool, poison_layers: int) -> dict | None:
    """感染病只在整招成功且本次直接击败目标后，把击败时中毒层数授予己方印记。"""
    if text != INFECTION or not defeated or poison_layers <= 0:
        return None
    return dict(
        op_type="apply_effect",
        effect_id="effect_poison_mark",
        target="actor_side",
        layers=poison_layers,
    )
