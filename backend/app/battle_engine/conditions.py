"""本次行动的条件求值。只读确认输入，区分缺失、条件不成立和按层累计。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from app.battle_engine.schema import Frozen, Key, Use


class MissingFact(Exception):
    """局内输入不完整，调用方只挂起当前分支。"""


class Condition(Frozen):
    """返回 0 或触发倍数。只有显式按层或按只计算时才能返回多倍。"""

    kind: Literal[
        "opponent_switched",
        "first",
        "last",
        "previous_element",
        "missing_starfall",
        "defense_response",
        "attack_skill",
        "previous_status",
        "previous_response",
        "actor_hp_above",
        "actor_hp_below",
        "actor_hp_missing_steps",
        "opponent_hp_below",
        "opponent_hp_missing_steps",
        "actor_energy",
        "actor_entry_mana",
        "opponent_entry_mana",
        "weather",
        "opponent_effect",
        "opponent_mark",
        "debuff",
        "defeated_opponents",
        "selected_choice",
        "opponent_action_interrupted",
        "opponent_energy_at_most",
        "opponent_defeated",
        "actor_energy_empty_after_use",
        "actor_energy_empty_at_turn_end",
        "actor_dealt_super_effective",
        "response_success",
        "unit_cost",
        "unit_cost_at_most",
        "received_skill_attack",
        "skill_completed",
    ]
    subject: Key | None = None
    value: Key | None = None
    amount: int | None = Field(default=None, strict=True, ge=0)
    percent: int | None = Field(default=None, strict=True, ge=0, le=100)
    per_unit: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_parameters(self) -> Self:
        if (self.percent is not None) != ("_hp_" in self.kind and "steps" not in self.kind):
            raise ValueError("仅生命条件需要百分比")
        if self.kind in ("actor_hp_missing_steps", "opponent_hp_missing_steps", "actor_energy"):
            if self.amount is None or self.amount < 1:
                raise ValueError("生命缺失步长和能量条件需要正数 amount")
        if self.kind in ("weather", "opponent_effect", "selected_choice") and self.subject is None:
            raise ValueError("触发条件必须指定对应的定义或选择键")
        if self.kind == "selected_choice" and self.value is None:
            raise ValueError("选择条件必须指定选项")
        if self.value is not None and self.kind != "selected_choice":
            raise ValueError("只有选择条件能指定选项")
        if self.kind in ("unit_cost", "unit_cost_at_most") and self.amount is None:
            raise ValueError("单次能耗条件需要指定费用")
        if self.kind in ("actor_entry_mana", "opponent_entry_mana") and (
            self.amount is None or self.amount > 4
        ):
            raise ValueError("入场魔力要求必须为 0 到 4 点")
        if self.kind == "opponent_energy_at_most" and self.amount is None:
            raise ValueError("敌方能量条件必须指定上限")
        if self.amount is not None and self.kind not in (
            "opponent_energy_at_most",
            "actor_hp_missing_steps",
            "opponent_hp_missing_steps",
            "actor_energy",
            "actor_entry_mana",
            "opponent_entry_mana",
            "unit_cost",
            "unit_cost_at_most",
        ):
            raise ValueError("该条件不接受数量参数")
        if self.kind == "previous_element" and not self.subject:
            raise ValueError("上回合系别条件缺少目标系别")
        if self.subject and self.kind not in (
            "previous_element",
            "weather",
            "opponent_effect",
            "opponent_mark",
            "selected_choice",
        ):
            raise ValueError("该条件不能指定状态")
        if self.per_unit and self.kind not in (
            "debuff",
            "defeated_opponents",
            "opponent_effect",
            "opponent_mark",
        ):
            raise ValueError("该条件不能按数量累计")
        return self

    def references(self) -> tuple[tuple[str, str], ...]:
        if not self.subject or self.kind in ("selected_choice", "previous_element"):
            return ()
        scope = {"weather": "field", "opponent_effect": "elf", "opponent_mark": "side"}
        return ((self.subject, scope[self.kind]),)

    def factor(self, use: Use) -> int:
        if self.kind == "previous_element":
            from app.core.element_aliases import element_type_matches

            if not use.conditions or use.conditions.previous_elements is None:
                raise MissingFact("上回合出招系别不完整")
            return int(
                any(element_type_matches(e, self.subject) for e in use.conditions.previous_elements)
            )
        if self.kind == "missing_starfall":
            if not use.conditions or use.conditions.opponent_marks is None:
                raise MissingFact("敌方印记未知")
            return int(
                not any(
                    e.effect_id == "effect_starfall_mark" and e.layers
                    for e in use.conditions.opponent_marks
                )
            )
        if self.kind == "attack_skill":
            if not use.conditions or use.conditions.attack_skill is None:
                raise MissingFact("技能类别未知")
            return int(use.conditions.attack_skill)
        if self.kind == "defense_response":
            if not use.conditions or not use.conditions.skill_category or use.response is None:
                raise MissingFact("防御应对未知")
            return int(use.conditions.skill_category == "defense" and use.response != "failed")
        if self.kind in ("actor_entry_mana", "opponent_entry_mana"):
            value = getattr(use.conditions, self.kind, None)
            if use.trigger != "entry" or value is None:
                raise MissingFact("缺少入场时的队伍魔力记录")
            return int(value == self.amount)
        if self.kind == "skill_completed":
            if use.skill_completion is None or use.skill_completion == "unknown":
                raise MissingFact("技能是否完成尚未确认")
            return int(use.skill_completion == "completed")
        if self.kind == "opponent_action_interrupted":
            if use.opponent_action is None or use.opponent_action.interrupted is None:
                raise MissingFact("敌方技能是否已被打断尚未确认")
            return int(use.opponent_action.interrupted)
        if self.kind == "opponent_energy_at_most":
            if use.opponent_energy is None:
                raise MissingFact("敌方行动前能量未知")
            return int(use.opponent_energy <= self.amount)
        if self.kind == "opponent_defeated":
            if use.conditions is None or use.conditions.opponent_defeated is None:
                raise MissingFact("本次技能是否击败敌方尚未确认")
            return int(use.conditions.opponent_defeated)
        if self.kind == "actor_energy_empty_after_use":
            if use.conditions is None or use.conditions.actor_energy_empty_after_use is None:
                raise MissingFact("本次支付后能量是否耗尽尚未确认")
            return int(use.conditions.actor_energy_empty_after_use)
        if self.kind == "actor_energy_empty_at_turn_end":
            if use.conditions is None or use.conditions.actor_energy_empty_at_turn_end is None:
                raise MissingFact("回合结束时行动方能量是否为零尚未确认")
            return int(use.conditions.actor_energy_empty_at_turn_end)
        if self.kind == "actor_dealt_super_effective":
            if use.conditions is None or use.conditions.actor_dealt_super_effective is None:
                raise MissingFact("本次是否造成克制伤害尚未确认")
            return int(use.conditions.actor_dealt_super_effective)
        if self.kind in ("unit_cost", "unit_cost_at_most"):
            if use.conditions is None or use.conditions.unit_energy_cost is None:
                raise MissingFact("本次技能的单次能耗未确认")
            if self.kind == "unit_cost_at_most":
                return int(use.conditions.unit_energy_cost <= self.amount)
            return int(use.conditions.unit_energy_cost == self.amount)
        if self.kind == "response_success":
            if use.response is None:
                raise MissingFact("本次应对结果尚未确认")
            return int(use.response != "failed")
        if self.kind == "received_skill_attack":
            if use.conditions is None or use.conditions.received_skill_attack is None:
                raise MissingFact("本次是否受到技能攻击尚未确认")
            return int(use.conditions.received_skill_attack)
        if self.kind == "actor_energy":
            if use.conditions is None or use.conditions.actor_energy is None:
                raise MissingFact("行动前己方能量尚未确认")
            return int(use.conditions.actor_energy // self.amount)
        if self.kind == "selected_choice":
            if use.choices is None:
                raise MissingFact("本次技能的选择结果未知")
            return int(
                any(
                    item.choice_id == self.subject and item.option_id == self.value
                    for item in use.choices
                )
            )
        facts = use.conditions
        if self.kind in ("opponent_effect", "opponent_mark"):
            if self.kind == "opponent_effect":
                rows = use.opponent_effects if use.opponent_id else None
            else:
                rows = facts.opponent_marks if facts else None
            if rows is None:
                raise MissingFact("缺少敌方精灵状态或阵营印记快照")
            total = sum(e.layers for e in rows if not self.subject or e.effect_id == self.subject)
            return total if self.per_unit else int(total > 0)
        if facts is None:
            raise MissingFact("缺少本次行动的条件快照")
        if self.kind == "weather":
            if facts.weather is None or len(facts.weather) > 1:
                raise MissingFact("当前天气未知或冲突")
            return int(self.subject in facts.weather)
        if self.kind in ("first", "last"):
            if facts.order is None:
                raise MissingFact("实际攻击先后未知")
            return int(self.kind == facts.order)
        if self.percent is not None:
            hp = (
                facts.opponent_hp_percent
                if self.kind == "opponent_hp_below"
                else facts.actor_hp_percent
            )
            if hp is None:
                raise MissingFact("行动前生命百分比未知")
            return int(hp > self.percent if self.kind == "actor_hp_above" else hp < self.percent)
        if self.kind in ("actor_hp_missing_steps", "opponent_hp_missing_steps"):
            hp = (
                facts.actor_hp_percent
                if self.kind.startswith("actor")
                else facts.opponent_hp_percent
            )
            if hp is None:
                raise MissingFact("行动前生命百分比未知")
            return max(0, int((100 - hp) // self.amount))
        value, label = {
            "opponent_switched": (facts.opponent_switched, "敌方本回合换宠"),
            "previous_status": (facts.previous_status, "上回合使用状态技能"),
            "previous_response": (facts.previous_response, "上回合应对成功"),
            "debuff": (facts.debuff_layers, "自身减益层数"),
            "defeated_opponents": (facts.defeated_opponents, "敌方力竭数"),
        }[self.kind]
        if value is None:
            raise MissingFact(f"{label}未确认")
        return int(value) if self.per_unit else int(bool(value))
