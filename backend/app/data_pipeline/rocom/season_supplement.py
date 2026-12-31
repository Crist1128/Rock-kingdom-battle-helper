"""补充整句模板。每条必须完整表达原文，未知随机结果和未证实公式不在此补全。"""

import re

from app.data_pipeline.rocom.season_templates import changes


def supplement(text: str, kind: str, effects: dict, category: str | None):
    trait = kind == "trait"
    rules, pending = [], []
    hits = 1 if category in ("physical", "magic") else None

    def add(op, target="actor", phase="after_use", *, element=None, **params):
        rules.append(
            dict(
                key=f"{op}_{len(rules) + 1}",
                operation=op,
                revision=1,
                phase=phase,
                target=target,
                element=element,
                params=params,
                listen="actor" if trait else "used_slot",
            )
        )

    def value(field, unit, amount=1, *, metric=None, target="actor", phase="after_use", **kw):
        add("fact_value", target, phase, field=field, unit=unit, value=amount, metric=metric, **kw)

    def gate(metric, value=1, comparison="ge"):
        return dict(metric=metric, comparison=comparison, value=value)

    def layer(eid, count, target="opponent", **kw):
        scope = "side" if target.endswith("_side") else "elf"
        if (eid, scope) not in effects.values():
            pending.append(f"缺少状态定义 {eid}")
            return
        add("add_layers", target, effect_id=eid, layers=count, **kw)

    def stats(sentence, **kw):
        found = changes(sentence, effects)
        if not found:
            pending.append(sentence)
        for row in found:
            add("add_layers", row["target"], **row["params"], **kw)

    def mod(field, amount, *, metric=None, **kw):
        unit = "current_cost_add" if field == "energy" else "current_add"
        value(field, unit, amount, metric=metric, target="source_slot", phase="on_use", **kw)

    def reaction(field, unit, amount, event, **kw):
        value(field, unit, amount, phase="reaction", event=event, **kw)

    def status_power(eid, normal, alternate=None):
        kw = dict(against="status", alternate=alternate) if alternate is not None else {}
        mod("power", normal, metric="opponent_" + eid, **kw)

    if trait:
        if m := re.fullmatch(
            r"受到致命伤害时，获得1层萌化，并免疫此次伤害。（最多触发(\d+)次）", text,
        ):
            for part in ("cocoon_gain", "cocoon_protect"):
                add("lethal_trait", phase="incoming_attack", part=part, max_uses=int(m[1]))
                rules[-1]["revision"] = 2
        elif m := re.fullmatch(
            r"每场战斗(\d+)次，受到致命伤害时保留1血，且敌方获得(\d+)层灼烧。", text,
        ):
            add("lethal_trait", phase="incoming_attack", part="phoenix_protect", max_uses=int(m[1]))
            rules[-1]["revision"] = 2
            add("lethal_trait", "opponent", "incoming_attack", part="phoenix_burn",
                max_uses=int(m[1]), burn_layers=int(m[2]))
            rules[-1]["revision"] = 2
        elif text in SIMPLE_POLICIES:
            field, unit, amount = SIMPLE_POLICIES[text]
            value(field, unit, amount, phase="on_use")
        elif text in RESPONSE_REWARDS:
            field, unit, amount = RESPONSE_REWARDS[text]
            reaction(field, unit, amount, "response_success")
        elif text in DAMAGE_HEAL:
            reaction(
                "hp",
                "requested_heal_value",
                1,
                DAMAGE_HEAL[text],
                metric="reaction_amount",
                event_subject="opponent",
            )
        elif text == "每次进入蓄力状态，获得全技能能耗永久-2。":
            reaction("energy", "protected_permanent_add", -2, "charge_started")
        elif text == "获得增益时，额外获得层数+2。":
            # 结果类型只接受普通增益，受保护特性增益不产生此信号。
            reaction("ordinary_buff", "ordinary_buff_extra_layers", 2, "ordinary_buff_gained")
        elif text == "回合结束时，若自己能量为0则脱离。":
            value(
                "leave",
                "request_leave",
                phase="turn_end",
                when=dict(kind="actor_energy_empty_at_turn_end"),
            )
        elif text == "使用防御技能后，回合结束时脱离。":
            value("leave", "request_leave_at_turn_end", category_guard="defense")
        elif text == "首次入场时，失去自己一半的当前生命。":
            value(
                "hp",
                "requested_current_hp_loss_percent",
                50,
                phase="entry",
                gates=[gate("first_entry")],
            )
        elif text in (
            "入场后首次行动，所选技能使用次数+1。",
            "入场后首次行动，所选技能使用次数+1，且该回合每次行动后回复2能量。",
        ):
            value(
                "uses", "current_add", 1, phase="on_use", gates=[gate("first_action_since_entry")]
            )
            if "回复" in text:
                value("energy", "requested_gain", 2, gates=[gate("first_action_turn")])
        elif text == "队伍存在虫系精灵，自己获得双攻+50%。":
            value(
                "dual_attack",
                "current_stat_percent",
                50,
                phase="on_use",
                gates=[gate("team_bug_present")],
            )
        elif m := re.fullmatch(
            r"队伍中每有1只其他的虫系精灵，自己入场时获得攻防速\+(\d+)%。", text
        ):
            for stat in ("dual_attack", "dual_defense", "speed"):
                value(
                    stat,
                    "protected_percent_add",
                    int(m[1]),
                    metric="team_bug_others",
                    phase="entry",
                )
        elif text == "队伍中存在被萌化的精灵时，自己获得双防+50%。":
            value(
                "dual_defense",
                "current_stat_percent",
                50,
                phase="incoming_attack",
                gates=[gate("team_has_cute")],
            )
        elif text == (
            "敌方携带技能总能耗每有1点，自己攻击时威力+10%，若敌方总能耗大于15，自己获得速度+75。"
        ):
            value(
                "power",
                "current_percent_add",
                10,
                phase="on_use",
                attack_only=True,
                metric="opponent_cost_total",
            )
            value(
                "speed",
                "flat_speed_add",
                75,
                phase="on_use",
                gates=[gate("opponent_cost_total", 15, "gt")],
            )
        elif text in INCOMING_RULES:
            metric, threshold, reduction = INCOMING_RULES[text]
            value(
                "incoming_damage",
                "damage_reduction_percent",
                reduction,
                phase="incoming_attack",
                gates=[
                    gate(metric, threshold, "le" if metric.endswith(("cost", "energy")) else "eq")
                ],
            )
        elif text == "抵抗自己携带技能系别的攻击伤害。":
            # 改写为抵抗，具体属性抵抗倍率继续由已配置克制表求值。
            value(
                "incoming_type",
                "type_resistance_override",
                phase="incoming_attack",
                gates=[gate("incoming_matches_carried")],
            )
        elif text == "每回复1能量，同时回复5%生命。":
            reaction(
                "hp", "requested_max_hp_percent", 5, "energy_recovered", metric="reaction_amount"
            )
        elif text == "攻击会使敌方已有的减益层数+3。":
            value(
                "ordinary_negative",
                "ordinary_debuff_add_each",
                3,
                target="opponent",
                when=dict(kind="attack_skill"),
            )
        elif text == "使用攻击技能时，敌方每有1层冻结，在攻击前使其获得1层星陨印记。":
            value(
                "effect_starfall_mark",
                "requested_layers",
                1,
                phase="on_use",
                target="opponent_side",
                metric="opponent_freeze",
                effect_scope="side",
                attack_only=True,
            )
        elif text == "行动时，敌方每有1层增益，本次行动技能威力+10%，速度+5。":
            for field, unit, amount in (
                ("power", "current_percent_add", 10),
                ("speed", "flat_speed_add", 5),
            ):
                value(field, unit, amount, phase="on_use", metric="opponent_buff_layers")
        elif text in BLOODLINE_ATTACKS:
            value(
                "power",
                "current_percent_add",
                100,
                phase="on_use",
                attack_only=True,
                gates=[gate(BLOODLINE_ATTACKS[text])],
            )
        elif text in ENTRY_HISTORY:
            metric, field, unit, amount = ENTRY_HISTORY[text]
            value(field, unit, amount, metric=metric, phase="entry")
        elif text == "敌方每使用1次「聚能」技能或更换精灵，自己入场时获得魔攻+20%和魔防+10%。":
            for field, amount in (("magic_attack", 20), ("magic_defense", 10)):
                value(
                    field,
                    "protected_percent_add",
                    amount,
                    metric="enemy_focus_switch_count",
                    phase="entry",
                )
        elif text == "双方场上每有1种不同的增益，自己获得物防+20%。":
            value(
                "physical_defense",
                "current_stat_percent",
                20,
                metric="field_buff_kinds",
                phase="incoming_attack",
            )
        elif text == "双方场上每有1种不同的印记，自己获得魔攻+50%。":
            value(
                "magic_attack",
                "current_stat_percent",
                50,
                metric="field_mark_kinds",
                phase="on_use",
            )
        elif text == "若先于敌方行动，行动后获得连击数+1。":
            value("hits", "protected_flat_add", 1, when=dict(kind="first"))
        elif text == "本场战斗首次使用的技能获得迅捷。":
            value(
                "swift",
                "switch_turn_available",
                phase="on_use",
                gates=[gate("first_skill_in_battle")],
            )
        elif text == "本场战斗首次使用的技能获得迅捷。拥有迅捷效果的技能先手+1。":
            value(
                "swift",
                "switch_turn_available",
                phase="on_use",
                gates=[gate("first_skill_in_battle")],
            )
            value("priority", "priority_add", 1, phase="on_use", gates=[gate("swift")])
        elif text == "携带的无额外效果的攻击技能，威力+30%。":
            value(
                "power",
                "current_percent_add",
                30,
                phase="on_use",
                attack_only=True,
                gates=[gate("non_effect_attack")],
            )
        elif text == "携带的能耗小于3的技能，获得迅捷。":
            value(
                "swift", "switch_turn_available", phase="on_use", gates=[gate("unit_cost", 3, "lt")]
            )
        elif text == "周末时自己获得双攻+40%，其他时间获得双防+40%。":
            for stat, flag in (("dual_attack", 1), ("dual_defense", 0)):
                value(
                    stat,
                    "current_stat_percent",
                    40,
                    phase="on_use" if stat == "dual_attack" else "incoming_attack",
                    gates=[gate("weekend", flag, "eq")],
                )
        elif text in {"处于草系环境中时，机械系技能威力+50%。",
                      "处于野外草系环境中时，机械系技能威力+50%。"}:
            value(
                "power",
                "current_percent_add",
                50,
                phase="on_use",
                element="mechanical",
                gates=[gate("grass_environment")],
            )
        elif text in {"天气为雨天，或处于其他水系环境中时，获得双攻+100%。",
                      "天气为雨天，或处于野外水系环境中时，获得双攻+100%。"}:
            value(
                "dual_attack",
                "current_stat_percent",
                100,
                phase="on_use",
                gates=[gate("water_environment")],
            )
        elif text == "使用技能水弹后，敌方获得双攻+10%，双防-10%。":
            for field, n in (("dual_attack", 10), ("dual_defense", -10)):
                value(
                    field,
                    "ordinary_percent_add",
                    n,
                    target="opponent",
                    gates=[gate("used_water_bullet")],
                )
        elif text == "自己力竭时，敌方获得攻防+20%。":
            for field in ("dual_attack", "dual_defense"):
                reaction(field, "ordinary_percent_add", 20, "defeated", target="opponent")
        elif text == "每受到1次攻击伤害，己方队伍获得1次随机奉献。":
            reaction(
                "dedication",
                "manual_dedication_allocation",
                1,
                "damage_received",
                target="actor_side",
            )
        elif text == "使用水系技能后，下次行动草系技能能耗-3。":
            value("grass", "next_action_element_cost_add", -3, element="water")
        elif text == "草系技能获得1次随机奉献，虫系技能使敌方获得1层寄生。":
            value(
                "dedication",
                "manual_dedication_allocation",
                1,
                target="actor_side",
                element="grass",
            )
            layer("effect_leech_seed", 1, element="bug")
        elif text == "自己力竭时，少损失1点魔力。":
            reaction("mana", "mana_loss_delta", -1, "defeated", target="actor_side")
        elif text == "攻击时，将敌方所有印记变为相同层数的星陨印记。":
            add("group_change", "opponent_side", "on_use", group="marks", mode="to_starfall",
                when=dict(kind="attack_skill"))
        elif text == "敌方精灵离场后，更换入场的精灵失去3能量。":
            reaction("energy", "requested_loss", 3, "opponent_replaced",
                     event_subject="opponent", target="opponent")
        elif text == "敌方精灵离场后，更换入场的精灵获得5层中毒。":
            reaction("effect_poison", "requested_layers", 5, "opponent_replaced",
                     event_subject="opponent", target="opponent", effect_scope="elf")
        elif text == (
            "本回合与敌方使用的技能在系别/类型/能耗上每有1项相同，"
            "回合结束时获得物攻和物防永久+10%。"
        ):
            for stat in ("physical_attack", "physical_defense"):
                value(stat, "protected_permanent_percent_add", 10, metric="turn_match_count",
                      phase="turn_end", gates=[gate("turn_match_count")])
        elif text == "回合结束时偷取敌方1层印记。":
            add("group_change", "opponent_side", "turn_end", group="marks",
                mode="steal_layers", amount=1)
        else:
            return None
        return rules, pending, None

    if text == "减伤60%，应对攻击：本回合受到致命伤害时，保留1生命值。":
        add("survive_lethal_turn", "actor", response="attack")
    elif text in MILESTONES:
        metric, threshold, field, amount, hits = MILESTONES[text]
        add("milestone_growth", "source_slot", "reaction", metric=metric,
            threshold=threshold, field=field, amount=amount)
        rules[-1]["listen"] = "carried_slot"
    elif text == "使用后两侧技能的威力永久+20，应对防御：变为威力永久+30。":
        add("adjacent_growth", "source_slot", field="power", amount=20,
            against="defense", alternate=30)
    elif text == "减伤80%，应对攻击：两侧技能能耗永久-1。":
        add("adjacent_growth", "source_slot", field="energy", amount=1, response="attack")
    elif m := re.fullmatch(
        r"造成魔伤，(\d+)连击。自己获得萌化：全技能威力永久\+(\d+)。", text,
    ):
        if not (1 <= int(m[1]) <= 99 and int(m[2]) > 0 and int(m[2]) % 10 == 0):
            return None
        hits = int(m[1])
        layer("effect_cute_regression", 1, "actor")
        add("cute_growth", field="power", layers=int(m[2]) // 10)
    elif text == "本次技能威力+40，使用后自己生命-10%。":
        mod("power", 40)
        value("hp", "requested_max_hp_loss_percent", 10)
    elif text == "本回合敌方使用的技能能耗+3，应对防御：改为全技能能耗+3。":
        add("timed_cost", "opponent", group="used", amount=3, turns=1, all_on_defense=True)
    elif text == "减伤80%，应对攻击：被应对技能能耗+3。":
        add("responded_skill_cost", "opponent", amount=3)
    elif text in ("造成魔法伤害，巧变：魔攻技能。", "造成魔伤，巧变：魔攻技能。"):
        add("skill_morph", "source_slot", pool="magic")
    elif text == "造成魔伤，3连击。巧变：翼系防御技能。":
        hits = 3
        add("skill_morph", "source_slot", pool="wing_defense")
    elif text == "使敌方身上的灼烧翻倍，并触发1次灼烧伤害。":
        add("scale_layers", "opponent", effect_id="effect_burn", multiplier=2)
        add("settle_status", "opponent", effect_id="effect_burn")
    elif text == "造成魔伤，自己累计回复至少40%生命后，每次使用本技能可回复3能量。":
        value("energy", "requested_gain", 3, gates=[gate("life_recovered_percent", 40)])
    elif text == "造成物伤，使敌方获得至少2次冻结后，每次使用本技能可使敌方能耗+1。":
        value("energy", "ordinary_flat_add", 1, target="opponent",
              gates=[gate("self_freeze_applications", 2)])
    elif text == "造成物伤，使敌方获得至少2次中毒后，每次使用本技能攻击中毒目标时威力+25。":
        mod("power", 25, gates=[gate("self_poison_applications", 2), gate("opponent_poison")])
    elif text == "造成物伤，应对状态：本次技能威力变为2倍，无视敌方系别抵抗。":
        add("current_attack", "source_slot", "on_use", field="power", mode="multiply",
            value=2, response="status")
        value("type", "ignore_type_resistance", target="source_slot", phase="on_use",
              response="status")
    elif text in (
        "造成物伤。自己每进入1次蓄力状态，本技能能耗永久-2。",
        "造成物伤，每被攻击1次。本技能能耗永久-1。",
        "造成魔伤，每受到1次抵抗的技能攻击（不含连击），本技能威力永久+20。",
        "造成物伤，每受到1次抵抗的技能攻击（不含连击），本技能能耗永久-1。",
    ):
        charge = "蓄力" in text
        power = "威力" in text
        event = (
            "charge_started" if charge else "attack_received" if "不含连击" in text
            else "damage_received"
        )
        amount = 2 if charge else 20 if power else 1
        value("power" if power else "energy", "permanent_add" if power else "permanent_reduce",
              amount, target="source_slot", phase="reaction", event=event,
              gates=[gate("incoming_resisted")] if "抵抗" in text else [])
        rules[-1]["listen"] = "carried_slot"
    elif text == "造成魔伤，2连击，每成功应对1次，本技能连击数永久+2。":
        hits = 2
        value("hits", "permanent_add", 2, target="source_slot", phase="reaction",
              event="response_success")
        rules[-1]["listen"] = "carried_slot"
    elif text == "造成魔伤，每失去5%生命，本次技能威力-10，使用后消耗全部生命。":
        mod("power", -10, metric="missing_hp_steps_5")
        value("hp", "requested_current_hp_loss_percent", 100)
    elif text == "减伤50%，应对攻击：下一次行动获得先手+1。":
        value("priority", "next_action_priority_add", 1, response="attack")
    elif text == "下次使用的技能能耗-6。":
        value("energy", "next_action_cost_add", -6)
    elif text == "减伤60%，应对攻击：敌方脱离。":
        value("leave", "request_leave", target="opponent", response="attack")
    elif text == "造成魔伤，若本次攻击未被防御技能应对，则驱散双方所有印记。":
        for target in ("actor_side", "opponent_side"):
            value("marks", "request_dispel_all_marks", target=target, exclude_response="defense")
    elif text in ("驱散双方1层印记。", "造成魔伤，驱散双方1层印记。"):
        for target in ("actor_side", "opponent_side"):
            add("group_change", target, group="marks", mode="remove_layers", amount=1)
    elif text in ("自己获得萌化。", "造成魔伤，自己获得萌化。"):
        layer("effect_cute_regression", 1, "actor")
    elif text in ("解除萌化。", "造成魔伤，解除萌化。"):
        value("effect_cute_regression", "request_remove_effect")
    elif text == "雨天的回合数延长4回合，应对防御：改为延长8回合。":
        value(
            "weather_rain",
            "weather_extend_turns",
            4,
            target="field",
            against="defense",
            alternate=8,
            when=dict(kind="weather", subject="weather_rain"),
        )
    elif text == "造成魔伤，若敌方有冻结，本次技能威力+60，应对状态：使冻结翻倍。":
        mod("power", 60, gates=[gate("opponent_freeze")])
        add("scale_layers", "opponent", effect_id="effect_freeze", multiplier=2, response="status")
    elif text == "减伤70%，应对攻击：回复能量，回复值等于被应对技能能耗的2倍。":
        value("energy", "requested_gain", 2, metric="opponent_unit_cost", response="attack")
    elif text == "造成魔伤，敌方每有1层中毒效果，本技能能耗-1，敌方获得1层中毒。":
        mod("energy", -1, metric="opponent_poison")
        layer("effect_poison", 1)
    elif text == "造成魔伤，敌方每有1层中毒效果，本次技能威力+10，应对状态：改为本次威力+40。":
        status_power("poison", 10, 40)
    elif text == "减伤50%，敌方每有1层中毒效果，本技能减伤+10%，应对攻击。":
        value("reduction", "damage_reduction_percent", 10, phase="on_use", metric="opponent_poison")
    elif text == "减伤90%，应对攻击：驱散敌方1种增益。":
        add(
            "group_change",
            "opponent",
            group="positive",
            mode="remove_kind",
            amount=1,
            response="attack",
        )
    elif text == "自己获得双攻+50%，每携带1个0能耗技能，额外+50%。":
        value("dual_attack", "ordinary_percent_add", 50, metric="zero_cost_slots", offset=50)
    elif text == "敌方获得双防-80%，应对防御：额外使被应对技能冷却2回合。":
        stats("敌方获得双防-80%。")
        add("opponent_cooldown", "opponent", turns=2, response="defense")
    elif text == "造成物伤，应对状态：回合结束使敌方紧急脱离。":
        value("leave", "request_leave_at_turn_end", target="opponent", response="status")
    elif text == "敌方和自己均脱离，先手-1。":
        add("action_modifier", phase="on_use", field="priority", value=-1)
        for target in ("actor", "opponent"):
            value("leave", "request_leave", target=target)
    elif text == "减伤50%，应对攻击：敌方和自己均脱离。":
        for target in ("actor", "opponent"):
            value("leave", "request_leave", target=target, response="attack")
    elif text == "自己脱离，下个入场精灵继承自己增益。":
        add("group_change", group="positive", mode="pass_to_next")
        add("self_leave_battlefield")
    elif text == "自己获得100%吸血。":
        value("lifesteal", "lifesteal_percent_until_switch", 100)
    elif text == "减伤90%，应对攻击：自己获得50%吸血。":
        value("lifesteal", "lifesteal_percent_until_switch", 50, response="attack")
    elif text == "脱离，应对防御：额外使敌方攻击技能能耗+4。":
        value("attack_energy", "ordinary_flat_add", 4, target="opponent", response="defense")
        add("self_leave_battlefield")
    elif text == "造成大量物伤，自己获得物攻-50%，应对状态：改为获得物攻+50%。":
        value("physical_attack", "ordinary_percent_add", -50, against="status", alternate=50)
    elif text == "自己获得双攻和双防-50%，应对防御：改为敌方获得双攻和双防-120%。":
        for stat in ("dual_attack", "dual_defense"):
            value(stat, "ordinary_percent_add", -50, exclude_response="defense")
            value(stat, "ordinary_percent_add", -120, target="opponent", response="defense")
    elif text == "造成魔伤，队伍中的精灵每携带1个虫鸣，本次技能连击数+1。":
        mod("hits", 1, metric="team_bug_song_slots")
    elif text == "造成物伤，1连击，双方携带的所有精灵每有1层萌化，本次技能连击数+1。":
        mod("hits", 1, metric="both_cute_layers")
    elif text == "自己获得魔攻+20%，己方队伍中精灵每有1个不同的系别，额外获得魔攻+10%。":
        value(
            "magic_attack", "ordinary_percent_add", 10, metric="team_distinct_elements", offset=20
        )
    elif text == "造成魔伤，若自己上回合未使用攻击技能，本技能威力永久+20。":
        value(
            "power",
            "permanent_add",
            20,
            target="source_slot",
            gates=[gate("previous_attack", 0, "eq")],
        )
    elif text == "获得连击数+100%。":
        value("hits", "hits_percent_add", 100)
    elif text == "敌方下回合回复的能量-5，冷却2回合。":
        value("energy", "next_turn_energy_recovery_add", -5, target="opponent")
        value("source_skill", "set_own_cooldown", 2)
    elif text == "敌方失去5能量，且下回合末回复3能量，应对防御：下回合不回复能量。":
        value("energy", "requested_loss", 5, target="opponent")
        value(
            "energy",
            "delayed_energy_gain_next_turn_end",
            3,
            target="opponent",
            exclude_response="defense",
        )
    elif text == "自己获得物攻和物防+60%，应对防御：额外使自己的增益翻倍。":
        stats("自己获得物攻+60%和物防+60%。")
        add("group_change", group="positive", mode="double", amount=2, response="defense")
    elif text == "敌方先手-1，应对防御：额外使敌方获得双攻-70%。":
        value("priority", "ordinary_flat_add", -1, target="opponent")
        stats("敌方获得双攻-70%。", response="defense")
    elif text == "造成物伤，敌方获得3回合禁足。":
        value("movement", "movement_lock_turns", 3, target="opponent")
    elif text == "敌方获得3回合禁足，应对防御：敌方获得双防-60%。":
        value("movement", "movement_lock_turns", 3, target="opponent")
        stats("敌方获得双防-60%。", response="defense")
    elif text == "自己获得魔攻+120%和3回合禁足。":
        stats("自己获得魔攻+120%。")
        value("movement", "movement_lock_turns", 3)
    elif text in ("造成物伤，此技能位置不会改变。", "造成魔伤，此技能位置不会改变。"):
        value("slot", "slot_lock", target="source_slot", phase="on_use")
        rules[-1]["listen"] = "carried_slot"
    elif text == "造成魔伤，应对状态：本次伤害翻倍。":
        value(
            "damage",
            "current_damage_multiply",
            2,
            target="source_slot",
            phase="on_use",
            response="status",
        )
    elif text == "造成魔伤，对混血精灵造成伤害+50%。":
        value(
            "damage",
            "current_damage_percent_add",
            50,
            target="source_slot",
            phase="on_use",
            gates=[gate("opponent_is_hybrid")],
        )
    elif text == "造成物伤，若敌方本回合更换精灵，本次威力+90且无视敌方系别抵抗。":
        mod("power", 90, when=dict(kind="opponent_switched"))
        value(
            "type",
            "ignore_type_resistance",
            target="source_slot",
            phase="on_use",
            when=dict(kind="opponent_switched"),
        )
    elif text == "减伤90%，若上次使用攻击技则本技能能耗-2，应对攻击。":
        mod("energy", -2, gates=[gate("last_used_attack")])
    elif text == "减伤90%，应对攻击：防御技能冷却-1。":
        value("defense_skills", "request_cooldown_delta", -1, response="attack")
    elif text == "减伤50%并脱离，应对攻击。":
        add("self_leave_battlefield")
    elif text == "造成大量物伤，自己等级-5。":
        value("level", "ordinary_flat_add", -5)
    elif text == "造成物伤，若击败敌方，自己等级+20。":
        value("level", "ordinary_flat_add", 20, when=dict(kind="opponent_defeated"))
    elif text == "使敌方精灵返场。":
        value("return", "request_immediate_return", target="opponent")
    elif text == "减伤70%，应对攻击：下回合所选技能使用次数+1。":
        value("uses", "next_turn_uses_add", 1, response="attack")
    elif text == "光系技能威力永久+50%，应对防御：改为永久+100%。":
        value("light_power", "permanent_percent_add", 50, against="defense", alternate=100)
    elif text == "减伤90%，应对攻击：自己获得光系技能威力永久+50%。":
        value("light_power", "permanent_percent_add", 50, response="attack")
    elif text == "携带的攻击技能获得附加中毒3，应对防御：改为获得附加中毒6。":
        value("attack_poison", "carried_attack_poison_add", 3, against="defense", alternate=6)
    else:
        return None
    return rules, pending, hits


MILESTONES = {
    "造成物伤，使用至少2次水系技能后，本技能能耗永久-3。":
        ("own_water_uses", 2, "energy", 3, 1),
    "造成魔伤，消耗至少10能量后，本技能能耗永久-5。":
        ("battle_energy_spent", 10, "energy", 5, 1),
    "造成物伤，聚能至少1次后，本技能威力永久+30。":
        ("battle_focus_count", 1, "power", 30, 1),
    "造成物伤，3连击。偷取敌方能量至少1次后，本技能连击数永久+1。":
        ("energy_stolen_count", 1, "hits", 1, 3),
    "造成魔伤，使敌方获得至少3次减益后，本技能威力永久+30。":
        ("self_debuff_applications", 3, "power", 30, 1),
}


SIMPLE_POLICIES = {
    "自己的能量可以超过能量上限。": ("energy", "energy_limit_override", 1),
    "可获得的萌化层数不受限制。": ("cute", "cute_limit_override", 1),
    "仅可以使用1号位技能。": ("skills", "available_slot_mask", 1),
    "仅可使用1号和3号位技能。": ("skills", "available_slot_mask", 5),
    "携带的技能受能耗变化效果的影响翻倍。": ("energy", "cost_change_multiplier", 2),
    "自己的能耗增加变为能耗降低；能耗降低变为能耗增加。": ("energy", "cost_change_sign", -1),
    "赋予的印记不会替换其他印记，而是同时生效。": ("marks", "mark_coexistence", 1),
}
RESPONSE_REWARDS = {
    "应对成功后，下次行动先手+1。": ("priority", "next_action_priority_add", 1),
    "应对成功后，下次攻击威力翻倍。": ("power", "next_attack_power_multiply", 2),
    "应对成功后，下次行动技能能耗-5。": ("energy", "next_action_cost_add", -5),
    "应对成功后，获得全技能威力永久+30。": ("power", "protected_permanent_add", 30),
}
DAMAGE_HEAL = {
    "敌方受到中毒效果伤害时，自己回复等量生命。": "poison_damage",
    "敌方受到灼烧伤害时，自己回复等量生命。": "burn_damage",
}
INCOMING_RULES = {
    "受到自己携带技能系别的攻击伤害-40%。": ("incoming_matches_carried", 1, 40),
    "受到非敌方系别的技能攻击时伤害-50%。": ("incoming_off_type", 1, 50),
    "能耗小于等于1的攻击技能，无法对自己造成伤害。": ("incoming_cost", 1, 100),
    "能量等于0的精灵，无法对自己造成伤害。": ("incoming_attacker_energy", 0, 100),
}
BLOODLINE_ATTACKS = {
    "攻击时，若敌方血脉是非本系的系别血脉，技能威力+100%。": "opponent_off_type_bloodline",
    "攻击时，若敌方血脉是首领血脉，技能威力+100%。": "opponent_leader_bloodline",
    "攻击时，若敌方血脉是污染血脉，技能威力+100%。": "opponent_pollution_bloodline",
}
ENTRY_HISTORY = {
    "己方精灵每应对1次，自己入场时水系和武系技能威力+20%。": (
        "team_response_count",
        "water_and_martial",
        "entry_snapshot_power_percent",
        20,
    ),
    "己方精灵每使用1次状态技能，自己入场时毒系和萌系技能威力+10。": (
        "team_status_count",
        "poison_and_cute",
        "entry_snapshot_power_add",
        10,
    ),
    "己方精灵每使用1次防御技能，自己入场时机械系和地系技能威力+10%。": (
        "team_defense_count",
        "mechanical_and_earth",
        "entry_snapshot_power_percent",
        10,
    ),
    "己方其他精灵每有1层萌化，自己入场时全技能能耗-1。": (
        "team_cute_layers",
        "energy",
        "entry_snapshot_cost_add",
        -1,
    ),
    "敌方每使用1次「聚能」技能或更换精灵，自己入场时获得魔攻+20%。": (
        "enemy_focus_switch_count",
        "magic_attack",
        "protected_percent_add",
        20,
    ),
    "己方精灵每完整使用1次「选择」技能（「明」和「暗」各1次），自己入场时获得物攻+40%。": (
        "paired_choice_count",
        "physical_attack",
        "protected_percent_add",
        40,
    ),
}
