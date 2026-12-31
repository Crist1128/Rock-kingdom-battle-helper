"""赛季整句模板。只生成可验证的数值或动作提案，不推断随机结果。"""

import re

from app.battle_engine import tactical
from app.battle_engine.mark_rules import BURN_MARKS, DUALITY
from app.battle_engine.passive_stats import passive_stat_rule
from app.battle_engine.trait_growth import turn_growth
from app.core.element_aliases import canonical_element_type
from app.data_pipeline.rocom.season_templates import changes


def extended(text: str, kind: str, effects: dict, category: str | None):
    trait = kind == "trait"
    hits = 1 if category in ("physical", "magic") else None
    rules = []
    pending = []

    def add(op, target="actor", phase="after_use", *, element=None, **params):
        key = op if not any(b["key"] == op for b in rules) else f"{op}_{len(rules)}"
        rules.append(
            dict(
                key=key,
                operation=op,
                revision=1,
                phase=phase,
                target=target,
                params=params,
                element=element,
                listen="actor" if trait else "used_slot",
            )
        )

    def action(field, value, target="actor", **params):
        add("action_modifier", target, "on_use", field=field, value=value, **params)

    def layers(key, count, target="opponent", phase="after_use", **params):
        scope = "side" if target.endswith("_side") else "elf"
        if (key, scope) not in effects.values():
            pending.append(f"缺少状态定义 {key}")
            return
        add("add_layers", target, phase, effect_id=key, layers=count, **params)

    def stats(sentence, *, per_hit=False, **params):
        rows = changes(sentence, effects)
        if not rows:
            pending.append(sentence)
        for row in rows:
            add(
                "per_hit_effect" if per_hit else "add_layers",
                row["target"],
                "after_hit" if per_hit else "after_use",
                **row["params"],
                **params,
            )

    def double():
        add(
            "current_attack",
            "source_slot",
            "on_use",
            field="power",
            mode="multiply",
            value=2,
            response="status",
        )

    def steal(amount, **params):
        for part, target in (("loss", "opponent"), ("gain", "actor")):
            add("steal_energy", target, amount=amount, part=part, **params)

    def drain(percent, **params):
        add("lifesteal_from_damage", "actor", "after_hit", percent=percent, **params)

    if trait:
        if rule := passive_stat_rule(text):
            add("passive_stats", phase="on_use", rule=rule.model_dump())
        elif m := re.fullmatch(r"若先于敌方攻击，本次技能威力\+(\d+)%。", text):
            action("power", int(m[1]), when=dict(kind="first"))
        elif text in GROUP_TRAITS:
            phase, target, mode = GROUP_TRAITS[text]
            add(
                "group_change",
                target,
                phase,
                group="positive" if mode == "copy" else "ordinary_modifiers",
                mode=mode,
            )
            if mode == "copy":
                pending.append("在场期间镜像获得普通增益")
        elif text in {key[1] for key in tactical.ON_STATUS}:
            if text in tactical.CATCH_LAYERS:
                layers("effect_freeze", tactical.CATCH_LAYERS[text], phase="entry")
            for (status, sentence), rewards in tactical.ON_STATUS.items():
                if text == sentence:
                    for eid, count in rewards:
                        add(
                            "applied_status",
                            "opponent",
                            "after_effect",
                            status=status,
                            reward=eid,
                            layers=count,
                        )
        elif text in tactical.CARRY:
            source, element, field, amount = tactical.CARRY[text]
            target, phase = ("opponent", "after_use") if field == "poison" else ("actor", "on_use")
            add(
                "formation_modifier",
                target,
                phase,
                mode=source,
                amount=abs(amount),
                element=element,
            )
        elif text in tactical.DRILLS or text == tactical.DIVERSITY:
            mode = "drill" if text in tactical.DRILLS else "diversity"
            add("formation_modifier", "actor", "on_use", mode=mode, amount=10)
            if "速度" in text:
                pending.append("总能耗大于15时速度+75")
        elif previous := tactical.previous_bonus(text):
            action(
                "power",
                previous[2],
                element=previous[1],
                category="attack",
                when=dict(kind="previous_element", subject=previous[0]),
            )
        elif text == "携带的防御技能能耗-2。":
            action("energy", -2, category="defense")
        elif text == "在场时，敌方全技能能耗+1。":
            action("energy", 1, "opponent")
        elif text == "自己全技能能耗+2，可以学习全部攻击技能石。":
            action("energy", 2)
            pending.append("攻击技能石学习范围")
        elif text == "可以携带多个复写/借用/取念技能，非幻系技能能耗-2。":
            action("energy", -2, category="non_illusion")
            pending.append("重复携带限制")
        elif text == "使用光系技能后，回合结束时自己返场。":
            add("schedule_return", element="light", mode="normal")
        elif text == "自己防御应对成功时，敌方获得萌化。":
            layers("effect_cute_regression", 1, when=dict(kind="defense_response"))
        elif text == "每次行动后脱离。":
            add("self_leave_battlefield")
        elif text == "天气为沙暴时，自己获得速度+50。":
            action("speed", 50, when=dict(kind="weather", subject="weather_sandstorm"))
        elif text == "天气为雨天时，使用水系攻击技能时吸血100%。":
            drain(100, element="water", when=dict(kind="weather", subject="weather_rain"))
        elif growth := turn_growth(text):
            add("turn_reward", phase="turn_end", metric=growth.metric, layers=growth.layers)
        elif text == "敌方精灵离场后，更换入场的精灵获得5层中毒。":
            layers("effect_poison", 5, phase="opponent_exit")
            pending.append("必须在替补入场后执行，离场时尚无接收者")
        elif text == "回合结束时，己方队伍获得1次随机奉献。":
            add("random_dedication", "actor_side", "turn_end", layers=1)
        elif text == "主动击败敌方后，己方队伍获得5次随机奉献。":
            add("random_dedication", "actor_side", layers=5, when=dict(kind="opponent_defeated"))
        elif text == "携带的龙系技能获得迅捷。":
            action("swift", 1, element="dragon")
        elif text == "自己技能的迸发效果延长1回合。":
            add("field_policy", "actor", "entry", field="burst_turns", value=1)
        elif text in POLICIES:
            field, value = POLICIES[text]
            add("field_policy", "field", "turn_end", field=field, value=value)
        elif text in ("在场时，所有精灵连击数固定为1。", "在场时，所有精灵连击数固定为2。"):
            action("final_hits", int(text[-2]))
        elif (
            text == "入场时获得50%吸血。"
            or text == "入场时获得50%吸血，每过量回复5%生命转化为10%物攻。"
        ):
            add("field_policy", "actor", "entry", field="lifesteal", value=50)
            if "过量" in text:
                pending.append("累计溢出治疗转物攻")
        elif text == "回合结束时，敌方每2层中毒转化为1层中毒印记。":
            add("etch_poison", "opponent_side", "turn_end")
        else:
            return None
        return rules, pending, None

    if text in GROUP_SKILLS:
        group, mode, target, amount = GROUP_SKILLS[text]
        add("group_change", target, group=group, mode=mode, amount=amount)
        if text == "驱散自己的减益，自己的增益翻倍。":
            add("dispel_all", "actor", group="negative")
            rules.reverse()
        elif text == "迅捷，驱散敌方1种增益。":
            action("swift", 1)
        elif text in ("双方已有的印记层数+1。", "造成魔伤，双方已有的印记层数+1。"):
            add("group_change", "actor_side", group=group, mode=mode, amount=amount)
    elif text == DUALITY:
        layers("effect_starfall_mark", 3, "opponent_side")
        if ("effect_starfall_mark", "side") in effects.values():
            add("scale_layers", "opponent_side", effect_id="effect_starfall_mark",
                multiplier=2, response="defense")
    elif text == BURN_MARKS:
        add("dispel_all", "actor_side", group="mark")
        add("dispel_all", "opponent_side", group="mark")
        if ("effect_burn", "elf") in effects.values():
            add("reward_removed_marks", "opponent", "after_dispel",
                effect_id="effect_burn", layers_per_removed=5, removed_from="both")
        else:
            pending.append("缺少状态定义 effect_burn")
    elif text == "造成魔伤，每次击败敌方，本技能威力永久翻倍。":
        add("slot_power", "source_slot", mode="multiply", value=2,
            when=dict(kind="opponent_defeated"))
    elif text in TIMED_COSTS:
        group, amount, turns = TIMED_COSTS[text]
        add("timed_cost", "opponent", group=group, amount=amount, turns=turns)
    elif text in TEAM_RESOURCES:
        target, group, amount = TEAM_RESOURCES[text]
        add("team_resource", target, group=group, amount=amount)
        if group == "next_entry":
            add("self_leave_battlefield")
    elif text in (tactical.STEEL, tactical.AXES):
        add(
            "adjacent_power",
            "source_slot",
            "on_use",
            mode="sum_third" if text == tactical.STEEL else "difference_quarter",
        )
    elif text == "造成魔伤，若先于敌方攻击，本次技能威力+50%。":
        action("power", 50, when=dict(kind="first"))
    elif text == "造成物伤，若先于敌方攻击，本次技能威力+50%。":
        action("power", 50, when=dict(kind="first"))
    elif text == "本技能先手-1。":
        action("priority", -1)
    elif text in {"自己获得萌化：速度永久+130。", "自己获得萌化：速度永久+80。"}:
        layers("effect_cute_regression", 1, "actor")
        add("cute_growth", field="speed", layers=8 if "+80" in text else 13)
    elif text == "自己获得萌化：全技能能耗永久-2。":
        layers("effect_cute_regression", 1, "actor")
        add("cute_growth", field="cost", layers=2)
    elif text == "驱散敌方印记，每层印记回复自己10%生命。":
        add("dispel_all", "opponent_side", group="mark")
        add("mark_healing", "actor", "after_dispel", percent=10)
    elif text == "造成物伤，1连击，本技能会受奉献影响。":
        # 命中数及奉献开关在 versioned basis 中保存，无需伪造效果分支。
        return [], [], 1
    elif text == "己方队伍获得2次随机奉献。":
        add("random_dedication", "actor_side", layers=2)
    elif text == "敌方获得2层中毒，获得1次奉献：敌方获得2层中毒。":
        layers("effect_poison", 2)
        add("dedication_gain", "actor_side", kinds=["poison"], layers=1)
    elif text == "己方队伍获得2次随机奉献，应对防御：获得所有种类的奉献各1次。":
        # 结果未知时整个选择挂起，不能先发基础两层。
        add("response_dedication", "actor_side")
    elif (
        text in tactical.HISTORY
        or text == "己方队伍获得1次随机奉献，若上回合双方有精灵使用地系技能，额外获得3次随机奉献。"
    ):
        previous = tactical.HISTORY.get(text, "地")
        gate = dict(kind="previous_element", subject=canonical_element_type(previous))
        if previous == "光":
            layers("effect_burn", 8)
            layers("effect_burn", 12, when=gate)
        elif previous == "火":
            steal(3, when=gate)
        elif previous == "萌":
            add("energy_gain", amount=7, when=gate)
        elif previous == "地":
            add("random_dedication", "actor_side", layers=1)
            add("random_dedication", "actor_side", layers=3, when=gate)
        else:
            layers("effect_starfall_mark", 4, "opponent_side", when=gate)
    elif text == tactical.MIST:
        add("formation_modifier", mode="mist")
    elif text == tactical.SWEEP:
        add("formation_modifier", "source_slot", "on_use", mode="sweep", amount=10)
    elif scale := tactical.cost_power(text):
        if combo := re.search(r"(\d+)连击", text):
            hits = int(combo[1])
        add(
            "formation_modifier",
            "source_slot",
            "on_use",
            mode="discount" if scale[0] < 0 else "surcharge",
            amount=scale[1],
        )
    elif text == "自己获得双攻+50%，本技能能耗每-1，额外获得50%。":
        add("formation_modifier", mode="drink", amount=5)
    elif text == "造成物伤，敌方每有1能量，本次技能威力-10%。":
        add("formation_modifier", "source_slot", "on_use", mode="enemy_energy", amount=10)
    elif text == "敌方获得星陨印记，获得层数等于敌方印记层数。":
        add("formation_modifier", "opponent_side", mode="mark_count")
    elif text == "造成物伤，若敌方没有星陨印记，则敌方获得3层星陨印记。":
        layers("effect_starfall_mark", 3, "opponent_side", when=dict(kind="missing_starfall"))
    elif text == "造成魔伤，若敌方本回合更换精灵，本次攻击使敌方获得萌化。":
        layers("effect_cute_regression", 1, when=dict(kind="opponent_switched"))
    elif text in RETURNS:
        target, mode, gate = RETURNS[text]
        add("schedule_return", target, mode=mode, response=gate)
    elif text in ("造成物理伤害，先手+1。", "造成物伤，先手+1。", "造成物理伤害，先手-1。"):
        action("priority", int(text[-3:-1]))
    elif text == "造成魔伤，天气为沙暴时，先手+1。":
        action("priority", 1, when=dict(kind="weather", subject="weather_sandstorm"))
    elif text == "造成物伤，2连击，若上回合双方有精灵使用幻系技能，本技能获得迅捷。":
        action("swift", 1, when=dict(kind="previous_element", subject="illusion"))
        hits = 2
    elif text in ("自己获得全技能威力+20，迅捷。", "自己获得连击数+1，迅捷。", "造成魔伤，迅捷。"):
        action("swift", 1)
        if text.startswith("自己"):
            stats(text.split("，")[0] + "。")
    elif text == "造成物伤，迅捷，应对状态：本次技能威力变为1.5倍。":
        action("swift", 1)
        action("power", 50, response="status")
    elif text in ("减伤70%，应对攻击。", "减伤50%，迅捷，应对攻击。"):
        action("reduction", int(text[2:4]), response="attack")
        if "迅捷" in text:
            action("swift", 1)
    elif text == "己方队伍获得3次随机奉献。":
        add("random_dedication", "actor_side", layers=3)
    elif text == "造成物伤，若敌方本回合更换精灵，己方队伍获得3次随机奉献。":
        add("random_dedication", "actor_side", layers=3, when=dict(kind="opponent_switched"))
    elif text == "减伤80%，应对攻击：己方队伍获得1次随机奉献。":
        add("random_dedication", "actor_side", layers=1, response="attack")
    elif text == "造成物伤，自己每失去10%生命，本技能威力+15。":
        add(
            "conditional_modifier",
            "source_slot",
            "on_use",
            field="power",
            mode="add",
            value=15,
            condition=dict(kind="actor_hp_missing_steps", amount=10),
        )
    elif text == "造成物伤，若自己生命低于50%，本次攻击吸血50%。":
        drain(50, when=dict(kind="actor_hp_below", percent=50))
    elif text == "造成物伤，应对状态：本次攻击吸血100%。":
        drain(100, response="status")
    elif text == "造成物伤，吸血50%，应对状态：本次技能威力翻倍。":
        drain(50)
        double()
    elif text == "造成物伤，2连击，若击败敌方，本技能连击数永久+2。":
        hits = 2
        add(
            "skill_growth",
            "source_slot",
            field="hits",
            delta=2,
            when=dict(kind="opponent_defeated"),
        )
    elif text == "造成魔伤，若击败敌方，自己获得魔攻+70%。":
        stats("自己获得魔攻+70%。", when=dict(kind="opponent_defeated"))
    elif text == "自己获得物攻+30%，3连击。":
        stats("自己获得物攻+30%。", per_hit=True)
        hits = 3
    elif text == "敌方获得魔攻-20%，速度-20，2连击。":
        stats("敌方获得魔攻-20%和速度-20。", per_hit=True)
        hits = 2
    elif text == "驱散自己的减益，并获得全技能能耗-1。":
        add("dispel_all", group="negative")
        stats("自己获得全技能能耗-1。")
    elif text == "敌方获得全技能威力-20，自己获得全技能威力+20。":
        stats("敌方获得全技能威力-20。")
        stats("自己获得全技能威力+20。")
    elif text == "偷取敌方2能量，脱离。":
        steal(2)
        add("self_leave_battlefield")
    elif text == "造成物伤，应对状态：额外使敌方获得全技能能耗+3。":
        stats("敌方获得全技能能耗+3。", response="status")
    elif text in (
        "自己获得物攻+80%，应对防御：额外使敌方获得物防-80%。",
        "敌方获得双防-70%，应对防御：自己额外获得物攻+70%。",
    ):
        stats(text.split("，")[0] + "。")
        stats(
            "敌方获得物防-80%。" if text.startswith("自己") else "自己获得物攻+70%。",
            response="defense",
        )
    elif text == "造成物伤，自己获得物防+70%，应对状态：本次技能威力翻倍，且物防额外+70%。":
        stats("自己获得物防+70%。")
        stats("自己获得物防+70%。", response="status")
        double()
    elif text == "造成物伤，敌方获得2层冻结，应对状态：额外获得2层，本次技能威力翻倍。":
        layers("effect_freeze", 2)
        layers("effect_freeze", 2, response="status")
        double()
    elif text == "造成魔伤，敌方获得4层灼烧，应对状态：本次技能威力和赋予灼烧翻倍。":
        layers("effect_burn", 4)
        layers("effect_burn", 4, response="status")
        double()
    else:
        return None
    return rules, pending, hits


POLICIES = {
    tactical.COAL: ("burn_growth", 1),
    tactical.FLAME: ("burn_to_poison", 1),
    "在场时，双方回合结束时的中毒效果会额外触发1次。": ("poison_repeats", 1),
    "在场时，双方回合结束时的效果会额外触发1次。": ("end_repeats", 1),
    "在场时，双方回合结束时的效果不会触发。": ("end_repeats", -1),
}

RETURNS = {
    "回合结束自己返场，下回合所选技能使用次数+1。": ("actor", "extra_use", None),
    "本回合和下个回合的结束时，自己返场。": ("actor", "repeat", None),
    "减伤80%，应对攻击：自己回合结束返场。": ("actor", "normal", "attack"),
    "造成魔伤，应对状态：回合结束时使敌方精灵返场。": ("opponent", "normal", "status"),
    (
        "自己回合结束时返场，携带的攻击技能下回合获得1个已触发过的迸发效果，"
        "应对防御：改为获得所有触发过的迸发效果。"
    ): (
        "actor",
        "inherit",
        None,
    ),
}


GROUP_SKILLS = {
    "与敌方交换增益和减益。": ("ordinary_modifiers", "exchange", "opponent", 1),
    "驱散自己的减益，自己的增益翻倍。": ("positive", "double", "actor", 2),
    "敌方的属性增益变为对应的属性减益。": ("stat_buffs", "reverse", "opponent", 1),
    "使敌方精灵减益的层数翻倍。": ("elf_negative", "double", "opponent", 2),
    "将敌方所有增益，转化为相同层数的中毒。": ("positive", "to_poison", "opponent", 1),
    "造成魔伤，驱散敌方5层增益。": ("positive", "remove_layers", "opponent", 5),
    "迅捷，驱散敌方1种增益。": ("positive", "remove_kind", "opponent", 1),
    "造成魔伤，偷取敌方1层印记。": ("marks", "steal_layers", "opponent_side", 1),
    "造成物伤，驱散敌方所有印记，应对状态：改为偷取印记。": (
        "marks",
        "dispel_or_steal",
        "opponent_side",
        1,
    ),
    "将自己的萌化转移给敌方。": ("cute", "transfer", "opponent", 1),
    "双方已有的印记层数+1。": ("marks", "add_each", "opponent_side", 1),
    "造成魔伤，双方已有的印记层数+1。": ("marks", "add_each", "opponent_side", 1),
}
GROUP_TRAITS = {
    "离场后，自己的增益和减益会被更换入场的精灵继承。": ("exit", "actor", "pass_to_next"),
    "敌方精灵离场后，其增益和减益会被更换入场的精灵继承。": (
        "opponent_exit",
        "opponent",
        "pass_to_next",
    ),
    "入场时，复制敌方的增益。在场时，若敌方获得增益自己也会获得。": ("entry", "actor", "copy"),
}
TIMED_COSTS = {
    "敌方获得全攻击技能能耗+2，持续3回合。": ("attacks", 2, 3),
    "敌方除本回合使用的技能，其他技能能耗+3，持续3回合。": ("except_used", 3, 3),
    "敌方本回合使用的技能能耗+7，持续3回合。": ("used", 7, 3),
}
TEAM_RESOURCES = {
    "为场下每个精灵回复3能量。": ("actor_side", "bench", 3),
    "造成魔伤，为场下所有精灵回复1能量。": ("actor_side", "bench", 1),
    "敌方队伍中所有精灵失去1能量。": ("opponent_side", "team", -1),
    "自己脱离，替换入场的精灵回复8能量。": ("actor_side", "next_entry", 8),
}
