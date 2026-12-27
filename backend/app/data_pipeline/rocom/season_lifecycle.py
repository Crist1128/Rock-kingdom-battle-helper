"""技能生命周期补充模板。只匹配完整原句，保留随机结果和未确认公式。"""

from app.battle_engine.threat import threat_rule
from app.data_pipeline.rocom.season_templates import changes


def lifecycle(text: str, kind: str, effects: dict, category: str | None):
    """返回具有明确作用域、重置时点和来源的只读规则分支。"""
    trait = kind == "trait"
    rows, pending = [], []
    hits = 1 if category in ("physical", "magic") else None

    def add(op, target="actor", phase="after_use", **params):
        rows.append(dict(key=f"{op}_{len(rows) + 1}", operation=op, revision=1,
                         target=target, phase=phase, params=params,
                         listen="actor" if trait else "used_slot"))

    def value(field, unit, n=1, *, target="actor", phase="after_use", **params):
        add("lifecycle_value", target, phase, field=field, unit=unit, value=n, **params)
        if not trait and phase == "after_use":
            rows[-1]["params"]["completed"] = True

    def gate(metric, n=1, comparison="ge"):
        return dict(metric=metric, value=n, comparison=comparison)

    def reaction(field, unit, n, event, **params):
        value(field, unit, n, phase="reaction", event=event, **params)

    def mod(field, n, **params):
        value(field, "current_cost_add" if field == "energy" else "current_add", n,
              phase="on_use", target="source_slot", **params)

    def stats(sentence):
        actions = changes(sentence, effects)
        if not actions:
            pending.append(sentence)
        for action in actions:
            add(action["operation"], action["target"], **action["params"])

    def layer(eid, n, target="opponent", **params):
        scope = "side" if target.endswith("_side") else "elf"
        if (eid, scope) not in effects.values():
            pending.append(f"缺少状态定义 {eid}")
        else:
            add("add_layers", target, effect_id=eid, layers=n, **params)

    def reset(metric, **params):
        value(metric, "reset_history_counter", 0, **params)

    def morph(pool):
        add("skill_morph", "source_slot", pool=pool)
        rows[-1]["revision"] = 2

    def carried():
        rows[-1]["listen"] = "carried_slot"

    if not trait and text == "造成物伤，自己获得萌化：本次技能威力+60。":
        add("staged_effect_power", effect_id="effect_cute_regression", layers=1,
            part="effect", phase="on_use")
        add("staged_effect_power", "source_slot", effect_id="effect_cute_regression", layers=1,
            power=60, part="power", phase="on_use")
        return rows, pending, hits

    if not trait and text == "对自己造成物伤，应对状态：改为对敌方造成物伤，且本次技能威力+120。":
        add("attack_target", phase="on_use")
        add("current_attack", "source_slot", "on_use", field="power", mode="add", value=120,
            response="status")
        return rows, pending, 1

    if not trait and text == "若击败敌方则将中毒转化为中毒印记。":
        add("defeat_poison_mark", "opponent_side")
        return rows, pending, hits

    if trait:
        if text == "在场时，场上双方携带的技能获得巧变：同系别技能。":
            add("skill_grant", phase="on_use", kind="field_morph")
        elif text == "携带的翼系攻击技能获得选择：能耗+1，攻击时吸血100%。":
            add("skill_grant", phase="on_use", kind="wing_drain_choice",
                cost_add=1, lifesteal_percent=100)
        elif text == "自己的聚能获得选择：偷取敌方3能量。":
            add("skill_grant", phase="on_use", kind="focus_steal_choice", steal_amount=3)
        elif text == "自己携带的「虫鸣」技能威力+20，己方精灵携带的虫系技能获得巧变：虫鸣。":
            add("trait_attack", phase="on_use", rule=dict(kind="bug_song", amount=20))
            rows[-1]["key"] = "trait_attack"
            add("skill_grant", phase="on_use", kind="bug_song_morph", replacement_id="bug_song")
            pending.append("齐鸣对队友技能的授予在来源离场后的期限待确认")
        elif text == (
            "自己携带的音波弹/音爆/金属噪音/午夜噪音/广播威力提升，"
            "且获得巧变：同系别技能。"
        ):
            add("skill_grant", phase="on_use", kind="sound_morph", skill_ids_filter=[
                "sound_wave", "sonic_boom", "metal_noise", "midnight_noise", "broadcast",
            ])
            pending.append("换碟对五种技能的具体威力增量未知")
        elif text == "入场时，复制敌方的增益。在场时，若敌方获得增益自己也会获得。":
            add("group_change", phase="entry", group="positive", mode="copy")
            rows[-1]["key"] = "group_change"
            add("mirror_buff", phase="reaction")
        elif text == "入场时自己未携带的技能位置会变为敌方最近使用过的技能，且能耗-2。":
            add("entry_copy_skill", phase="entry", discount=2)
        elif threat := threat_rule(text):
            add("threat_watch", phase="turn_start", field="speed", value=threat.speed,
                once_per_entry=threat.once_per_entry)
            if threat.dual_attack:
                add("threat_watch", phase="turn_start", field="dual_attack",
                    value=threat.dual_attack)
            if threat.once_per_entry:
                add("threat_watch", phase="reaction", field="departure", value=1,
                    once_per_entry=True)
        elif text in (
            "离场后，更换入场的精灵回复20%生命且免疫寄生。",
            "离场后，更换入场的精灵获得双防+20%且免疫冻结。",
            "离场后，更换入场的精灵获得双攻+20%且免疫灼烧。",
        ):
            benefit = (
                dict(heal_percent=20, immunity="effect_leech_seed") if "回复" in text
                else dict(stat="dual_defense", stat_percent=20, immunity="effect_freeze")
                if "双防" in text
                else dict(stat="dual_attack", stat_percent=20, immunity="effect_burn")
            )
            add("successor_benefit", "actor_side", "exit", **benefit)
        elif text in (
            "攻击技能应对1次后，回满能量和生命，变为棋绮后。",
            "防御技能应对2次后，回满能量和生命，变为棋绮后。",
            "状态技能应对1次后，回满能量和生命，变为棋绮后。",
        ):
            add("response_evolution", category={"攻击": "attack", "防御": "defense",
                                              "状态": "status"}[text[:2]],
                threshold=2 if text.startswith("防御") else 1, target_form="chess_queen")
        elif text == "回合开始时，技能顺序打乱，4号位的技能能耗-4。":
            add("shuffle_slots", phase="turn_start")
            value("energy", "current_cost_add", -4, phase="on_use", positions=[4])
        elif text == "使用状态技能后，敌方获得「聒噪」技能的效果，持续3回合。":
            add("status_timed_cost", "opponent", amount=2, turns=3)
        elif text == (
            "敌方受到中毒效果伤害时，自己回复等量生命。"
            "每过量回复10%生命敌方获得1层中毒。"
        ):
            reaction("hp", "requested_heal_value", 1, "poison_damage",
                     event_subject="opponent", metric="reaction_amount")
            add("overheal_layers", "opponent", "reaction", effect_id="effect_poison",
                threshold_percent=10, layers_per_step=1)
        elif text in (
            "能量不足时，消耗5%生命，代替1能量。",
            "能量不足时，消耗5%最大生命，代替1能量。生命低于50%时，获得吸血100%。",
        ):
            add("health_energy_payment", phase="on_use", percent_per_energy=5)
            if "吸血" in text:
                add("lifesteal_from_damage", phase="after_hit", percent=100,
                    when=dict(kind="actor_hp_below", percent=50))
        elif text == "入场时获得50%吸血，每过量回复5%生命转化为10%物攻。":
            add("field_policy", phase="entry", field="lifesteal", value=50)
            reaction("physical_attack", "protected_percent_add", 10, "hp_recovered",
                     metric="new_overheal_steps_5")
        elif text == (
            "每受到1次攻击伤害，对攻击自"
            "己的精灵造成50威力物理伤害。"
        ):
            reaction("attack", "requested_physical_power", 50, "damage_received", target="opponent")
        elif text == "每回复1能量，物攻和魔攻永久+20%，攻击后重置。":
            # 来源独立的累计值，其他特性或技能的双攻不随之重置。
            value("dual_attack", "protected_percent_until_attack", 20,
                  metric="energy_recovered_since_attack", phase="on_use")
            reset("energy_recovered_since_attack", attack_only=True)
        elif text == (
            "突破能量上限并立即回复10能量，入场前"
            "己方精灵每使用1次地系技能，回复3能量。"
        ):
            value("energy", "energy_limit_override", phase="on_use")
            value("energy", "requested_gain_over_limit", 3, offset=10,
                  metric="team_earth_uses_before_entry", phase="entry")
        elif text == (
            "初始能量为0，入场前己方精灵"
            "每成功应对1次，回复5能量。"
        ):
            add("initial_resource", phase="battle_start", field="energy")
            value("energy", "requested_gain", 5, metric="team_responses_before_entry",
                  phase="entry")
        elif text == (
            "若使用技能能耗高于敌方，回合"
            "结束敌方失去能耗之差的能量。"
        ):
            value("energy", "requested_loss", metric="unit_cost", other_metric="opponent_unit_cost",
                  phase="turn_end", target="opponent")
        elif text == "攻击技能获得迸发：敌方获得全技能能耗+1。":
            value("energy", "ordinary_flat_add", target="opponent",
                  when=dict(kind="attack_skill"), gates=[gate("burst_active")])
        elif text == (
            "若回合内自己携带的技能位置发"
            "生变化，该技能能耗永久-1。"
        ):
            reaction("energy", "original_skill_permanent_reduce", 1, "slot_moved",
                     once_scope="turn", moved_skill_only=True)
        elif text == (
            "击败敌方精灵时，敌方额外损失1点魔力。"
            "被敌方精灵击败时，自己额外损失1点魔力。"
        ):
            reaction("mana", "mana_loss_delta", 1, "opponent_defeated", target="opponent_side",
                     event_subject="opponent", gates=[gate("direct_skill_defeat")])
            reaction("mana", "mana_loss_delta", 1, "defeated", target="actor_side")
        elif text == "1号和2号位技能获得传动1和威力+30。":
            value("transmission", "transmission_layers_passive", phase="on_use", positions=[1, 2])
            value("power", "current_add", 30, phase="on_use", positions=[1, 2])
        elif text == "1号位技能获得迅捷和传动1。":
            for field, unit in (("swift", "switch_turn_available"),
                                ("transmission", "transmission_layers_passive")):
                value(field, unit, phase="on_use", positions=[1])
        elif text == "1号位技能获得传动1，且使用后使敌方获得6层灼烧。":
            value("transmission", "transmission_layers_passive", phase="on_use", positions=[1])
            value("effect_burn", "requested_layers", 6, target="opponent", positions=[1],
                  effect_scope="elf", completed=True)
        elif text == "触发星陨印记时仅消耗一半层数，仍造成满层伤害。":
            value("starfall", "half_starfall_consumption", phase="on_use")
        elif text == (
            "在场时，自己携带的普通系技能变为翼系技能"
            "，若后于敌方行动，自己受到的伤害+25%。"
        ):
            value("element", "replace_normal_with_wing", phase="on_use")
            value("incoming_damage", "current_damage_percent_add", 25,
                  phase="incoming_attack", when=dict(kind="last"))
        elif text in (
            "自己使用2次不同的冰系技能后，敌方获得4层冻结，随后特性重置。",
            "自己使用2次不同的火系技能后，下次技能无需蓄力，随后特性重置。",
        ):
            ice = "冰系" in text
            metric = "own_ice_distinct_since_reset" if ice else "own_fire_distinct_since_reset"
            value("effect_freeze" if ice else "charge", "requested_layers" if ice else
                  "next_skill_charge_free", 4 if ice else 1, target="opponent" if ice else "actor",
                  gates=[gate(metric, 2)], completed=True,
                  **(dict(effect_scope="elf") if ice else {}))
            reset(metric, gates=[gate(metric, 2)], completed=True)
        elif text == "若自己在萌化状态下再获得萌化会解除萌化。":
            value("cute", "cute_gain_clears_existing", phase="on_use")
        elif text == (
            "自己无法回复生命，而是将回"
            "复生命变为敌方扣除等量生命。"
        ):
            value("hp", "heal_replaced_by_opponent_loss", phase="on_use")
        elif text == (
            "每场战斗1次，回合结束时，若自己累计消"
            "耗的能量恰好为12，则回满能量和生命。"
        ):
            value("hp_and_energy", "request_full_restore", phase="turn_end", once_scope="battle",
                  gates=[gate("battle_energy_spent", 12, "eq")])
        elif text == (
            "每回合各1次，获得增益时，同时获得全技能能"
            "耗-1，获得减益时，同时获得全技能能耗+1。"
        ):
            for event, amount in (("ordinary_buff_gained", -1), ("ordinary_debuff_gained", 1)):
                reaction("energy", "protected_flat_add", amount, event, once_scope="turn")
        elif text == (
            "王国入夜后，进入战斗时获得全技能能耗+"
            "2，回合结束时自己回复5%生命和1能量。"
        ):
            value("energy", "protected_flat_add", 2, phase="battle_start", gates=[gate("night")])
            for field, unit, n in (("hp", "requested_max_hp_percent", 5),
                                   ("energy", "requested_gain", 1)):
                value(field, unit, n, phase="turn_end", gates=[gate("night")])
        elif text == "携带的技能每累计传动8，自己获得1层风起印记。":
            value("effect_windrise_mark", "requested_layers", metric="unrewarded_transmission",
                  divisor=8, target="actor_side", effect_scope="side", phase="reaction",
                  event="history_updated", gates=[gate("unrewarded_transmission", 8)])
            value("unrewarded_transmission", "consume_history_counter", 8,
                  metric="unrewarded_transmission", divisor=8, phase="reaction",
                  event="history_updated",
                  gates=[gate("unrewarded_transmission", 8)])
        elif text == (
            "驱散1次自己的减益后，获得物攻"
            "永久+50%。（最多触发1次）"
        ):
            reaction("physical_attack", "protected_permanent_percent_add", 50,
                     "own_debuff_dispelled", once_scope="battle")
        elif text == (
            "初始能量为0，首次入场前敌方每聚能1次，回复5"
            "能量（可突破上限），在场时自己回复的能量-4。"
        ):
            add("initial_resource", phase="battle_start", field="energy")
            value("energy", "requested_gain_over_limit", 5, phase="entry", once_scope="battle",
                  metric="enemy_focus_before_first_entry")
            value("energy", "recovery_amount_add", -4, phase="on_use")
        elif text == (
            "自己携带技能的基础能耗，变为"
            "上回合双方使用的技能能耗之和。"
        ):
            value("energy", "current_skill_cost_set", phase="on_use",
                  metric="previous_both_skill_cost_sum")
        elif text == "可以携带多个复写/借用/取念技能，非幻系技能能耗-2。":
            add("action_modifier", "actor", "on_use", field="energy", value=-2,
                category="non_illusion")
            value("skills", "allow_duplicate_random_skills", phase="on_use")
        elif text == "自己全技能能耗+2，可以学习全部攻击技能石。":
            add("action_modifier", "actor", "on_use", field="energy", value=2)
            value("skills", "allow_all_attack_skill_stones", phase="on_use")
        elif text == "敌方本回合使用的技能，冷却1回合。":
            value("opponent_used_skill", "set_own_cooldown", phase="turn_end", target="opponent")
        else:
            return None
        return rows, pending, None

    if text == (
        "自己获得双攻+80%和速度+30。任"
        "意方式蓄力2次后，本技能不再需要蓄力。"
    ):
        # 外层“蓄力”处理器将此参数提升为 charge@2，避免并列两个蓄力入口。
        stats("自己获得双攻+80%。")
        stats("自己获得速度+30。")
    elif text == (
        "造成物伤，每使用1次其他火系技能，"
        "威力永久+60，使用本技能后重置。"
    ):
        mod("power", 60, metric="other_fire_uses_since_reset")
        reset("other_fire_uses_since_reset")
    elif text == "造成魔伤，每使用过1个其他系别技能，本技能威力永久+30。":
        mod("power", 30, metric="own_other_element_uses")
    elif text == "造成物伤，每回合位置发生变化时，本技能威力永久+15。":
        reaction("power", "permanent_add", 15, "slot_moved", target="source_slot",
                 once_scope="turn", moved_skill_only=True)
        carried()
    elif text in (
        "主动：本技能被动永久额外-1能耗，被动：两侧技能能耗-1，传动1。",
        "主动：本技能被动永久额外+20威力，被动：两侧技能威力+10，传动1。",
    ):
        cost = "能耗" in text
        field = "energy" if cost else "power"
        value(field, "adjacent_passive_cost_add" if cost else "adjacent_passive_power_add",
              -1 if cost else 10, phase="on_use", target="source_slot")
        carried()
        value(field, "adjacent_passive_growth_reduce" if cost else "adjacent_passive_growth_add",
              1 if cost else 20, target="source_slot")
        value("transmission", "transmission_layers_passive", phase="on_use", target="source_slot")
        carried()
    elif text in ("传动1。", "造成物伤，传动1。"):
        value("transmission", "transmission_layers_passive", phase="on_use", target="source_slot")
        carried()
    elif text in ("本回合额外传动1。", "造成物伤，本回合额外传动1。"):
        value("transmission", "transmission_layers_this_turn", target="source_slot")
    elif text == (
        "敌方获得威力-20，自己每受到1次抵抗伤害（不"
        "含连击），敌方额外获得威力-20，使用后重置。"
    ):
        value("power", "ordinary_flat_add", -20, offset=-20,
              metric="resisted_attacks_since_reset", target="opponent")
        reset("resisted_attacks_since_reset")
    elif text == (
        "减伤50%，本技能位于1号位或3号位"
        "时，额外减伤40%，应对攻击，传动1。"
    ):
        value("reduction", "damage_reduction_percent", 40, phase="on_use", positions=[1, 3])
        value("transmission", "transmission_layers_passive", phase="on_use", target="source_slot")
        carried()
    elif text == "造成物伤，位于1号位时，先手+1。传动1。":
        value("priority", "priority_add", phase="on_use", positions=[1])
        value("transmission", "transmission_layers_passive", phase="on_use", target="source_slot")
        carried()
    elif text == "敌方获得1层冻结，且每有1层冻结获得全技能能耗+1。":
        layer("effect_freeze", 1)
        # 必须由冻结实际施加后的结果求值，不用旧层数加一冒充成功。
        value("energy", "ordinary_flat_add", metric="opponent_freeze_after_gain",
              target="opponent")
    elif text == "使己方队伍中的所有精灵携带的技能跨精灵向下移动1个位置，巧变：机械系技能。":
        add("skill_morph", "source_slot", pool="mechanical_any")
        rows[-1]["revision"] = 3
        pending.append("跨精灵技能移动的队伍顺序、末尾环绕、空槽与力竭参与范围待确认")
    elif text == "造成魔伤，巧变：吸血相关技能。":
        add("skill_morph", "source_slot", pool="unresolved_lifesteal")
        rows[-1]["revision"] = 3
        pending.append("吸血相关技能的确切巧变范围待确认")
    elif text == (
        "造成魔伤，敌方获得1层冻结，应对状态："
        "额外获得4层冻结，巧变：冻结相关技能。"
    ):
        layer("effect_freeze", 1)
        layer("effect_freeze", 4, response="status")
        add("skill_morph", "source_slot", pool="unresolved_freeze")
        rows[-1]["revision"] = 3
        pending.append("冻结相关技能的确切巧变范围待确认")
    elif text == "减伤90%，应对攻击。巧变：龙系状态技能。":
        morph("dragon_status")
    elif text == "减伤70%，巧变：毒系状态技能，应对攻击。":
        morph("poison_status")
    elif text == "造成魔伤，每离场1次，本技能使用次数永久+1。":
        mod("uses", 1, metric="own_exit_count")
    elif text == (
        "自己回复60%生命，获得物攻+130%，"
        "每次应对后本技能能耗-3，使用后能耗重置。"
    ):
        mod("energy", -3, metric="response_count_since_skill_use")
        add("heal_percent", percent=60)
        stats("自己获得物攻+130%。")
        reset("response_count_since_skill_use")
    elif text == "造成魔伤，自己每先于敌方行动1次，本技能威力永久+25。":
        mod("power", 25, metric="own_first_action_count")
    elif text in (
        "本次技能威力+40，使用后自己生命-10%。",
        "造成物伤，本次技能威力+40，使用后自己生命-10%。",
    ):
        mod("power", 40)
        value("hp", "requested_max_hp_loss_percent", 10)
    elif text == (
        "自己获得双攻永久+10%，2连击。"
        "自己有减益时，本次技能连击数+1。"
    ):
        hits = 2
        value("dual_attack", "ordinary_permanent_percent_add", 10)
        mod("hits", 1, gates=[gate("debuff_layers")])
    elif text == (
        "自己的生命比例变为与敌方生命"
        "比例相同，巧变：恶系攻击技能。"
    ):
        value("hp", "request_copy_opponent_hp_ratio")
        morph("dark_attack")
    elif text == "造成魔伤，本技能系别和天气系别相同。":
        add("weather_element", "source_slot", "on_use")
    elif text == "造成物伤，敌方携带光系技能时威力+50。":
        mod("power", 50, gates=[gate("opponent_has_light_skill")])
    elif text == "造成物伤，应对状态：被应对的技能变为透射。":
        add("replace_responded_skill", "opponent", replacement_skill_id="rocom_skill_836d73f741")
    elif text in (
        "造成魔伤，自己每使用过1次选择技能，自己获得3层随机永久属性增益，使用后重置。",
        "造成魔伤，自己每使用过1次选择技能，敌方获得3层随机永久属性减益，使用后重置。",
        "自己获得随机16层属性增益，巧变：幻系攻击技能。",
        "敌方获得随机10层属性减益。",
    ):
        buff = "属性增益" in text
        counted = "每使用过" in text
        add("random_stat_allocation", "actor" if buff else "opponent",
            polarity="buff" if buff else "debuff", permanent=counted,
            layers=3 if counted else (16 if buff else 10), per_choice=counted)
        if "巧变" in text:
            morph("illusion_attack")
    elif text == "造成物伤，自己每失去10%生命，本技能能耗-1。":
        add("conditional_modifier", "source_slot", "on_use", field="energy", mode="reduce",
            value=1, condition=dict(kind="actor_hp_missing_steps", amount=10))
        add("nonlethal_payment", "source_slot", "on_use")
        rows[-1]["revision"] = 4
    elif text == "自己和敌方获得萌化：回复40%生命。":
        layer("effect_cute_regression", 1, "actor")
        layer("effect_cute_regression", 1, "opponent")
        add("cute_recovery", percent=40, recipient="actor")
        add("cute_recovery", "opponent", percent=40, recipient="opponent")
    elif text == "敌方获得2层星陨印记，每使用1次，赋予的星陨印记层数永久+1。":
        add("history_layers", "opponent_side", effect_id="effect_starfall_mark", base=2, per_use=1)
    elif text in (
        "造成魔伤，能量不足时，消耗5%生命代替1能量。",
        "减伤80%，能量不足时，消耗5%生命代替1能量，应对攻击。",
    ):
        add("health_energy_payment", phase="on_use", percent_per_energy=5)
    elif text == "若敌方本回合回复生命，改为失去2倍（含溢出的回复量）。先手+1。":
        value("priority", "priority_add", phase="on_use")
        add("heal_inversion", "opponent", multiplier=2)
    elif text in (
        "每回合随机变成己方队伍中其他精灵的技能。",
        "每回合随机变成敌方任意精灵的技能，且该技能能耗-2。",
        "每回合随机变成自己未携带的技能，且该技能能耗-2。",
    ):
        pool = ("other_allies" if "己方" in text else
                "opponents" if "敌方" in text else "not_carried")
        add("random_skill_offer", "source_slot", "turn_start", pool=pool,
            discount=0 if pool == "other_allies" else 2)
        carried()
    elif text == "与敌方交换携带的技能。":
        add("exchange_loadouts", "opponent")
    elif text == "与敌方交换生命比例。":
        value("hp", "request_hp_ratio_exchange", target="opponent")
    elif text == (
        "驱散自己所有印记，每驱散1层，获得"
        "物攻+50%。巧变：火系攻击技能。"
    ):
        add("dispel_all", "actor_side", group="mark")
        # 奖励依本次实际移除量，不能把请求层数当作已移除。
        effect = effects.get("物攻增加")
        if not effect:
            pending.append("缺少物攻增加定义")
        else:
            add("reward_removed_marks", phase="after_dispel", effect_id=effect[0],
                layers_per_removed=5, removed_from="actor")
        morph("fire_attack")
    elif text == (
        "驱散自己的减益，自己每有1层减益，"
        "本技能能耗-1，巧变：水系攻击技能。"
    ):
        mod("energy", -1, metric="debuff_layers")
        add("dispel_all", group="negative")
        morph("water_attack")
    elif text == "应对防御：改为全技能威力永久+20。":
        # 该分支由完整选择技能处理，避免与基础的临时 +20 叠加。
        return None
    elif text == (
        "减伤80%，应对攻击：期间自己每受"
        "到1次攻击伤害，获得双攻+40%。"
    ):
        # 该招后续受击由实际反应事实承载，不能在使用时预发奖励。
        reaction("dual_attack", "ordinary_percent_add", 40, "damage_received",
                 target="actor", response_bound=True,
                 gates=[gate("incoming_target_responding")])
        carried()
    elif text == "减伤70%，应对攻击：本技能变为被应对的技能。":
        value("skill", "copy_responded_skill", target="source_slot", response="attack")
    elif text == "应对攻击：打断被应对技能，并造成90威力物伤。":
        add("interrupt_action", "opponent", response="attack")
        value("attack", "requested_physical_power", 90, target="opponent", response="attack")
    elif text == (
        "减伤60%，应对攻击：对敌方造成武"
        "系物理伤害，威力与被应对技能相等。"
    ):
        value("fighting", "requested_physical_power", metric="opponent_power",
              target="opponent", response="attack")
    else:
        return None
    return rows, pending, hits
