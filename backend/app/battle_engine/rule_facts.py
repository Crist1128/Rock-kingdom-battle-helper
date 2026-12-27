"""扩展机制的冻结事实。仅接受已声明指标，缺失不能视为零。"""

from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from app.battle_engine.schema import Use

Identifier = Annotated[str, Field(min_length=1, max_length=256)]


class FactModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class TraitProfileFact(FactModel):
    """当前入场的已确认血脉、捕捉球或骰子结果，不能沿用上次入场随机值。"""

    trait_id: Identifier = Field(description="拥有该选择表的特性稳定标识")
    owner_id: Identifier = Field(description="特性持有者的对局精灵标识")
    entry_event_id: Identifier = Field(description="当前有效入场事件，返场需重新确认")
    value: Identifier = Field(description="规则包中的选项键，随机结果必须由玩家确认")
    active: bool = Field(strict=True, description="该来源当前是否仍在场且有效")


class LethalDamageFact(FactModel):
    """某段伤害结算前冻结的保命条件，整局触发数由有效历史提供。"""

    event_id: Identifier = Field(description="本段实际伤害事件 ID，补录保持不变")
    owner_id: Identifier = Field(description="受到该伤害的特性持有者")
    source: Literal["direct_skill", "indirect", "unknown"] = Field(
        description="直接技能或间接伤害，无法判定时保留 unknown",
    )
    hp_before: int = Field(strict=True, gt=0, description="受击前确定的生命值")
    damage: int = Field(strict=True, ge=0, description="本段已确认的伤害值")
    uses: int | None = Field(default=None, strict=True, ge=0, description="本局该特性已触发次数")
    cute_capacity: int | None = Field(
        default=None, strict=True, ge=0, description="本次施加前按进化阶段判断的萌化剩余空间",
    )
    cute_added: int | None = Field(
        default=None, strict=True, ge=0, le=1, description="本次致命伤害触发的实际新增萌化层数",
    )
    cute_source_event_id: Identifier | None = Field(
        default=None, description="新增萌化所关联的致命伤害事件 ID",
    )
    blood_guard_active: bool | None = Field(
        default=None, strict=True, description="本段结算前血气保护是否有效，未知不按未生效处理",
    )

    @model_validator(mode="after")
    def validate_cute_result(self) -> Self:
        if self.cute_added and self.cute_source_event_id != self.event_id:
            raise ValueError("实际新增萌化必须属于当前致命伤害事件")
        if self.cute_added and self.cute_capacity == 0:
            raise ValueError("萌化剩余空间为零与实际新增层数矛盾")
        if self.blood_guard_active and self.cute_added:
            raise ValueError("血气优先保护时不能由本段致命伤害新增化茧萌化")
        return self


Metric = Literal[
    "actor_hp",
    "opponent_hp",
    "actor_energy",
    "opponent_energy",
    "debuff_layers",
    "opponent_poison",
    "opponent_freeze",
    "opponent_cost_total",
    "zero_cost_slots",
    "unit_cost",
    "opponent_unit_cost",
    "opponent_power",
    "missing_hp_steps_5",
    "team_bug_others",
    "team_bug_present",
    "team_cute_layers",
    "both_cute_layers",
    "team_distinct_elements",
    "team_bug_song_slots",
    "opponent_buff_layers",
    "field_buff_kinds",
    "field_mark_kinds",
    "team_has_cute",
    "actor_buff_layers",
    "team_response_count",
    "team_status_count",
    "team_defense_count",
    "enemy_focus_switch_count",
    "first_entry",
    "first_action_since_entry",
    "first_skill_in_battle",
    "entry_actions",
    "battle_charge_count",
    "battle_focus_count",
    "battle_response_count",
    "battle_energy_spent",
    "actor_energy_empty_at_end",
    "opponent_is_hybrid",
    "opponent_leader_bloodline",
    "opponent_pollution_bloodline",
    "opponent_off_type_bloodline",
    "incoming_matches_carried",
    "incoming_off_type",
    "incoming_resisted",
    "incoming_cost",
    "incoming_attacker_energy",
    "actor_hp_current",
    "weekend",
    "night",
    "grass_environment",
    "water_environment",
    "previous_attack",
    "swift",
    "non_effect_attack",
    "opponent_has_light_skill",
    "slot_position",
    "charge_trigger_count",
    "self_poison_applications",
    "self_freeze_applications",
    "self_debuff_applications",
    "life_recovered_percent",
    "energy_stolen_count",
    "own_water_uses",
    "other_fire_uses_since_reset",
    "other_elements_used",
    "resisted_attacks_since_reset",
    "slot_move_count",
    "distinct_element_count",
    "paired_choice_count",
    "choice_uses_since_skill_use",
    "actor_level",
    "gained_levels",
    "turn_match_count",
    "turn_energy_spent",
    "turn_focus_count",
    "opponent_poison_after_damage",
    "reaction_amount",
    "first_action_turn",
    "used_water_bullet",
    "last_used_attack",
    "team_earth_uses_before_entry",
    "team_responses_before_entry",
    "enemy_focus_before_first_entry",
    "own_exit_count",
    "own_first_action_count",
    "own_other_element_uses",
    "own_ice_distinct_since_reset",
    "own_fire_distinct_since_reset",
    "response_count_since_skill_use",
    "energy_recovered_since_attack",
    "previous_both_skill_cost_sum",
    "incoming_target_responding",
    "unrewarded_transmission",
    "opponent_freeze_after_gain",
    "direct_skill_defeat",
    "burst_active",
    "new_overheal_steps_5",
]


class MeasuredValue(FactModel):
    metric: Metric = Field(description="已确认指标的稳定名称")
    value: int = Field(strict=True, ge=0, description="冻结的非负整数值，不接受推测")


class RuleFacts(FactModel):
    values: tuple[MeasuredValue, ...] = Field(default=(), description="本时点完整已确认的指标")

    @model_validator(mode="after")
    def unique_metrics(self) -> Self:
        if len({r.metric for r in self.values}) != len(self.values):
            raise ValueError("同一指标不能重复提供")
        binary = {
            "first_entry",
            "first_action_since_entry",
            "first_skill_in_battle",
            "team_bug_present",
            "team_has_cute",
            "actor_energy_empty_at_end",
            "opponent_is_hybrid",
            "opponent_leader_bloodline",
            "opponent_pollution_bloodline",
            "opponent_off_type_bloodline",
            "incoming_matches_carried",
            "incoming_off_type",
            "incoming_resisted",
            "weekend",
            "night",
            "grass_environment",
            "water_environment",
            "previous_attack",
            "swift",
            "non_effect_attack",
            "opponent_has_light_skill",
            "first_action_turn",
            "used_water_bullet",
            "last_used_attack",
            "incoming_target_responding",
            "direct_skill_defeat",
            "burst_active",
        }
        for row in self.values:
            if row.metric in ("actor_hp", "opponent_hp") and row.value > 100:
                raise ValueError("生命百分比不能超过 100")
            if row.metric == "slot_position" and row.value not in (1, 2, 3, 4):
                raise ValueError("技能槽编号必须在 1 至 4")
            if row.metric == "turn_match_count" and row.value > 3:
                raise ValueError("系别、类型和能耗最多三项相同")
            if row.metric in binary and row.value not in (0, 1):
                raise ValueError("真假指标只能使用 0 或 1")
        return self


ReactionKind = Literal[
    "history_updated",
    "opponent_replaced",
    "damage_received",
    "attack_received",
    "energy_recovered",
    "hp_recovered",
    "ordinary_buff_gained",
    "ordinary_debuff_gained",
    "poison_damage",
    "burn_damage",
    "charge_started",
    "response_success",
    "defeated",
    "opponent_defeated",
    "slot_moved",
    "own_debuff_dispelled",
    "own_attack_finished",
    "own_action_finished",
    "action_finished",
]


class ReactionFact(FactModel):
    """一段伤害与一次技能受击分别记录，不使用理论连击数构造实际事件。"""

    event_id: Identifier = Field(description="实际结果事件 ID，重试保持相同")
    owner_id: Identifier = Field(description="监听该结果的特性持有者")
    kind: ReactionKind = Field(description="已确认发生的结果种类")
    subject: Literal["actor", "opponent"] = Field(description="结果实际发生于持有者自身或其对手")
    subject_id: Identifier | None = Field(
        default=None, description="实际结果的精灵身份，替补入场监听必须明确填写新入场者",
    )
    skill_id: Identifier | None = Field(
        default=None, description="换位或受击结果明确关联的原技能，不以当前出招代替",
    )
    response_skill_id: Identifier | None = Field(
        default=None, description="本段受击所关联的已成功应对且仍有效的防御技能",
    )
    amount: int | None = Field(default=None, strict=True, ge=0, description="实际伤害或恢复量")
    overheal: int | None = Field(
        default=None, strict=True, ge=0, description="本次实际溢出治疗，不能用治疗请求量代替",
    )
    overheal_before: int | None = Field(
        default=None, strict=True, ge=0, description="本精灵此前累计的整点溢出治疗",
    )
    maximum_hp: int | None = Field(
        default=None, strict=True, gt=0, description="本次溢出治疗时冻结的最大生命",
    )

    @model_validator(mode="after")
    def actual_result(self) -> Self:
        if any(n is not None for n in (self.overheal, self.overheal_before, self.maximum_hp)):
            if (self.kind != "hp_recovered" or self.subject != "actor"
                    or any(n is None for n in (
                        self.overheal, self.overheal_before, self.maximum_hp,
                    ))):
                raise ValueError("溢出治疗需自身治疗事件及完整的新增量、历史量和最大生命")
        if self.kind == "opponent_replaced" and (
            self.subject != "opponent" or self.subject_id is None
        ):
            raise ValueError("敌方替补入场结果必须明确新入场精灵")
        positive = {
            "damage_received",
            "energy_recovered",
            "hp_recovered",
            "poison_damage",
            "burn_damage",
            "ordinary_buff_gained",
            "ordinary_debuff_gained",
        }
        if self.kind in positive and self.amount == 0 and not (
            self.kind == "hp_recovered" and self.overheal
        ):
            raise ValueError("实际伤害、恢复或获得层数不能为零")
        return self


def metric_value(use: "Use", metric: Metric) -> int:
    """优先从既有结构读取局内事实，其余要求专门提供，不读取当前数据库。"""
    # 局部导入避免 schema / Condition 的循环依赖。
    from app.battle_engine.conditions import MissingFact

    facts = use.conditions
    direct = {
        "actor_energy": getattr(facts, "actor_energy", None),
        "opponent_energy": use.opponent_energy,
        "debuff_layers": getattr(facts, "debuff_layers", None),
        "unit_cost": getattr(facts, "unit_energy_cost", None),
        "actor_hp": getattr(facts, "actor_hp_percent", None),
        "opponent_hp": getattr(facts, "opponent_hp_percent", None),
        "turn_energy_spent": getattr(facts, "turn_energy_spent", None),
        "turn_focus_count": getattr(facts, "turn_focus_count", None),
        "burst_active": (
            int(facts.burst_active) if facts and facts.burst_active is not None else None
        ),
    }
    value = direct.get(metric)
    if value is not None:
        return value
    if metric == "reaction_amount" and use.reaction and use.reaction.amount is not None:
        return use.reaction.amount
    if metric == "opponent_has_light_skill" and facts and facts.opponent_skill_elements is not None:
        from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type

        elements = [canonical_element_type(e) for e in facts.opponent_skill_elements]
        if any(e not in ELEMENT_ALIASES.values() for e in elements):
            raise MissingFact("敌方携带技能系别未完整确认")
        return int("light" in elements)
    if metric == "used_water_bullet" and getattr(facts, "skill_name", None):
        return int(facts.skill_name == "水弹")
    if metric == "slot_position" and use.used_slot:
        return next(i + 1 for i, slot in enumerate(use.slots) if slot.slot_id == use.used_slot)
    if (
        metric == "water_environment"
        and facts
        and facts.weather
        and "weather_rain" in facts.weather
    ):
        return 1
    if metric in ("opponent_poison", "opponent_freeze") and use.opponent_effects is not None:
        eid = "effect_" + metric.removeprefix("opponent_")
        return sum(e.layers for e in use.opponent_effects if e.effect_id == eid)
    costs = getattr(facts, "opponent_skill_costs", None)
    if metric == "opponent_cost_total" and costs is not None:
        return sum(costs)
    costs = getattr(facts, "actor_skill_costs", None)
    if metric == "zero_cost_slots" and costs is not None:
        return sum(v == 0 for v in costs)
    if metric == "missing_hp_steps_5" and getattr(facts, "actor_hp_percent", None) is not None:
        return int((100 - facts.actor_hp_percent) // 5)
    if use.rule_facts:
        row = next((r for r in use.rule_facts.values if r.metric == metric), None)
        if row:
            return row.value
    raise MissingFact(f"缺少已确认机制事实 {metric}")
