"""共享的四槽、前回合和异常转换算术。未确认的事实不得补零。"""

import re

from app.core.element_aliases import canonical_element_type, element_type_matches

CARRY = {
    "每携带1个毒系技能进入战斗，水系技能使敌方获得1层中毒。": ("poison", "water", "poison", 1),
    "每携带1个毒系技能进入战斗，水系技能使敌方获得2层中毒。": ("poison", "water", "poison", 2),
    "每携带1个冰系技能进入战斗，地系技能威力+15%。": ("ice", "earth", "percent", 15),
    "每携带1个冰系技能进入战斗，地系技能威力+10%。": ("ice", "earth", "percent", 10),
    "每携带1个水系技能进入战斗，地系技能能耗-1。": ("water", "earth", "energy", -1),
}
COAL = "在场时，所有灼烧的衰减变为增长。"
FLAME = "在场时，衰减的灼烧变为相同层数的中毒。"
ETCH = "回合结束时，敌方每2层中毒转化为1层中毒印记。"
SWEEP = "造成魔伤，本技能威力等于敌方精灵技能总能耗的10倍。"
MIST = "回复能量，回复值等于敌方技能总能耗的一半。"
DRILL = "敌方携带技能总能耗每有1点，自己攻击时威力+10%"
DRILLS = {DRILL + "。", DRILL + "，若敌方总能耗大于15，自己获得速度+75。"}
DIVERSITY = "敌方每携带1种系别的技能，自己攻击时威力+10。"
HISTORY = {
    "造成物伤，若上回合双方有精灵使用萌系技能，自己回复7能量。": "萌",
    "造成魔伤，若上回合双方有精灵使用水系技能，敌方获得4层星陨印记。": "水",
    "造成物伤，若上回合双方有精灵使用火系技能，偷取敌方3能量。": "火",
    "敌方获得8层灼烧，若上回合双方有精灵使用光系技能，敌方额外获得12层灼烧。": "光",
}


def entry_count(types: tuple[str, ...] | None, required: str) -> int | None:
    if types is None or len(types) != 4:
        return None
    return sum(element_type_matches(item, required) for item in types)


def loadout_bonus(text: str, element: str | None, types: tuple[str, ...] | None) -> int | None:
    if text not in CARRY:
        return 0
    required, target, _, amount = CARRY[text]
    if not element_type_matches(target, element):
        return 0
    count = entry_count(types, required)
    return None if count is None else count * amount


def cost_power(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"造成[物魔]伤，(?:\d+连击，)?本技能能耗每([+-])1，威力\+(\d+)。", text)
    if match:
        return (1 if match[1] == "+" else -1, int(match[2]))
    return None


def previous_bonus(text: str) -> tuple[str, str, int] | None:
    match = re.fullmatch(
        r"若上回合双方有精灵使用(.+?)系技能，本回合自己携带的(.+?)系技能威力\+(\d+)%。",
        text,
    )
    if match:
        return canonical_element_type(match[1]), canonical_element_type(match[2]), int(match[3])
    return None


def history_operations(element: str, triggered: bool) -> list[dict]:
    """上回合系别分支，星火的基础灼烧独立于历史。"""
    if element == "光" or (element == "水" and triggered):
        return [
            dict(
                op_type="apply_effect",
                target="enemy_side",
                effect_id="effect_burn" if element == "光" else "effect_starfall_mark",
                layers=(20 if triggered else 8) if element == "光" else 4,
            )
        ]
    if not triggered:
        return []
    gain = dict(
        op_type="resource_change",
        resource_type="energy",
        target="actor_side",
        change_type="gain",
        value=7 if element == "萌" else 3,
    )
    if element == "火":
        return [dict(gain, target="enemy_side", change_type="lose"), gain]
    return [gain]


def burn_after(layers: int, active: set[str]) -> tuple[int, int]:
    """衰减奇数层向上取整，同类不叠加，煤渣草优先。"""
    lost = (layers + 1) // 2
    if COAL in active:
        return layers + lost, 0
    return layers - lost, lost if FLAME in active else 0


CATCH = "自己入场时敌方获得2层冻结，使敌方获得冻结时，也会使其获得全技能能耗+1。"
CATCH_LAYERS = {
    CATCH: 2,
    "自己入场时敌方获得1层冻结，使敌方获得冻结时，也会使其获得全技能能耗+1。": 1,
}
ON_STATUS = {
    **{("effect_freeze", text): (("effect_energy_cost_up_layered", 1),)
       for text in CATCH_LAYERS},
    ("effect_freeze", "使敌方获得冻结时，也会使其获得全技能能耗+1。"): (
        ("effect_energy_cost_up_layered", 1),
    ),
    ("effect_freeze", "使敌方获得冻结时，也会使其获得2层冻结。"): (("effect_freeze", 2),),
    ("effect_poison", "使敌方获得中毒时，也会使其获得物攻-40%和速度-40。"): (
        ("effect_physical_attack_down_layered", 4),
        ("effect_speed_down_layered", 4),
    ),
}
BEAST = "造成物伤，若自己生命低于50%，本次攻击吸血50%。"


STEEL = "造成物伤，技能威力为两侧技能威力和的三分之一，传动1。"
AXES = "造成魔伤，威力额外增加两侧技能威力差的四分之一，传动1。"
REPLACE_POWER = (SWEEP, STEEL)


def adjacent_power(left: int, right: int, *, difference: bool) -> int:
    return abs(left - right) // 4 if difference else (left + right) // 3
