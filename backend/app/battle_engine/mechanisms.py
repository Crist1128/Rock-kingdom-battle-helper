"""机制只给出待结算的变化。不能写数据库、提交事件或改变传入的上下文。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from app.battle_engine.conditions import Condition, MissingFact
from app.battle_engine.counters import CountGate
from app.battle_engine.entry_history import EntryReward
from app.battle_engine.passive_stats import PassiveStatRule
from app.battle_engine.profile_rules import PHASES, ProfileStage, ProfileUnit, ProfileValue
from app.battle_engine.rule_facts import Metric, ReactionKind, metric_value
from app.battle_engine.schema import Frozen, Key, Phase, Slot, Target, Use
from app.battle_engine.trait_attack import AttackRule
from app.battle_engine.weather_rules import WEATHER_IDS


@dataclass(frozen=True)
class Change:
    """数值保留单位，统一交给后续写入层处理持续时间、上限与冲突。"""

    field: str
    value: int
    unit: str
    related_slots: tuple[str, str] | None = None


class NotTriggered(Exception):
    """条件已确认不成立，无需提出变化。"""


def _factor(condition: Condition | None, use: Use) -> int:
    factor = condition.factor(use) if condition else 1
    if not factor:
        raise NotTriggered("本次使用条件不满足")
    return factor


class Mechanism(Frozen, ABC):
    requires: CountGate | None = None
    response: Literal["attack", "defense", "status"] | None = None
    operation: ClassVar[str]
    revision: ClassVar[int] = 1
    targets: ClassVar[tuple[Target, ...]]
    phases: ClassVar[tuple[Phase, ...]] = ("after_use",)

    @abstractmethod
    def propose(self, use: Use, slot: Slot | None) -> Change: ...

    def effect_ids(self) -> tuple[str, ...]:
        return ()

    def skill_ids(self) -> tuple[str, ...]:
        return ()

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return tuple((eid, "elf") for eid in self.effect_ids())

    def growth(self) -> tuple[str, str, int] | None:
        return None


class ProfileEffect(Mechanism):
    """只读取当前入场确认的选项。光环不写永久层，双方行动监听真实事件去重。"""

    operation = "profile_effect"
    targets = ("actor", "opponent", "actor_side", "opponent_side")
    phases = ("entry", "on_use", "turn_end", "reaction")
    trait_id: Key
    stage: ProfileStage
    field: Key
    unit: ProfileUnit
    values: dict[Key, Annotated[int, Field(strict=True)]]
    options: tuple[Key, ...]
    unresolved: tuple[Key, ...] = ()
    source_digest: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_values(self) -> Self:
        if (not self.values or not self.options or len(set(self.options)) != len(self.options)
                or set(self.values) - set(self.options)
                or set(self.unresolved) - set(self.options)):
            raise ValueError("特性选择值必须属于明确且唯一的选项集合")
        return self

    def validate_binding(self, target: str, phase: str) -> None:
        if phase != PHASES[self.stage] or self.requires or self.response:
            raise ValueError("特性选择表时点或附加条件不符")
        for value in self.values.values():
            ProfileValue(stage=self.stage, target=target, field=self.field,
                         value=value, unit=self.unit)

    def effect_ids(self) -> tuple[str, ...]:
        return (self.field,) if self.unit == "requested_layers" else ()

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return tuple((eid, "side" if eid == "effect_starfall_mark" else "elf")
                     for eid in self.effect_ids())

    def propose(self, use: Use, slot: Slot | None) -> Change:
        fact = use.trait_profile
        if fact is None or fact.trait_id != self.trait_id:
            raise MissingFact("缺少当前入场的特性选项，随机结果由玩家确认")
        if not fact.active:
            raise NotTriggered("来源已离场或失效")
        entry = use.conditions.entry if use.conditions else None
        if entry is None or entry.entry_event_id != fact.entry_event_id:
            raise MissingFact("选择结果不属于当前有效入场，返场后需重新确认")
        if fact.value not in self.options or fact.value in self.unresolved:
            raise MissingFact("特性选项未知或该随机结果仍待人工确认")
        if self.stage == "action_finished":
            event = use.reaction
            if event is None:
                raise MissingFact("缺少实际行动结束事件")
            if event.kind != "action_finished":
                raise NotTriggered("非双方行动结束事件，不重复监听自身行动事件")
            if event.subject_id is None:
                raise MissingFact("双方行动结束监听需要明确实际行动者")
        if fact.value not in self.values:
            raise NotTriggered("本选项不产生此项效果")
        return Change(self.field, self.values[fact.value], self.unit)


class WeatherElement(Mechanism):
    """先解析实际系别，攻防倍率必须由调用方按此系别重新冻结。"""

    operation = "weather_element"
    targets = ("source_slot",)
    phases = ("on_use",)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        from app.battle_engine.weather_rules import weather_element

        weather = use.conditions.weather if use.conditions else None
        return Change("element:" + weather_element(weather), 1, "current_element")


class SuccessorBenefit(Mechanism):
    """离场时为同侧下一只替补保留一次收益，属性增益与免疫分别声明期限。"""

    operation = "successor_benefit"
    targets = ("actor_side",)
    phases = ("exit",)
    immunity: Key
    heal_percent: int = Field(default=0, strict=True, ge=0, le=100)
    stat: Literal["dual_attack", "dual_defense"] | None = None
    stat_percent: int = Field(default=0, strict=True, ge=0, le=9999)

    @model_validator(mode="after")
    def validate_benefit(self) -> Self:
        if bool(self.stat) != bool(self.stat_percent):
            raise ValueError("下一只入场属性须同时声明属性和正增量")
        if bool(self.heal_percent) == bool(self.stat):
            raise ValueError("下一只入场收益应声明治疗或属性增益其中一项")
        return self

    def effect_ids(self) -> tuple[str, ...]:
        return (self.immunity,)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.history:
            raise MissingFact("下一只入场收益需要实际离场回合")
        return Change("successor", 1, "queue_next_entry_benefit")


class ResponseEvolution(Mechanism):
    """按本次成功出招类别累计应对，整局保留，达标请求非入场变身与回满。"""

    operation = "response_evolution"
    targets = ("actor",)
    category: Literal["attack", "defense", "status"]
    threshold: int = Field(strict=True, gt=0, le=99)
    target_form: Key
    target_forms: dict[Key, Key] = Field(
        default_factory=dict, description="按原形态绑定版本化变身目标，不能运行时按名字猜测"
    )

    def propose(self, use: Use, slot: Slot | None) -> Change:
        state = use.response_progress
        if state is None:
            raise MissingFact("需要原精灵原特性的整局应对进度，不能默认零次")
        if state.transformed:
            raise NotTriggered("本局该特性已经变身，不重复恢复资源")
        if state.count >= self.threshold:
            raise MissingFact("历史已经达标但缺少变身确认，不能再次发放恢复")
        if use.skill_completion != "completed":
            raise MissingFact("需要确认整次技能成功完成")
        if use.response is None:
            raise MissingFact("本次技能是否成功应对尚未确认")
        if use.response == "failed":
            raise NotTriggered("本次没有成功应对")
        actual = use.conditions.skill_category if use.conditions else None
        if actual is None:
            raise MissingFact("本次出招类别未知，不能用被应对类别代替")
        if actual not in (("physical", "magic") if self.category == "attack"
                          else (self.category,)):
            raise NotTriggered("本次出招类别不符合该特性计数")
        if not use.history:
            raise MissingFact("需要本次应对的实际回合")
        total = state.count + 1
        if total < self.threshold:
            return Change("response_count", total, "persistent_response_progress")
        alive = use.conditions.actor_alive_after_use
        if alive is None:
            raise MissingFact("需要确认应对后仍然存活")
        if not alive:
            raise NotTriggered("精灵已力竭，不请求变身及资源恢复")
        target = self.target_forms.get(use.form_id)
        if target is None:
            raise MissingFact("缺少当前原形态的版本化变身目标，不能猜测黑白棋或首领分支")
        return Change("form:" + target, total, "request_response_evolution")


class StagedEffectPower(Mechanism):
    """先确认实际新增状态，再决定本次威力。失败结果不会冒充未知或已有层数。"""

    operation = "staged_effect_power"
    targets = ("actor", "source_slot")
    phases = ("on_use",)
    part: Literal["effect", "power"]
    effect_id: Key
    layers: int = Field(strict=True, gt=0, le=99)
    power: int | None = Field(default=None, strict=True, gt=0, le=9999)

    @model_validator(mode="after")
    def validate_part(self) -> Self:
        if (self.part == "power") != (self.power is not None):
            raise ValueError("仅本次威力分支需要提供威力增量")
        return self

    def effect_ids(self) -> tuple[str, ...]:
        return (self.effect_id,)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion == "interrupted":
            raise NotTriggered("技能已打断，不再请求新的伤害前效果")
        if not use.history:
            raise MissingFact("伤害前施加需要本次实际回合")
        result = next((r for r in use.pre_damage_effects if r.effect_id == self.effect_id), None)
        if result is None:
            if self.part == "effect":
                return Change(self.effect_id, self.layers, "request_before_damage_layers")
            raise MissingFact("等待本次伤害前实际新增状态，零层也需明确确认")
        if result.requested_layers != self.layers:
            raise MissingFact("实际施加结果与本版请求层数不符")
        if self.part == "effect":
            raise NotTriggered("伤害前施加已确认，不重复请求")
        if not result.added_layers:
            raise NotTriggered("本次没有实际新增状态，不增加威力")
        return Change("power", self.power, "current_add")


class CuteRecovery(Mechanism):
    """双方各自仅在本次实际新增萌化后请求治疗，不以另一方结果代替。"""

    operation = "cute_recovery"
    targets = ("actor", "opponent")
    percent: int = Field(strict=True, gt=0, le=100)
    recipient: Literal["actor", "opponent"]

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return (("effect_cute_regression", "elf"),)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("需要确认本次技能完成与萌化结果")
        if not use.confirmed_effects:
            raise MissingFact("缺少本次实际萌化结果，不能提前治疗")
        target_id = use.actor_id if self.recipient == "actor" else use.opponent_id
        if not target_id:
            raise MissingFact("本次萌化的实际目标未确认")
        if not any(f.subject == "effect_cute_regression" and f.target_id == target_id
                   and f.actor_id == use.actor_id and f.amount > 0
                   for f in use.confirmed_effects):
            raise NotTriggered("本次该目标未新增萌化，不治疗")
        return Change("hp", self.percent, "requested_max_hp_percent")


class HistoryLayers(Mechanism):
    """按原精灵原技能的行动前使用历史求层数，当前使用不提前计入。"""

    operation = "history_layers"
    targets = ("opponent_side",)
    effect_id: Key
    base: int = Field(strict=True, ge=1)
    per_use: int = Field(strict=True, ge=1)

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return ((self.effect_id, "side"),)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed" or slot is None:
            raise MissingFact("需要本技能成功完成的事实")
        count = CountGate(metric="uses", subject=slot.skill_id, scope="battle", minimum=1).read(use)
        if count is None:
            raise MissingFact("原精灵原技能使用历史不完整")
        if any(f.kind == "skill_used" and f.event_id == use.action_id
               for f in use.history.facts):
            raise MissingFact("行动前历史包含本次使用，需分离后再计算成长")
        return Change(self.effect_id, self.base + self.per_use * count, "requested_layers")


class HealthEnergyPayment(Mechanism):
    """声明生命代付比例，是否可选和执行支付由独立冻结报价流程处理。"""

    operation = "health_energy_payment"
    targets = ("actor",)
    phases = ("on_use",)
    percent_per_energy: int = Field(strict=True, gt=0, le=100)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("hp", self.percent_per_energy, "health_percent_per_missing_energy")


class ReplaceRespondedSkill(Mechanism):
    """替换已确认应对的那一槽，不能靠技能名称定位或替换所有同名槽。"""

    operation = "replace_responded_skill"
    targets = ("opponent",)
    replacement_skill_id: Key
    response: Literal["status"] = "status"

    def skill_ids(self) -> tuple[str, ...]:
        return (self.replacement_skill_id,)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("需确认本次应对技能完成后才替换敌方技能")
        action = use.opponent_action
        if not action or not action.confirmed or not action.slot_id:
            raise MissingFact("缺少被应对技能的已确认身份与槽位")
        if action.category != "status" or action.is_charge:
            raise NotTriggered("被应对目标不是状态技能")
        return Change(self.replacement_skill_id, 1, "replace_responded_skill",
                      (action.slot_id, action.skill_id))


class OverhealLayers(Mechanism):
    """按本次真实新增的累计溢出门槛发放，不能把旧门槛再次领取。"""

    operation = "overheal_layers"
    targets = ("opponent",)
    phases = ("reaction",)
    effect_id: Key
    threshold_percent: int = Field(strict=True, gt=0, le=100)
    layers_per_step: int = Field(strict=True, gt=0)

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return ((self.effect_id, "elf"),)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        from app.battle_engine.lifecycle import overheal_steps

        event = use.reaction
        if not event or event.kind != "hp_recovered" or event.subject != "actor":
            raise NotTriggered("不是自身实际治疗事件")
        if any(n is None for n in (event.overheal, event.overheal_before, event.maximum_hp)):
            raise MissingFact("缺少实际溢出量、此前累计溢出或冻结最大生命")
        steps = overheal_steps(event.overheal_before, event.overheal, event.maximum_hp,
                               percent=self.threshold_percent)
        if not steps:
            raise NotTriggered("本次溢出没有跨过新门槛")
        return Change(self.effect_id, steps * self.layers_per_step, "requested_layers")


class HealInversion(Mechanism):
    """登记本回合治疗替换，含溢出的原始治疗请求交给纯结算函数。"""

    operation = "heal_inversion"
    targets = ("opponent",)
    multiplier: int = Field(strict=True, ge=1)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("需确认技能成功后才能拦截后续治疗")
        if not use.history:
            raise MissingFact("缺少当前回合，不能确定治疗替换有效期")
        return Change("hp", self.multiplier, "invert_healing_this_turn")


class NonlethalPayment(Mechanism):
    """由技能显式声明代付不足时不自杀，其他生命代付仍按通常死亡处理。"""

    operation = "nonlethal_payment"
    targets = ("source_slot",)
    phases = ("on_use",)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("hp", 1, "health_payment_failure_guard")


class RandomStatAllocation(Mechanism):
    """请求玩家确认属性层分配，不代抽，也不提前消费累计次数。"""

    operation = "random_stat_allocation"
    targets = ("actor", "opponent")
    requires: None = None
    response: None = None
    polarity: Literal["buff", "debuff"]
    permanent: bool = Field(strict=True)
    layers: int = Field(strict=True, gt=0)
    per_choice: bool = Field(default=False, strict=True)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("需确认整次技能完成后才能录入随机属性")
        count = metric_value(use, "choice_uses_since_skill_use") if self.per_choice else 1
        lifetime = "permanent" if self.permanent else "until_exit"
        return Change(self.polarity, self.layers * count, "request_random_stats_" + lifetime)


class SurvivingPayment(NonlethalPayment):
    """最新实测口径，生命代付最多扣到 1，低血量仍允许释放。"""

    revision = 2

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("hp", 1, "health_payment_keep_one")


class ObservedLowHealthPayment(SurvivingPayment):
    """记录低于 10% 不扣血现象，临界点与额外加费的消费边界仍待实测。"""

    revision = 3

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("hp", 10, "health_payment_low_hp_observation")


class ConfirmedLowHealthPayment(ObservedLowHealthPayment):
    """确认恰好 10% 免扣，低血额外加费恢复普通代付校验。"""

    revision = 4

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("hp", 10, "health_payment_low_hp_confirmed")


class RandomSkillOffer(Mechanism):
    """每回合向玩家请求随机结果，预演自身从不生成随机技能。"""

    operation = "random_skill_offer"
    targets = ("source_slot",)
    phases = ("turn_start",)
    pool: Literal["other_allies", "opponents", "not_carried"]
    discount: int = Field(default=0, strict=True, ge=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.history:
            raise MissingFact("缺少本回合信息，无法确认随机结果的有效期")
        return Change(self.pool, self.discount, "request_random_skill_this_turn")


class ShuffleSlots(Mechanism):
    """回合开始只请求局内观察到的排列，不在预演时自行洗牌。"""

    operation = "shuffle_slots"
    targets = ("actor",)
    phases = ("turn_start",)
    requires: None = None
    response: None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.history or len(use.slots) != 4 or any(not s.confirmed for s in use.slots):
            raise MissingFact("洗牌需要明确的实际回合和完整已确认四槽")
        return Change("slots", 1, "request_observed_permutation")


class ExchangeLoadouts(Mechanism):
    """成功使用后请求双边四槽交换，敌方未知技能不能用热门参考填充。"""

    operation = "exchange_loadouts"
    targets = ("opponent",)
    requires: None = None
    response: None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("技能尚未成功完成，不能交换携带技能")
        if not use.history or len(use.slots) != 4 or any(not s.confirmed for s in use.slots):
            raise MissingFact("技能交换需要明确的实际回合和完整已确认己方四槽")
        return Change("slots", 4, "request_observed_loadout_exchange")


class ResponseDedication(Mechanism):
    operation = "response_dedication"
    targets = ("actor_side",)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.response is None:
            raise MissingFact("缺少应对结果")
        if use.response == "defense":
            return Change(
                "dedication:power,hits,poison,energy,lifesteal", 1, "requested_dedication_layers"
            )
        return Change("dedication", 2, "manual_allocation")


class AdjacentPower(Mechanism):
    operation = "adjacent_power"
    targets = ("source_slot",)
    phases = ("on_use",)
    mode: Literal["sum_third", "difference_quarter"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        from app.battle_engine.tactical import adjacent_power

        if len(use.slots) != 4 or slot is None:
            raise MissingFact("四槽位置不完整")
        index = use.slots.index(slot)
        neighbors = [use.slots[(index + i) % 4] for i in (-1, 1)]
        if any(not s.confirmed or s.power is None for s in neighbors):
            raise MissingFact("两侧技能威力未确认")
        diff = self.mode == "difference_quarter"
        value = adjacent_power(neighbors[0].power, neighbors[1].power, difference=diff)
        return Change(
            "power",
            value,
            "current_add" if diff else "current_set",
            (neighbors[0].slot_id, neighbors[1].slot_id),
        )


class AdjacentGrowth(Mechanism):
    """强化四槽中左右相邻的原技能，归属不随之后的借用或换槽转移。"""

    operation = "adjacent_growth"
    targets = ("source_slot",)
    field: Literal["power", "energy"]
    amount: int = Field(strict=True, gt=0)
    against: Literal["attack", "defense", "status"] | None = None
    alternate: int | None = Field(default=None, strict=True, gt=0)

    @model_validator(mode="after")
    def paired_alternate(self) -> Self:
        if (self.against is None) != (self.alternate is None):
            raise ValueError("应对替代值与应对类别须同时提供")
        return self

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if len(use.slots) != 4 or slot is None:
            raise MissingFact("四槽位置不完整")
        if use.skill_completion not in ("completed",):
            raise MissingFact("需要确认技能成功完成")
        index = use.slots.index(slot)
        neighbors = tuple(use.slots[(index + offset) % 4] for offset in (-1, 1))
        if any(not item.confirmed for item in neighbors):
            raise MissingFact("两侧技能身份尚未确认")
        amount = self.amount
        if self.against:
            if use.response is None:
                raise MissingFact("应对结果未知，无法确定永久强化数值")
            if use.response == self.against:
                amount = self.alternate
        unit = "permanent_reduce" if self.field == "energy" else "permanent_add"
        return Change(self.field, amount, unit, tuple(s.slot_id for s in neighbors))


class MilestoneGrowth(Mechanism):
    """累计达标只领取一次，读取更新后的历史，不提前倒灌当前技能。"""

    operation = "milestone_growth"
    targets = ("source_slot",)
    phases = ("reaction",)
    requires: None = None
    response: None = None
    metric: Metric
    threshold: int = Field(strict=True, gt=0)
    field: Literal["power", "energy", "hits"]
    amount: int = Field(strict=True, gt=0)

    def growth(self) -> tuple[str, str, int]:
        return self.field, "reduce" if self.field == "energy" else "add", self.amount

    def propose(self, use: Use, slot: Slot | None) -> Change:
        event = use.reaction
        if event is None:
            raise MissingFact("缺少累计历史更新事件")
        if event.kind != "history_updated" or event.subject != "actor":
            raise NotTriggered("不是本精灵累计历史更新")
        if metric_value(use, self.metric) < self.threshold:
            raise NotTriggered("累计历史尚未达到门槛")
        return Change(self.field, self.amount,
                      "permanent_reduce" if self.field == "energy" else "permanent_add")


class LethalTrait(Mechanism):
    """致命保护的只读提案，萌化成功与伤害来源必须由结算事实确认。"""

    operation = "lethal_trait"
    phases = ("incoming_attack",)
    targets = ("actor", "opponent")
    part: Literal["cocoon_gain", "cocoon_protect", "phoenix_protect", "phoenix_burn"]
    max_uses: int = Field(strict=True, gt=0, le=99, description="每只精灵本局最多触发次数")
    burn_layers: int | None = Field(
        default=None, strict=True, gt=0, le=99, description="不死鸟实际保护后请求施加的灼烧层数",
    )

    @model_validator(mode="after")
    def validate_burn_parameter(self) -> Self:
        if (self.part == "phoenix_burn") != (self.burn_layers is not None):
            raise ValueError("仅不死鸟灼烧分支必须声明灼烧层数")
        return self

    def effect_ids(self) -> tuple[str, ...]:
        if self.part == "cocoon_gain":
            return ("effect_cute_regression",)
        return ("effect_burn",) if self.part == "phoenix_burn" else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        fact = use.lethal_damage
        if fact is None:
            raise MissingFact("缺少本段受伤前生命、伤害来源与整局保命次数")
        if fact.damage < fact.hp_before:
            raise NotTriggered("本段不是致命伤害")
        if fact.uses is None:
            raise MissingFact("本局特性已触发次数未确认")
        cocoon = self.part.startswith("cocoon_")
        if fact.uses >= self.max_uses:
            raise NotTriggered("本局特性触发次数已用完")
        if cocoon:
            if self.part == "cocoon_gain":
                if fact.cute_added is not None:
                    raise NotTriggered("本次新增萌化结果已经确认，不重复施加")
                if fact.cute_capacity is None:
                    raise MissingFact("当前进化阶段可获得的萌化层数未确认")
                if not fact.cute_capacity:
                    raise NotTriggered("已达最初形态，无法新增萌化")
                return Change("effect_cute_regression", 1, "requested_lethal_cute")
            if fact.cute_added is None:
                if fact.cute_capacity == 0:
                    raise NotTriggered("已达最初形态，无法新增萌化或保护")
                raise MissingFact("只有本次实际新增萌化才能免疫致命伤害")
            if not fact.cute_added:
                raise NotTriggered("本次没有新增萌化，不触发化茧保护或消耗次数")
            return Change("hp", fact.hp_before, "immune_damage_consume_trait_use")
        if fact.source == "unknown":
            raise MissingFact("不死鸟需要确认是否直接技能伤害")
        if fact.source != "direct_skill":
            raise NotTriggered("不死鸟不响应间接伤害")
        if self.part == "phoenix_burn":
            return Change("effect_burn", self.burn_layers, "requested_layers")
        return Change("hp", 1, "survive_once_consume_trait_use")


class PrioritizedLethalTrait(LethalTrait):
    """第二版遵守血气优先，第一版保留用于历史候选重放。"""

    revision = 2

    def propose(self, use: Use, slot: Slot | None) -> Change:
        fact = use.lethal_damage
        if fact is not None and fact.damage >= fact.hp_before:
            if fact.blood_guard_active is None:
                raise MissingFact("血气是否生效尚未确认，不能预支特性保护或副作用")
            if fact.blood_guard_active:
                raise NotTriggered("血气优先保留 1 生命，不触发或消耗特性")
        return super().propose(use, slot)


class AppliedStatus(Mechanism):
    """按本次确实施加的记录触发。免疫或已达上限时不授予奖励。"""

    operation = "applied_status"
    phases = ("after_effect",)
    targets = ("opponent",)
    status: Literal["effect_poison", "effect_freeze"]
    reward: Literal[
        "effect_freeze",
        "effect_physical_attack_down_layered",
        "effect_speed_down_layered",
        "effect_energy_cost_up_layered",
    ]
    layers: int = Field(strict=True, gt=0)

    def effect_ids(self) -> tuple[str, ...]:
        return self.status, self.reward

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.confirmed_effects:
            raise MissingFact("本次是否确实新增状态尚未确认")
        events = {
            e.event_id
            for e in use.confirmed_effects
            if e.kind == "effect_added"
            and e.subject == self.status
            and e.actor_id == use.actor_id
            and e.target_id == use.opponent_id
            and e.amount > 0
        }
        if not events:
            raise NotTriggered("未对当前敌人新增对应异常")
        return Change(self.reward, self.layers * len(events), "requested_layers")


class DefeatPoisonMark(Mechanism):
    """击败目标后，把击败结算时确认的每层中毒转换为一层毒印记。"""

    operation = "defeat_poison_mark"
    targets = ("opponent_side",)
    phases = ("after_use",)
    effect_id: Literal["effect_poison_mark"] = "effect_poison_mark"

    def effect_ids(self) -> tuple[str, ...]:
        return (self.effect_id, "effect_poison")

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("需要确认感染病技能完整成功")
        if use.conditions is None or use.conditions.opponent_defeated is None:
            raise MissingFact("需要确认本次是否击败敌方精灵")
        if not use.conditions.opponent_defeated:
            raise NotTriggered("本次没有击败敌方精灵")
        layers = metric_value(use, "opponent_poison_after_damage")
        if layers <= 0:
            raise NotTriggered("击败结算时敌方没有中毒层数")
        return Change(self.effect_id, layers, "request_convert_poison_layers_to_mark")


class GroupChange(Mechanism):
    """仅作用于可转移或清除的普通增减益。限定层数时不得猜选哪一层。"""

    operation = "group_change"
    phases = ("on_use", "after_use", "entry", "exit", "opponent_exit", "turn_end")
    targets = ("actor", "opponent", "actor_side", "opponent_side")
    group: Literal[
        "positive", "negative", "elf_negative", "ordinary_modifiers", "stat_buffs", "marks", "cute"
    ]
    mode: Literal[
        "double",
        "exchange",
        "pass_to_next",
        "copy",
        "reverse",
        "transfer",
        "steal_layers",
        "remove_layers",
        "remove_kind",
        "to_poison",
        "to_starfall",
        "add_each",
        "dispel_or_steal",
        "redirect",
    ]
    amount: int = Field(default=1, strict=True, gt=0)
    when: Condition | None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        mode = self.mode
        if mode == "dispel_or_steal":
            if use.response is None:
                raise MissingFact("缺少应对结果")
            mode = "steal_all" if use.response == "status" else "dispel_all"
        return Change(self.group, self.amount, "request_" + mode)


class TeamResource(Mechanism):
    """对队伍范围请求资源变化，入场者和后备目标由队列在执行时解析。"""

    operation = "team_resource"
    targets = ("actor_side", "opponent_side")
    group: Literal["bench", "team", "next_entry"]
    amount: int = Field(strict=True)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("energy", self.amount, "requested_" + self.group + "_delta")


class MarkHealing(Mechanism):
    operation = "mark_healing"
    targets = ("actor",)
    phases = ("after_dispel",)
    percent: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.dispelled_opponent_marks is None:
            raise MissingFact("缺少实际驱散印记层数")
        return Change("hp", self.percent * use.dispelled_opponent_marks, "requested_max_hp_percent")


class TimedSkillCost(Mechanism):
    """按攻击类别或敌方本回合技能选择费用修正范围。"""

    operation = "timed_cost"
    targets = ("opponent",)
    group: Literal["attacks", "used", "except_used", "all"]
    amount: int = Field(strict=True, gt=0)
    turns: int = Field(strict=True, gt=0)
    all_on_defense: bool = False

    def propose(self, use: Use, slot: Slot | None) -> Change:
        key = self.group
        if self.all_on_defense:
            if use.response is None:
                raise MissingFact("应对结果未知，无法确定技能加费范围")
            if use.response == "defense":
                key = "all"
        if key in ("used", "except_used"):
            if not use.opponent_action or not use.opponent_action.confirmed:
                raise MissingFact("敌方本回合使用的技能未确认")
            key += ":" + use.opponent_action.skill_id
        return Change(key, self.amount, f"cost_add_for_{self.turns}_turns")


class StatusTimedCost(TimedSkillCost):
    """状态技能成功使用后触发攻击加费，复用普通限时加费的结果格式。"""

    operation = "status_timed_cost"
    requires: None = None
    response: None = None
    group: Literal["attacks"] = "attacks"
    all_on_defense: Literal[False] = False

    def propose(self, use: Use, slot: Slot | None) -> Change:
        category = use.conditions.skill_category if use.conditions else None
        if category is None:
            raise MissingFact("本次实际技能类别未知，不能将防御视为状态技能")
        if category != "status":
            raise NotTriggered("本次使用的不是状态技能")
        if use.skill_completion != "completed":
            raise MissingFact("状态技能尚未成功完成")
        return super().propose(use, slot)


class RespondedSkillCost(Mechanism):
    """只修正已确认被应对的那一招，目标离场或同宠返场清除。"""

    operation = "responded_skill_cost"
    targets = ("opponent",)
    response: Literal["attack"] = "attack"
    amount: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        action = use.opponent_action
        if action is None or not action.confirmed:
            raise MissingFact("被应对技能身份尚未确认")
        return Change(action.skill_id, self.amount, "skill_cost_add_until_switch")


class SkillMorph(Mechanism):
    """使用后自动巧变，未知结果由局内信息确认，不能自行随机填充。"""

    operation = "skill_morph"
    targets = ("source_slot",)
    requires: None = None
    response: None = None
    pool: Literal["magic", "wing_defense"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion != "completed":
            raise MissingFact("技能完成情况未确认，不提前巧变")
        return Change(self.pool, 1, "request_random_skill_morph")


class SkillGrant(Mechanism):
    """声明技能追加规则，由共用解析器定位实际技能及外部授予来源。"""

    operation = "skill_grant"
    targets = ("actor",)
    phases = ("on_use",)
    requires: None = None
    response: None = None
    kind: Literal["field_morph", "sound_morph", "bug_song_morph",
                  "wing_drain_choice", "focus_steal_choice"]
    skill_ids_filter: tuple[Key, ...] = ()
    replacement_id: Key | None = None
    cost_add: int = Field(default=1, strict=True, ge=0)
    lifesteal_percent: int = Field(default=100, strict=True, ge=0)
    steal_amount: int = Field(default=3, strict=True, gt=0)

    @model_validator(mode="after")
    def validate_pool(self) -> Self:
        if (bool(self.skill_ids_filter) != (self.kind == "sound_morph")
                or bool(self.replacement_id) != (self.kind == "bug_song_morph")
                or len(set(self.skill_ids_filter)) != len(self.skill_ids_filter)):
            raise ValueError("定向技能授予必须声明唯一的技能范围")
        return self

    def skill_ids(self) -> tuple[str, ...]:
        return self.skill_ids_filter + ((self.replacement_id,) if self.replacement_id else ())

    def propose(self, use: Use, slot: Slot | None) -> Change:
        raise MissingFact("技能授予须由共用解析器按当前实际技能与来源展开")


class MirrorBuff(Mechanism):
    """仅镜像对手实际新增的普通增益，不复制特性保护层或复制派生事件。"""

    operation = "mirror_buff"
    targets = ("actor",)
    phases = ("reaction",)
    requires: None = None
    response: None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        event = use.reaction
        if not event or event.kind != "ordinary_buff_gained" or event.subject != "opponent":
            raise NotTriggered("不是敌方普通增益新增事件")
        fact = use.buff_gain
        if not fact:
            raise MissingFact("需确认敌方实际新增增益、层数、期限和复制来源")
        if fact.category != "ordinary_buff" or fact.mirrored or not fact.layers:
            raise NotTriggered("不复制保护增益、非增益、零新增量或镜像派生事件")
        return Change(fact.effect_id, fact.layers, "requested_mirror_layers")


class EntryCopySkill(Mechanism):
    """只填确认空槽。最近技能必须来自有效敌方实际使用事件。"""

    operation = "entry_copy_skill"
    targets = ("actor",)
    phases = ("entry",)
    requires: None = None
    response: None = None
    discount: int = Field(default=2, strict=True, ge=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.entry_skill_copy:
            raise MissingFact("缺少明确空槽或敌方最近实际技能，不用热门参考补空")
        if not use.entry_skill_copy.empty_slot_ids:
            raise NotTriggered("四槽均已携带技能，无需复制")
        return Change(use.entry_skill_copy.last_skill_id, self.discount, "fill_empty_skill_slots")


class AttackTarget(Mechanism):
    """灾厄在应对状态成功后改变受击对象，不借用另一对象的防御上下文。"""

    operation = "attack_target"
    targets = ("actor",)
    phases = ("on_use",)
    requires: None = None
    response: None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.response is None:
            raise MissingFact("应对结果未知，无法确定实际受击对象")
        if use.response == "status" and not use.opponent_id:
            raise MissingFact("缺少实际敌方受击对象")
        return Change("opponent" if use.response == "status" else "actor", 1, "attack_target")


class CuteGrowth(Mechanism):
    """先申请萌化，永久普通增益仅依据本次实际新增的萌化发放。"""

    operation = "cute_growth"
    targets = ("actor",)
    field: Literal["speed", "cost", "power"]
    layers: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.confirmed_effects:
            raise MissingFact("需要本次实际新增萌化")
        if not any(
            e.kind == "effect_added"
            and e.subject == "effect_cute_regression"
            and e.actor_id == use.actor_id
            and e.target_id == use.actor_id
            and e.amount > 0
            for e in use.confirmed_effects
        ):
            raise NotTriggered("本次未新增萌化")
        return Change("effect_skill_permanent_" + self.field, self.layers, "requested_layers")


class FieldPolicy(Mechanism):
    """在结算或入场时登记一次，场地取并集，增减次数取和。"""

    operation = "field_policy"
    targets = ("actor", "field")
    phases = ("entry", "turn_end")
    field: Literal[
        "burn_growth", "burn_to_poison", "end_repeats", "poison_repeats", "burst_turns", "lifesteal"
    ]
    value: int = Field(strict=True)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        unit = "enable" if self.field.startswith("burn_") else "add"
        return Change(self.field, self.value, unit)


class EtchPoison(Mechanism):
    operation = "etch_poison"
    targets = ("opponent_side",)
    phases = ("turn_end",)

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return (("effect_poison", "elf"), ("effect_poison_mark", "side"))

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.opponent_id or use.opponent_effects is None:
            raise MissingFact("缺少结算后中毒层数")
        pairs = sum(e.layers for e in use.opponent_effects if e.effect_id == "effect_poison") // 2
        if not pairs:
            raise NotTriggered("中毒不足两层")
        return Change("effect_poison_mark", pairs, "convert_poison_pairs")


class FormationModifier(Mechanism):
    """入场携带与出招费用分别取自两份快照。"""

    operation = "formation_modifier"
    targets = ("actor", "opponent", "opponent_side", "source_slot")
    phases = ("on_use", "after_use")
    mode: Literal[
        "ice",
        "water",
        "poison",
        "drill",
        "diversity",
        "sweep",
        "discount",
        "surcharge",
        "mist",
        "drink",
        "enemy_energy",
        "mark_count",
    ]
    amount: int = Field(default=1, strict=True, gt=0)

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        if self.mode == "mark_count":
            return (("effect_starfall_mark", "side"),)
        if self.mode == "drink":
            return (("effect_dual_attack_up_layered", "elf"),)
        return (("effect_poison", "elf"),) if self.mode == "poison" else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        from app.battle_engine.tactical import entry_count

        facts = use.conditions
        if self.mode == "enemy_energy":
            if use.opponent_energy is None:
                raise MissingFact("敌方能量未知")
            return Change("power", -use.opponent_energy * self.amount, "current_percent_add")
        if not facts:
            raise MissingFact("缺少出招快照")
        if self.mode in ("ice", "water", "poison"):
            count = entry_count(facts.entry_skill_elements, self.mode)
            if count is None:
                raise MissingFact("入场四槽未确认")
            if not count:
                raise NotTriggered("入场未携带指定系别")
            if self.mode == "water":
                return Change("energy", -count * self.amount, "current_cost_add")
            if self.mode == "poison":
                return Change("effect_poison", count * self.amount, "requested_layers")
            _factor(Condition(kind="attack_skill"), use)
            return Change("power", count * self.amount, "current_percent_add")
        if self.mode == "diversity":
            _factor(Condition(kind="attack_skill"), use)
            if not facts.opponent_skill_elements:
                raise MissingFact("对手四槽系别未知")
            return Change(
                "power", len(set(facts.opponent_skill_elements)) * self.amount, "current_add"
            )
        if self.mode == "mark_count":
            if facts.opponent_marks is None:
                raise MissingFact("对方印记未确认")
            return Change(
                "effect_starfall_mark",
                sum(e.layers for e in facts.opponent_marks),
                "requested_layers",
            )
        if self.mode in ("discount", "surcharge", "drink"):
            if facts.unit_energy_cost is None or facts.base_energy_cost is None:
                raise MissingFact("基础或实际单次费用未知")
            delta = facts.unit_energy_cost - facts.base_energy_cost
            count = max(0, delta if self.mode == "surcharge" else -delta)
            if self.mode == "drink":
                return Change(
                    "effect_dual_attack_up_layered", (1 + count) * self.amount, "requested_layers"
                )
            return Change("power", count * self.amount, "current_add")
        if self.mode == "drill":
            _factor(Condition(kind="attack_skill"), use)
        if not facts.opponent_skill_costs:
            raise MissingFact("缺少对方四槽费用")
        total = sum(facts.opponent_skill_costs)
        if self.mode == "mist":
            return Change("energy", total // 2, "requested_gain")
        unit = "current_set" if self.mode == "sweep" else "current_percent_add"
        return Change("power", total * self.amount, unit)


class ActionModifier(Mechanism):
    """本次行动的优先级、迅捷、威力、费用或连击，不修改技能槽。"""

    operation = "action_modifier"
    targets = ("actor", "opponent")
    phases = ("on_use",)
    field: Literal["priority", "swift", "power", "energy", "final_hits", "reduction", "speed"]
    value: int = Field(strict=True)
    when: Condition | None = None
    category: Literal["defense", "attack", "non_illusion"] | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        from app.core.element_aliases import element_type_matches

        if self.category == "attack":
            _factor(Condition(kind="attack_skill"), use)
        elif self.category == "defense":
            if not use.conditions or not use.conditions.skill_category:
                raise MissingFact("出招类别不明")
            if use.conditions.skill_category != "defense":
                raise NotTriggered("不是防御技能")
        elif self.category == "non_illusion":
            if not use.element:
                raise MissingFact("出招系别不明")
            if element_type_matches(use.element, "illusion"):
                raise NotTriggered("幻系不减费")
        unit = {
            "power": "current_percent_add",
            "energy": "current_cost_add",
            "priority": "priority_add",
            "swift": "switch_turn_available",
            "final_hits": "fixed_hit_count",
            "reduction": "damage_reduction_percent",
            "speed": "flat_speed_add",
        }[self.field]
        return Change(self.field, self.value, unit)


class ReturnToField(Mechanism):
    """返场独立排队，踏雷未确认时不猜随机结果。"""

    operation = "schedule_return"
    targets = ("actor", "opponent")
    mode: Literal["normal", "repeat", "extra_use", "inherit"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        _factor(Condition(kind="skill_completed"), use)
        if self.mode == "inherit":
            if not use.response:
                raise MissingFact("踏雷应对结果未确认")
            mode = "inherit_all" if use.response == "defense" else "manual_per_attack_slot"
        else:
            mode = self.mode
        return Change(mode, 2 if mode == "repeat" else 1, "return_at_turn_end")


class TurnReward(Mechanism):
    operation = "turn_reward"
    phases = ("turn_end",)
    targets = ("actor",)
    metric: Literal["turn_energy_spent", "turn_focus_count"]
    layers: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        count = getattr(use.conditions, self.metric, None)
        if count is None:
            raise MissingFact("本回合资源记录不完整")
        if not count:
            raise NotTriggered("本回合未达成条件")
        stat = "magic" if self.metric == "turn_energy_spent" else "physical"
        return Change(f"effect_trait_{stat}_attack", self.layers * count, "requested_layers")


class RandomDedication(Mechanism):
    operation = "random_dedication"
    phases = ("after_use", "turn_end")
    targets = ("actor_side",)
    layers: int = Field(strict=True, gt=0)
    when: Condition | None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("dedication", self.layers * _factor(self.when, use), "manual_allocation")


class SlotPower(Mechanism):
    operation = "slot_power"
    targets = ("source_slot", "actor")
    phases = ("after_use", "turn_end", "entry")
    mode: Literal["add", "multiply"]
    value: int = Field(strict=True, gt=0)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def growth(self) -> tuple[str, str, int]:
        return ("power", self.mode, self.value)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if slot is None or slot.power is None:
            raise MissingFact("来源技能槽威力未知")
        power = slot.power + self.value if self.mode == "add" else slot.power * self.value
        return Change("current_power", power, "set")


class StatBoost(Mechanism):
    operation = "permanent_stat_boost"
    targets = ("actor",)
    phases = ("after_use", "entry")
    stat: Literal["dual_attack", "dual_defense", "atk", "sp_atk", "def", "sp_def"]
    percent: int = Field(strict=True, gt=0)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        _factor(self.when, use)
        return Change(self.stat, self.percent, "permanent_percent_add")


class SkillGrowth(Mechanism):
    """只提议本次增量。持久化归属由使用者和技能定义决定，不能传给替换招式。"""

    operation = "skill_growth"
    targets = ("source_slot",)
    field: Literal["power", "hits", "energy"]
    delta: int = Field(strict=True, gt=0)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def growth(self) -> tuple[str, str, int]:
        return (self.field, "add", self.delta)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        _factor(self.when, use)
        return Change(self.field, self.delta, "permanent_add")


class PermanentDiscount(Mechanism):
    """在使用后或持有时的回合末提议减费，按顺序恢复时在零处截断。"""

    operation = "permanent_discount"
    targets = ("source_slot",)
    phases = ("after_use", "turn_end")
    amount: int = Field(strict=True, gt=0)

    def growth(self) -> tuple[str, str, int]:
        return ("energy", "reduce", self.amount)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("energy", self.amount, "permanent_reduce")


class HealthRecovery(Mechanism):
    operation = "heal_percent"
    targets = ("actor",)
    phases = ("after_use", "turn_end")
    percent: int = Field(strict=True, gt=0, le=100)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        factor = _factor(self.when, use)
        value = self.percent * factor if self.when and self.when.per_unit else self.percent
        return Change("hp", value, "requested_max_hp_percent")


class ResponseRecovery(HealthRecovery):
    """应对成功时改用另一回复比例。"""

    operation = "response_recovery"
    phases = ("after_use",)
    response: None = None
    when: None = None
    against: Literal["attack", "defense", "status"]
    response_percent: int = Field(strict=True, gt=0, le=100)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.response is None:
            raise MissingFact("应对结果未知，不能确定回复比例")
        value = self.response_percent if use.response == self.against else self.percent
        return Change("hp", value, "requested_max_hp_percent")


class CurrentAttack(Mechanism):
    """只改变本次攻击，不能回写技能槽。"""

    operation = "current_attack"
    targets = ("source_slot",)
    phases = ("on_use",)
    field: Literal["power", "hits"]
    mode: Literal["multiply", "set", "add"]
    value: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(self.field, self.value, f"current_{self.mode}")


class CurrentCost(Mechanism):
    """把本次技能的基础能耗固定为已确认的数值，不改变永久槽成长。"""

    operation = "current_cost"
    targets = ("source_slot",)
    phases = ("on_use",)
    cost: int = Field(strict=True, ge=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("energy", self.cost, "current_set")


class EntryTurnStat(Mechanism):
    """入场前若干回合的临时属性修正，不产生永久属性层。"""

    operation = "entry_turn_stat"
    targets = ("actor",)
    phases = ("on_use",)
    stat: Literal["physical_attack", "magic_attack"]
    percent: int = Field(strict=True, gt=0)
    turns: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.conditions or not use.conditions.entry:
            raise MissingFact("缺少本次入场事实")
        if not use.conditions.entry.within(self.turns):
            raise NotTriggered("已超过入场属性加成回合")
        return Change(self.stat, self.percent, "current_percent_add")


class ThreatWatch(Mechanism):
    """回合开始按确认的致命威胁发奖，哨兵本次入场只获得一份并在行动后离场。"""

    operation = "threat_watch"
    targets = ("actor",)
    phases = ("turn_start", "reaction")
    requires: None = None
    response: None = None
    field: Literal["speed", "dual_attack", "departure"]
    value: int = Field(strict=True, gt=0, le=9999)
    once_per_entry: bool = Field(default=False, strict=True)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        fact = use.threat_assessment
        if fact is None:
            raise MissingFact("敌方技能是否足以击败自己尚未由局内信息确认")
        if self.once_per_entry:
            if fact.activated_this_entry is None:
                raise MissingFact("哨兵本次入场是否已激活尚未确认")
            if self.field == "departure":
                if not fact.activated_this_entry:
                    raise NotTriggered("本次入场尚未触发哨兵")
                event = use.reaction
                if not event or event.kind != "action_finished" or event.subject != "actor":
                    raise NotTriggered("只在持有者整次行动结束后尝试离场")
                if event.subject_id != use.actor_id:
                    raise MissingFact("缺少实际行动结束者的身份")
                alive = use.conditions.actor_alive_after_use if use.conditions else None
                if alive is None:
                    raise MissingFact("行动后持有者是否存活尚未确认")
                if not alive:
                    raise NotTriggered("持有者已力竭，不再尝试离场")
                return Change("departure", 1, "request_leave")
            if fact.activated_this_entry:
                raise NotTriggered("哨兵本次入场已激活，不因留场重复增加速度")
        if fact.lethal_threat is None:
            raise MissingFact("敌方技能是否足以击败自己尚未由局内信息确认")
        if not fact.lethal_threat:
            raise NotTriggered("已确认不存在致命威胁")
        return Change(self.field, self.value,
                      "protected_flat_add" if self.field == "speed" else "protected_percent_add")


class BurstInheritance(Mechanism):
    """雷暴的四项输出共用同一份已去重历史，不把继承监听再次计入种类。"""

    operation = "burst_inheritance"
    targets = ("source_slot", "opponent")
    phases = ("on_use", "after_use")
    requires: None = None
    response: None = None
    field: Literal["power", "energy", "use_count", "opponent_energy_cost"]
    per_effect: int = Field(default=0, strict=True, ge=0, le=9999)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        # 实际聚合需要编译后的来源定义，由 planner 交给独立的共享历史解析器。
        raise MissingFact("迸发继承需要版本化来源校验")


class BurstUseCount(Mechanism):
    """迸发生效时增加本技能的使用次数，不把重复触发写成永久叠层。"""

    operation = "burst_use_count"
    targets = ("source_slot",)
    phases = ("on_use",)
    delta: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.conditions is None or use.conditions.burst_active is None:
            raise MissingFact("本次是否触发迸发尚未确认")
        if not use.conditions.burst_active:
            raise NotTriggered("本次行动已超过迸发有效回合")
        return Change("use_count", self.delta, "current_add")


class BurstModifier(Mechanism):
    """迸发触发时施加在本次技能上的明确数值。"""

    operation = "burst_modifier"
    targets = ("source_slot", "actor")
    phases = ("on_use",)
    field: Literal["power", "energy", "use_count"]
    attacks_only: bool = Field(default=False, strict=True)
    delta: int = Field(strict=True)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.conditions is None or use.conditions.burst_active is None:
            raise MissingFact("本次是否触发迸发尚未确认")
        if not use.conditions.burst_active:
            raise NotTriggered("本次行动已超过迸发有效回合")
        if self.attacks_only:
            if use.conditions.attack_skill is None:
                raise MissingFact("缺少技能分类")
            if not use.conditions.attack_skill:
                raise NotTriggered("仅攻击技能可触发")
        unit = {
            "power": "current_add",
            "energy": "current_cost_add",
            "use_count": "current_add",
        }[self.field]
        return Change(self.field, self.delta, unit)


class DedicationGain(Mechanism):
    """提出队伍共享奉献增量，由调用方按 99 层上限确认写入。"""

    operation = "dedication_gain"
    targets = ("actor_side",)
    kinds: tuple[Literal["power", "hits", "poison", "energy", "lifesteal"], ...] = Field(
        min_length=1, max_length=5
    )
    layers: int = Field(strict=True, gt=0, le=99)
    when: Condition | None = None

    @model_validator(mode="after")
    def unique_kinds(self) -> Self:
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("奉献操作不能重复同一类型")
        return self

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        _factor(self.when, use)
        return Change(
            "dedication:" + ",".join(self.kinds), self.layers, "requested_dedication_layers"
        )


class DedicationSkillGrowth(Mechanism):
    """受任意奉献强化的技能成功使用后，按技能自身规则永久成长一次。"""

    operation = "dedication_skill_growth"
    targets = ("source_slot",)
    phases = ("after_use",)
    field: Literal["energy"] = "energy"
    delta: int = Field(strict=True, gt=0)

    def growth(self) -> tuple[str, str, int]:
        return (self.field, "add", self.delta)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.dedications is None:
            raise MissingFact("奉献层数快照未知，无法判断本技能是否受影响")
        if not any(item.layers > 0 for item in use.dedications.counts):
            raise NotTriggered("本次行动时没有生效的奉献层数")
        if use.skill_completion == "interrupted":
            raise NotTriggered("技能已确认被打断，本次不增加永久能耗")
        if use.skill_completion == "unknown":
            raise MissingFact("整招是否完成尚未确认")
        if use.charge and use.charge.outcome != "success" and not use.charge.bypass:
            if use.charge.outcome in ("interrupted", "defeated"):
                raise NotTriggered("蓄力未成功释放，本次不增加永久能耗")
            raise MissingFact("蓄力技能是否成功释放尚未确认")
        return Change(self.field, self.delta, "permanent_add")


class InitialResource(Mechanism):
    """只在开局设置一次，离场和返场均不触发。"""

    operation = "initial_resource"
    targets = ("actor",)
    phases = ("battle_start",)
    field: Literal["energy", "hp_percent"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(self.field, 0 if self.field == "energy" else 10, "set")


class TeamEntryReward(Mechanism):
    """按入场时冻结的整队已用技能历史提出一次奖励。"""

    operation = "team_entry_reward"
    targets = ("actor",)
    phases = ("entry",)
    reward: EntryReward

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.conditions or use.conditions.team_element_uses is None:
            raise MissingFact("缺少入场前队伍出招历史")
        value = self.reward.value(use.conditions.team_element_uses)
        if not value:
            raise NotTriggered("入场前没有符合条件的出招")
        unit = {"energy": "requested_gain", "hp_percent": "heal_percent"}
        return Change(self.reward.field, value, unit.get(self.reward.field, "requested_layers"))


class LeaderWish(Mechanism):
    """只在首领化时提议改变一号位，槽位顺序和原技能由工作台核定。"""

    operation = "leader_wish"
    targets = ("actor",)
    phases = ("leader_activation",)
    element: Literal["light", "grass", "fire", "water"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("core_wish_slot_" + self.element, 1, "replace_skill_at_position")


class PassiveStats(Mechanism):
    """当前条件对应的属性百分比，执行层不得永久叠加。"""

    operation = "passive_stats"
    targets = ("actor",)
    phases = ("on_use",)
    rule: PassiveStatRule

    def propose(self, use: Use, slot: Slot | None) -> Change:
        facts = use.conditions
        if facts is None:
            raise MissingFact("持续特性条件未确认")
        marks = facts.opponent_marks
        value = self.rule.evaluate(
            energy=facts.actor_energy,
            costs=facts.actor_skill_costs,
            allies=facts.defeated_allies,
            opponents=facts.defeated_opponents,
            starfall=sum(e.layers for e in marks if e.effect_id == "effect_starfall_mark")
            if marks is not None
            else None,
            entry_actions=facts.entry_actions,
        )
        if not value:
            raise NotTriggered("当前条件未提供属性加成")
        return Change(self.rule.stat, value, "current_stat_percent")


class TraitAttack(Mechanism):
    """只产生本次攻击的修正，不创建可被驱散的状态。"""

    operation = "trait_attack"
    targets = ("actor",)
    phases = ("on_use",)
    rule: AttackRule

    def propose(self, use: Use, slot: Slot | None) -> Change:
        facts = use.conditions
        if not facts or facts.attack_skill is None:
            raise MissingFact("缺少本次攻击类别")
        if not facts.attack_skill:
            raise NotTriggered("本次没有使用攻击技能")
        marks = facts.opponent_marks
        value = self.rule.evaluate(
            hp=facts.actor_hp_percent,
            cost=facts.unit_energy_cost,
            element=use.element,
            name=facts.skill_name,
            elements=facts.actor_elements,
            cute=facts.actor_cute_layers,
            weather=facts.weather,
            poison=sum(e.layers for e in use.opponent_effects if e.effect_id == "effect_poison")
            if use.opponent_effects is not None
            else None,
            starfall=sum(e.layers for e in marks if e.effect_id == "effect_starfall_mark")
            if marks is not None
            else None,
        )
        if not value:
            raise NotTriggered("本次攻击不满足特性条件")
        if self.rule.field == "trait_power_percent":
            return Change("power", value, "current_percent_add")
        return Change("hits" if self.rule.field == "trait_hits" else "power", value, "current_add")


class ConditionalModifier(Mechanism):
    """本次使用的威力、段数或能耗修正。不会写入永久成长记录。"""

    operation = "conditional_modifier"
    targets = ("source_slot",)
    phases = ("on_use",)
    condition: Condition | None = None
    field: Literal["power", "hits", "energy"]
    mode: Literal["add", "subtract", "multiply", "set", "reduce", "percent_add"]
    value: int = Field(strict=True, gt=0)
    response: None = None

    @model_validator(mode="after")
    def validate_modifier(self) -> Self:
        if (self.field == "energy") != (self.mode == "reduce"):
            raise ValueError("本次减费只能用于能耗")
        if self.mode == "percent_add" and self.field != "power":
            raise ValueError("百分比威力修正只能用于威力")
        if (
            self.condition
            and self.condition.per_unit
            and self.mode
            not in (
                "add",
                "subtract",
                "reduce",
            )
        ):
            raise ValueError("按数量修正只支持加减")
        return self

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.condition.references() if self.condition else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        factor = _factor(self.condition, use)
        return Change(self.field, self.value * factor, f"current_{self.mode}")


class AddLayers(Mechanism):
    operation = "add_layers"
    phases = ("on_use", "after_use", "entry", "opponent_exit", "turn_end")
    targets = ("actor", "opponent", "opponent_side", "actor_side")
    effect_id: Key
    layers: int = Field(strict=True, gt=0)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        refs = self.when.references() if self.when else ()
        return ((self.effect_id, "side" if target.endswith("_side") else "elf"), *refs)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        factor = _factor(self.when, use)
        return Change(self.effect_id, self.layers * factor, "requested_layers")


class TraitLayers(AddLayers):
    """保留对原始层定义的校验，提议只指向内置的离场清除特性层。"""

    operation = "trait_layers"
    targets = ("actor",)
    phases = ("entry", "after_use", "opponent_exit", "after_hit")
    mapping: ClassVar[dict[str, str]] = {
        "effect_physical_attack_up_layered": "effect_trait_physical_attack",
        "effect_magic_attack_up_layered": "effect_trait_magic_attack",
        "effect_physical_defense_up_layered": "effect_trait_physical_defense",
        "effect_magic_defense_up_layered": "effect_trait_magic_defense",
        "effect_speed_up_layered": "effect_trait_speed_percent",
        "effect_dual_attack_up_layered": "effect_trait_dual_attack",
        "effect_dual_defense_up_layered": "effect_trait_dual_defense",
        "effect_hit_count_up_layered": "effect_trait_hits",
        "effect_energy_cost_down_layered": "effect_trait_cost",
        "effect_skill_power_up_layered": "effect_trait_power",
    }

    @model_validator(mode="after")
    def supported(self) -> Self:
        if self.effect_id not in self.mapping:
            raise ValueError("尚未登记对应的特性增益定义")
        return self

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(
            self.mapping[self.effect_id], self.layers * _factor(self.when, use), "requested_layers"
        )


class ReceivedSkillAttackEffect(AddLayers):
    """按技能攻击或实际伤害段区分，整招汇总时仅提交一次。"""

    per_damage_hit: bool = Field(default=False, strict=True)

    operation = "received_skill_attack_effect"
    phases = ("after_use",)
    targets = ("opponent", "opponent_side")

    def propose(self, use: Use, slot: Slot | None) -> Change:
        facts = use.conditions
        if self.per_damage_hit:
            if facts is None or facts.received_damage_hits is None:
                raise MissingFact("缺少实际受到攻击伤害的段数")
            if not facts.received_damage_hits:
                raise NotTriggered("没有实际攻击伤害")
            return Change(
                self.effect_id, self.layers * facts.received_damage_hits, "requested_layers"
            )
        if facts is None or facts.received_skill_attack is None:
            raise MissingFact("是否受到一次技能攻击尚未确认")
        if not facts.received_skill_attack:
            raise NotTriggered("本次没有确认受到技能攻击")
        return Change(self.effect_id, self.layers, "requested_layers")


class PerHitEffect(Mechanism):
    """仅在已确认的某一段命中后提出一次效果。每段使用独立行动键。"""

    operation = "per_hit_effect"
    phases = ("after_hit",)
    targets = ("actor", "opponent", "actor_side", "opponent_side")
    effect_id: Key | None = None
    layers: int | None = Field(default=None, strict=True, gt=0)
    heal_percent: int | None = Field(default=None, strict=True, gt=0, le=100)
    when: Condition | None = None
    response: None = None

    @model_validator(mode="after")
    def validate_effect(self) -> Self:
        if (self.effect_id is not None) != (self.layers is not None):
            raise ValueError("逐段状态需要同时指定定义和层数")
        if (self.effect_id is None) == (self.heal_percent is None):
            raise ValueError("逐段效果只能是状态施加或生命回复")
        return self

    def effect_ids(self) -> tuple[str, ...]:
        return (self.effect_id,) if self.effect_id else ()

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        refs = self.when.references() if self.when else ()
        if not self.effect_id:
            return refs
        scope = "side" if target.endswith("_side") else "elf"
        return ((self.effect_id, scope), *refs)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.hit_index is None or use.hit_count is None:
            raise MissingFact("缺少已确认的当前命中段")
        factor = _factor(self.when, use)
        if self.effect_id:
            return Change(self.effect_id, self.layers * factor, "requested_layers")
        return Change("hp", self.heal_percent, "requested_max_hp_percent")


class LifestealFromDamage(Mechanism):
    """按确认的本段实际伤害提出吸血，不能把理论伤害当作真实治疗。"""

    operation = "lifesteal_from_damage"
    phases = ("after_hit",)
    targets = ("actor",)
    percent: Literal[50, 100] = Field(description="按已确认单段实际伤害计算")
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.hit_index is None or use.hit_count is None:
            raise MissingFact("缺少当前命中段")
        if use.hit_result is None or use.hit_result == "unknown":
            raise MissingFact("当前段是否命中尚未确认")
        if use.hit_result != "connected":
            raise NotTriggered("当前段未造成命中伤害")
        if use.hit_damage is None:
            raise MissingFact("本段实际伤害尚未确认")
        return Change("hp", use.hit_damage * self.percent, "actual_damage_percent")


class HealFromDamageReduced(Mechanism):
    """把本段已确认的实际减免量转为生命回复。"""

    operation = "heal_from_damage_reduced"
    phases = ("after_hit",)
    targets = ("actor",)
    percent: int = Field(default=100, strict=True, gt=0, le=100)
    response: Literal["attack", "defense", "status"] | None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if self.response is not None:
            if use.response is None:
                raise MissingFact("缺少应对结果")
            if use.response != self.response:
                raise NotTriggered("应对类型不满足")
        if use.hit_index is None or use.hit_count is None:
            raise MissingFact("缺少当前命中段")
        if use.hit_result is None or use.hit_result == "unknown":
            raise MissingFact("当前段是否命中尚未确认")
        if use.hit_result not in ("connected", "blocked"):
            raise NotTriggered("当前段未命中也未被防御挡下")
        if use.damage_reduced is None:
            raise MissingFact("本段实际减免伤害尚未确认")
        return Change("hp", use.damage_reduced * self.percent, "actual_reduced_damage_percent")


class NextAttackPower(Mechanism):
    """记录下次攻击威力修正，消耗边界由后续成功使用攻击技能的写入层处理。"""

    operation = "next_attack_power"
    phases = ("after_use",)
    targets = ("actor",)
    value: int = Field(strict=True, gt=0)
    mode: Literal["add", "multiply"] = "add"
    response: Literal["attack", "defense", "status"] | None = None
    defense_response_value: int | None = Field(default=None, strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if self.response is not None:
            if use.response is None:
                raise MissingFact("缺少应对结果")
            if use.response != self.response:
                raise NotTriggered("应对类型不满足")
        if use.skill_completion == "interrupted":
            raise NotTriggered("来源技能已被打断，不产生下次攻击修正")
        if use.skill_completion is None or use.skill_completion == "unknown":
            raise MissingFact("来源技能是否完成尚未确认")
        value = self.value
        if self.defense_response_value is not None:
            if use.response is None:
                raise MissingFact("缺少应对防御结果")
            if use.response == "defense":
                value = self.defense_response_value
        return Change("power", value, f"next_attack_{self.mode}")


class SelfLeaveBattlefield(Mechanism):
    """技能成功后标记行动方离场，不自动选择替补。"""

    operation = "self_leave_battlefield"
    phases = ("after_use",)
    targets = ("actor",)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion == "interrupted":
            raise NotTriggered("技能已被打断，不执行自身离场")
        if use.skill_completion is None or use.skill_completion == "unknown":
            raise MissingFact("技能是否成功完成尚未确认")
        return Change("actor", 1, "leave_battlefield")


class ResponseLayers(AddLayers):
    """应对成功时替换或追加层数。结果未知时暂缓整个提案，避免先发一次基础层。"""

    operation = "response_layers"
    phases = ("after_use",)
    response: None = None
    when: None = None
    against: Literal["attack", "defense", "status"]
    mode: Literal["replace", "extra"]
    response_layers: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.response is None:
            raise MissingFact("缺少应对结果，无法确定层数")
        layers = self.layers
        if use.response == self.against:
            layers = self.response_layers + (layers if self.mode == "extra" else 0)
        return Change(self.effect_id, layers, "requested_layers")


class ChargeOption(Mechanism):
    """绑定在可改选的技能或允许任意携带技能的特性上。两者同时满足也只取消一次。"""

    operation = "charge_option"
    targets = ("actor",)
    phases = ("selection",)
    response: None = None
    requires: None = None
    defense_percent: int | None = Field(default=None, strict=True, gt=0)

    def effect_ids(self) -> tuple[str, ...]:
        return ("effect_charge_ready",)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("effect_charge_ready", 0, "charge_cancelled")


class ChargeRequirement(Mechanism):
    operation = "charge"
    targets = ("source_slot",)
    phases = ("charge",)
    response: None = None
    requires: None = None

    def effect_ids(self) -> tuple[str, ...]:
        return ("effect_charge_ready", "effect_next_charge_free")

    def propose(self, use: Use, slot: Slot | None) -> Change:
        state = use.charge
        if state is None or slot is None:
            raise MissingFact("缺少蓄力阶段依据")
        if state.outcome in ("interrupted", "defeated"):
            return Change("effect_charge_ready", 0, state.outcome)
        if state.ready_skill_id == slot.skill_id and state.started_turn == state.turn - 1:
            phase = "charge_released"
        elif state.bypass:
            phase = "charge_bypassed"
        elif state.ready_skill_id:
            raise MissingFact("蓄力的技能或释放回合不匹配")
        else:
            return Change("effect_charge_ready", 1, "charge_started")
        if state.outcome != "success":
            raise MissingFact("等待确认释放成功")
        consumed = (
            "effect_next_charge_free" if phase == "charge_bypassed" else "effect_charge_ready"
        )
        return Change(consumed, 0, phase)


class ChargeDamagePower(Mechanism):
    """蓄力期间受击后，按一段已确认的敌方最终威力改写释放威力。"""

    operation = "charge_damage_power"
    targets = ("source_slot",)
    phases = ("on_use",)
    response: None = None
    requires: None = None
    multiplier: int = Field(strict=True, gt=0)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        state = use.charge
        if state is None or slot is None:
            raise MissingFact("缺少蓄力受击阶段依据")
        if state.ready_skill_id != slot.skill_id or state.started_turn != state.turn - 1:
            raise NotTriggered("本次不是蓄力技能的释放回合")
        if state.outcome in ("interrupted", "defeated"):
            raise NotTriggered("蓄力技能未成功释放")
        if state.outcome != "success":
            raise MissingFact("蓄力技能是否成功释放尚未确认")
        if state.received_attack is False:
            raise NotTriggered("蓄力期间未确认受到攻击")
        if state.received_attack is None:
            raise MissingFact("蓄力期间是否受到攻击尚未确认")
        if state.received_attack_power is None:
            raise MissingFact("缺少蓄力期间受击技能的一段最终威力")
        return Change(
            "power",
            state.received_attack_power * self.multiplier,
            "current_set",
        )


def _loss(use: Use, amount: int) -> Change:
    if use.opponent_energy is None:
        raise MissingFact("敌方能量未知")
    return Change("energy", min(amount, use.opponent_energy), "requested_loss")


class EnergyLoss(Mechanism):
    """单向扣能。可要求应对成功，或在应对成功时改用新值。"""

    operation = "energy_loss"
    targets = ("opponent",)
    amount: int = Field(strict=True, gt=0)
    against: Literal["attack", "defense", "status"] | None = None
    response_amount: int | None = Field(default=None, strict=True, gt=0)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    @model_validator(mode="after")
    def validate_response(self) -> Self:
        if bool(self.against) != bool(self.response_amount) or (self.response and self.against):
            raise ValueError("应对替换需要成对指定条件和数值，不能同时要求应对才触发")
        return self

    def propose(self, use: Use, slot: Slot | None) -> Change:
        factor = _factor(self.when, use)
        if self.against and use.response is None:
            raise MissingFact("应对结果未知，不能确定扣能")
        amount = self.response_amount if self.against == use.response else None
        return _loss(use, (amount or self.amount) * factor)


class StealEnergy(Mechanism):
    """两端独立计算。我方获得请求值，敌方至多扣到零。"""

    operation = "steal_energy"
    targets = ("actor", "opponent")
    phases = ("after_use", "entry", "turn_end")
    amount: int = Field(strict=True, gt=0)
    part: Literal["gain", "loss"]
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if not use.opponent_id:
            raise MissingFact("缺少偷能对象")
        if self.part == "gain":
            return Change("energy", self.amount, "requested_gain")
        return _loss(use, self.amount)


class Dispel(Mechanism):
    operation = "dispel_all"
    targets = ("opponent_side", "actor_side", "actor", "opponent")
    group: Literal["mark", "positive", "negative"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(self.group, 1, "request_dispel_all")


class ScaleLayers(Mechanism):
    """缩放一个明确状态，应用层负责在先前施加完成后读取当前层数。"""

    operation = "scale_layers"
    targets = ("actor", "opponent", "actor_side", "opponent_side")
    phases = ("after_use",)
    effect_id: Key
    multiplier: int = Field(strict=True, gt=1)
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return ((self.effect_id, "side" if target.endswith("_side") else "elf"),)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(self.effect_id, self.multiplier, "requested_layer_multiplier")


class RemovedMarkReward(Mechanism):
    """驱散奖励只能依据本次实际移除层数产生，不能直接使用对方原有层数。"""

    operation = "reward_removed_marks"
    phases = ("after_dispel",)
    targets = ("actor", "opponent")
    effect_id: Key
    layers_per_removed: int = Field(strict=True, gt=0)
    removed_from: Literal["opponent", "actor", "both"] = "opponent"

    def effect_ids(self) -> tuple[str, ...]:
        return (self.effect_id,)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        counts = {
            "actor": (use.dispelled_actor_marks,),
            "opponent": (use.dispelled_opponent_marks,),
            "both": (use.dispelled_actor_marks, use.dispelled_opponent_marks),
        }[self.removed_from]
        if any(value is None for value in counts):
            raise MissingFact("未确认实际驱散的印记层数")
        return Change(
            self.effect_id,
            sum(counts) * self.layers_per_removed,
            "requested_layers",
        )


class ChangeWeather(Mechanism):
    """确认整招完成后切换一次天气；同种天气刷新时长。"""

    operation = "change_weather"
    targets = ("field",)
    phases = ("after_use",)
    weather_id: Key
    turns: int = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def known_weather(self) -> Self:
        if self.weather_id not in WEATHER_IDS.values():
            raise ValueError("未知天气定义")
        return self

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return ((self.weather_id, "field"),)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.skill_completion == "interrupted":
            raise NotTriggered("技能已被打断")
        if use.skill_completion != "completed":
            raise MissingFact("尚未确认技能完整使用")
        return Change(self.weather_id, self.turns, "weather_turn_ends")


class WeatherOnThreshold(Mechanism):
    """仅在已确认新增层数首次跨过本场阈值时触发。回合末先结算，再扣 1 次。"""

    operation = "weather_on_threshold"
    targets = ("field",)
    phases = ("after_effect",)
    requires: CountGate
    weather_id: Key
    turns: int = Field(strict=True, ge=1, description="含本回合末的结算次数")

    @model_validator(mode="after")
    def validate_gate(self) -> Self:
        gate = self.requires
        if (gate.metric, gate.scope, gate.target) != ("layers_added", "battle", "opposing_side"):
            raise ValueError("触发天气需要本人向敌方累计施加层数")
        return self

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return ((self.weather_id, "field"),)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(self.weather_id, self.turns, "weather_turn_ends")


class ReplaceWeatherEffect(Mechanism):
    """天气即将施加效果时改写目标侧的提案，不执行原来的状态变化。"""

    operation = "replace_weather_effect"
    phases = ("before_weather_effect",)
    targets = ("opponent_side",)
    requires: None = None
    response: None = None
    weather_id: Key
    original_id: Key
    effect_id: Key
    layers: int = Field(strict=True, gt=0)

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return ((self.weather_id, "field"), (self.original_id, "elf"), (self.effect_id, "side"))

    def propose(self, use: Use | None, slot: Slot | None) -> Change:
        return Change(self.effect_id, self.layers, "requested_layers")


class EnergyGain(Mechanism):
    operation = "energy_gain"
    phases = ("on_use", "after_use", "entry", "exit", "turn_end", "after_hit")
    targets = ("actor", "actor_side", "opponent_side")
    amount: int = Field(strict=True, gt=0)
    per_opponent_effect: Key | None = None
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        refs = self.when.references() if self.when else ()
        return super().references(target) + refs

    def effect_ids(self) -> tuple[str, ...]:
        return (self.per_opponent_effect,) if self.per_opponent_effect else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        amount = self.amount * _factor(self.when, use)
        if self.per_opponent_effect:
            if use.opponent_id is None or use.opponent_effects is None:
                raise MissingFact("缺少对手或对手状态快照")
            amount *= sum(
                e.layers for e in use.opponent_effects if e.effect_id == self.per_opponent_effect
            )
        return Change("energy", amount, "requested_gain")


class InterruptAction(Mechanism):
    """取消已确认的普通敌方技能后续结算，不处理蓄力过程。"""

    operation = "interrupt_action"
    phases = ("after_use",)
    targets = ("opponent",)
    response: Literal["attack", "defense", "status"]
    category: Literal["physical", "magic", "defense", "status"] | None = None
    when: Condition | None = None

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references() if self.when else ()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        _factor(self.when, use)
        action = use.opponent_action
        if action is None or not action.confirmed:
            raise MissingFact("缺少已确认的正在结算敌方技能")
        if action.is_charge:
            raise NotTriggered("蓄力过程不可被打断")
        if self.category is not None and action.category != self.category:
            raise NotTriggered("被应对技能类别不匹配")
        if action.interrupted is not None:
            raise NotTriggered("目标技能的打断结果已确认")
        return Change(action.action_id, 1, "request_interrupt")


class RefundInterruptedEnergy(Mechanism):
    """按已确认被打断的状态技能本次实付能量提出回能。"""

    operation = "refund_interrupted_energy"
    phases = ("after_use",)
    targets = ("actor",)
    response: Literal["attack", "defense", "status"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        action = use.opponent_action
        if action is None or not action.confirmed:
            raise MissingFact("缺少已确认的被打断技能")
        if action.is_charge:
            raise NotTriggered("蓄力过程不可被打断")
        if action.interrupted is None:
            raise MissingFact("缺少本次打断是否成功的确认")
        if not action.interrupted:
            raise NotTriggered("目标技能未被打断")
        if action.category != "status":
            raise NotTriggered("截拳只对状态技能生效")
        if action.energy_paid == 0:
            raise NotTriggered("目标状态技能未支付能量")
        return Change("energy", action.energy_paid, "requested_gain")


class SkillCooldown(Mechanism):
    """只在实际打断已确认后，为被打断技能所在槽位请求冷却。"""

    operation = "skill_cooldown"
    phases = ("after_use",)
    targets = ("opponent",)
    when: Condition
    turns: int = Field(strict=True, ge=1)

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        return self.when.references()

    def propose(self, use: Use, slot: Slot | None) -> Change:
        action = use.opponent_action
        if action is None or not action.confirmed:
            raise MissingFact("缺少已确认的被打断技能")
        if action.interrupted is None:
            raise MissingFact("缺少打断是否成功的确认")
        if action.interrupted is False:
            raise NotTriggered("目标技能未被打断")
        if action.is_charge:
            raise NotTriggered("蓄力过程不可被打断")
        if action.slot_id is None:
            raise MissingFact("缺少被打断技能的运行时槽位")
        _factor(self.when, use)
        return Change(action.slot_id, self.turns, "set_cooldown")


class UsedSkillCooldown(Mechanism):
    """特性让本次实际使用的己方技能槽进入冷却，不读取被应对技能。"""

    operation = "used_skill_cooldown"
    phases = ("after_use",)
    targets = ("actor",)
    requires: None = None
    response: None = None
    turns: int = Field(strict=True, ge=1)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.trigger != "skill" or use.used_slot is None:
            raise MissingFact("缺少本次实际使用的技能槽")
        return Change(use.used_slot, self.turns, "set_cooldown")


class SwapAdjacentSlots(Mechanism):
    """成功使用后交换使用槽左右两侧技能，四槽按环形相邻。"""

    operation = "swap_adjacent_slots"
    targets = ("source_slot",)
    phases = ("after_use",)
    response: None = None
    requires: None = None

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.trigger != "skill" or use.used_slot is None:
            raise MissingFact("缺少本次使用技能的槽位")
        if use.skill_completion is None or use.skill_completion == "unknown":
            raise MissingFact("技能是否完成尚未确认")
        if use.skill_completion == "interrupted":
            raise NotTriggered("技能未完成，技能槽保持不变")
        facts = use.conditions
        if facts is None or facts.actor_alive_after_use is None:
            raise MissingFact("技能结算后行动方是否存活尚未确认")
        if not facts.actor_alive_after_use:
            raise NotTriggered("行动方已死亡，技能槽保持不变")
        if len(use.slots) != 4:
            raise MissingFact("缺少完整的四个技能槽顺序")
        positions = {item.slot_id: index for index, item in enumerate(use.slots)}
        if use.used_slot not in positions:
            raise MissingFact("本次使用的技能槽不在当前四槽快照中")
        center = positions[use.used_slot]
        left = use.slots[(center - 1) % 4].slot_id
        right = use.slots[(center + 1) % 4].slot_id
        return Change(use.used_slot, 1, "swap_adjacent_slots", (left, right))


class MetricGate(Frozen):
    """规则声明的数值比较，不接受代码或任意表达式。"""

    metric: Metric
    comparison: Literal["eq", "lt", "le", "gt", "ge"] = "ge"
    value: int = Field(default=1, strict=True, ge=0)

    def check(self, use: Use) -> bool:
        value = metric_value(use, self.metric)
        return {
            "eq": value == self.value,
            "lt": value < self.value,
            "le": value <= self.value,
            "gt": value > self.value,
            "ge": value >= self.value,
        }[self.comparison]


class SurviveLethalTurn(Mechanism):
    """本真实回合每次致命伤害保留指定生命，不表达为一次性消耗。"""

    operation = "survive_lethal_turn"
    targets = ("actor",)
    hp: int = Field(default=1, strict=True, ge=1, le=1)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change("hp", self.hp, "survive_each_lethal_this_turn")


class FactValue(Mechanism):
    """由冻结指标求一次数值提案，生命周期和来源由明确单位保留。"""

    operation = "fact_value"
    targets = ("actor", "opponent", "source_slot", "actor_side", "opponent_side", "field")
    phases = ("on_use", "after_use", "entry", "exit", "turn_end", "reaction", "incoming_attack")
    field: Key
    unit: Literal[
        "current_add",
        "current_percent_add",
        "current_cost_add",
        "current_set",
        "current_stat_percent",
        "flat_speed_add",
        "priority_add",
        "damage_reduction_percent",
        "requested_layers",
        "requested_gain",
        "requested_loss",
        "requested_max_hp_percent",
        "requested_current_hp_loss_percent",
        "requested_max_hp_loss_percent",
        "permanent_add",
        "permanent_reduce",
        "protected_percent_add",
        "protected_flat_add",
        "permanent_percent_add",
        "permanent_layers",
        "next_action_cost_add",
        "next_action_priority_add",
        "next_attack_power_multiply",
        "next_attack_power_add",
        "next_turn_uses_add",
        "lifesteal_percent_until_switch",
        "request_leave",
        "request_leave_at_turn_end",
        "weather_extend_turns",
        "requested_heal_value",
        "requested_damage_value",
        "available_slot_mask",
        "energy_limit_override",
        "ordinary_buff_extra_layers",
        "mark_coexistence",
        "cute_limit_override",
        "cost_change_multiplier",
        "cost_change_sign",
        "slot_lock",
        "transmission_layers",
        "hits_percent_add",
        "request_cooldown_delta",
        "mana_loss_delta",
        "mana_loss_set",
        "ordinary_debuff_add_each",
        "delayed_energy_gain_next_turn_end",
        "next_turn_energy_recovery_add",
        "current_damage_multiply",
        "entry_snapshot_power_percent",
        "entry_snapshot_power_add",
        "entry_snapshot_cost_add",
        "next_action_element_cost_add",
        "type_resistance_override",
        "switch_turn_available",
        "request_dispel_all_marks",
        "request_remove_effect",
        "ordinary_percent_add",
        "ordinary_flat_add",
        "set_own_cooldown",
        "manual_dedication_allocation",
        "protected_permanent_add",
        "protected_permanent_percent_add",
        "movement_lock_turns",
        "current_damage_percent_add",
        "ignore_type_resistance",
        "request_immediate_return",
        "carried_attack_poison_add",
        "reset_history_counter",
        "consume_history_counter",
        "requested_gain_over_limit",
        "recovery_amount_add",
        "protected_percent_until_attack",
        "ordinary_permanent_percent_add",
        "ordinary_permanent_flat_add",
        "transmission_layers_this_turn",
        "transmission_layers_passive",
        "adjacent_passive_power_add",
        "adjacent_passive_cost_add",
        "adjacent_passive_growth_add",
        "adjacent_passive_growth_reduce",
        "half_starfall_consumption",
        "replace_normal_with_wing",
        "cute_gain_clears_existing",
        "heal_replaced_by_opponent_loss",
        "allow_duplicate_random_skills",
        "allow_all_attack_skill_stones",
        "request_full_restore",
        "next_skill_charge_free",
        "request_hp_ratio_exchange",
        "request_copy_opponent_hp_ratio",
        "requested_physical_power",
        "current_skill_cost_set",
        "copy_responded_skill",
        "original_skill_permanent_reduce",
    ]
    value: int = Field(default=1, strict=True)
    metric: Metric | None = None
    divisor: int = Field(default=1, strict=True, ge=1)
    offset: int = Field(default=0, strict=True)
    gates: tuple[MetricGate, ...] = ()
    when: Condition | None = None
    event: ReactionKind | None = None
    event_subject: Literal["actor", "opponent"] = "actor"
    attack_only: bool = False
    category_guard: Literal["physical", "magic", "defense", "status"] | None = None
    against: Literal["attack", "defense", "status"] | None = None
    alternate: int | None = Field(default=None, strict=True)
    exclude_response: Literal["attack", "defense", "status"] | None = None
    effect_scope: Literal["elf", "side"] | None = None

    @model_validator(mode="after")
    def validate_output(self) -> Self:
        if self.unit == "permanent_reduce" and (self.field != "energy" or self.value <= 0):
            raise ValueError("永久减费必须是能耗字段的正数减量")
        if (self.unit in ("requested_layers", "permanent_layers")) != bool(self.effect_scope):
            raise ValueError("层数提案必须声明状态归属，其余单位不接受状态归属")
        if (self.against is None) != (self.alternate is None):
            raise ValueError("应对替换数值必须同时声明应对类型和值")
        return self

    def references(self, target: Target) -> tuple[tuple[str, str], ...]:
        refs = ((self.field, self.effect_scope),) if self.effect_scope else ()
        if self.unit == "request_remove_effect":
            refs += ((self.field, "elf"),)
        if self.unit == "carried_attack_poison_add":
            refs += (("effect_poison", "elf"),)
        if self.unit == "weather_extend_turns":
            refs += ((self.field, "field"),)
        return refs + (self.when.references() if self.when else ())

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if self.event:
            if not use.reaction:
                raise MissingFact("尚未确认实际结果事件")
            if (use.reaction.kind, use.reaction.subject) != (self.event, self.event_subject):
                raise NotTriggered("实际结果种类不匹配")
        if any(not gate.check(use) for gate in self.gates):
            raise NotTriggered("机制指标条件不满足")
        if self.attack_only:
            _factor(Condition(kind="attack_skill"), use)
        if self.category_guard:
            if not use.conditions or not use.conditions.skill_category:
                raise MissingFact("技能类别未确认")
            if use.conditions.skill_category != self.category_guard:
                raise NotTriggered("技能类别不满足")
        _factor(self.when, use)
        if self.exclude_response:
            if use.response is None:
                raise MissingFact("应对结果未确认")
            if use.response == self.exclude_response:
                raise NotTriggered("本分支已被应对替换")
        coefficient = self.value
        if self.against:
            if use.response is None:
                raise MissingFact("应对结果未确认，不能选择替换数值")
            if use.response == self.against:
                coefficient = self.alternate
        count = metric_value(use, self.metric) if self.metric else 1
        value = int(count * coefficient // self.divisor) + self.offset
        return Change(self.field, value, self.unit)


class LifecycleValue(FactValue):
    """带明确次数作用域的冻结数值，实际写入仍由统一事务层消费。"""

    operation = "lifecycle_value"
    phases = (*FactValue.phases, "battle_start", "after_dispel")
    other_metric: Metric | None = None
    once_scope: Literal["battle", "turn"] | None = None
    positions: tuple[int, ...] = ()
    completed: bool = False
    moved_skill_only: bool = False
    response_bound: bool = False

    @model_validator(mode="after")
    def validate_lifecycle(self) -> Self:
        if self.other_metric and (self.metric is None or self.against):
            raise ValueError("差值必须声明两个指标，不能与应对替代系数混用")
        if len(set(self.positions)) != len(self.positions) or any(
            i not in (1, 2, 3, 4) for i in self.positions
        ):
            raise ValueError("位置范围必须为不重复的 1 至 4")
        if self.moved_skill_only and self.event != "slot_moved":
            raise ValueError("原技能换位归属只用于实际换位结果")
        if self.unit == "original_skill_permanent_reduce" and (
            not self.moved_skill_only or self.value <= 0
        ):
            raise ValueError("原技能永久减费必须绑定换位结果且减量为正")
        if self.response_bound and self.event != "damage_received":
            raise ValueError("持续应对绑定只用于实际受击结果")
        if self.unit == "consume_history_counter" and (
            self.metric != self.field or self.value <= 0 or self.offset
        ):
            raise ValueError("历史消费必须绑定同名计数、正数步长且无偏移")
        return self

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if self.once_scope == "turn" and use.history is None:
            raise MissingFact("缺少实际回合编号，不能确认每回合一次")
        if self.completed and use.skill_completion != "completed":
            raise MissingFact("整次技能尚未确认完成")
        if self.moved_skill_only:
            if not use.reaction or not use.reaction.skill_id:
                raise MissingFact("换位结果未确认原技能身份")
            if slot and slot.skill_id != use.reaction.skill_id:
                raise NotTriggered("实际换位的不是此技能")
        if self.response_bound:
            if slot is None or not use.reaction or not use.reaction.response_skill_id:
                raise MissingFact("未确认本段受击对应的成功应对技能")
            if use.reaction.response_skill_id != slot.skill_id:
                raise NotTriggered("本段受击不是此技能成功应对的持续效果")
        if self.positions:
            if len(use.slots) != 4 or not use.used_slot:
                raise MissingFact("缺少完整四槽位置")
            position = next(i + 1 for i, s in enumerate(use.slots) if s.slot_id == use.used_slot)
            if position not in self.positions:
                raise NotTriggered("本次使用的技能位置不满足特性")
        result = super().propose(use, slot)
        if self.unit == "copy_responded_skill" or self.field == "opponent_used_skill":
            action = use.opponent_action
            if not action or not action.confirmed:
                raise MissingFact("缺少已确认的敌方实际使用技能")
            return Change(action.skill_id, result.value, self.unit)
        if self.unit == "original_skill_permanent_reduce":
            if not any(s.skill_id == use.reaction.skill_id for s in use.slots):
                raise MissingFact("换位原技能不在已确认携带槽中")
            return Change(use.reaction.skill_id, result.value, self.unit)
        if self.other_metric:
            count = max(0, metric_value(use, self.metric) - metric_value(use, self.other_metric))
            return Change(self.field, count * self.value // self.divisor + self.offset, self.unit)
        if self.unit == "consume_history_counter":
            return Change(self.field, metric_value(use, self.metric) // self.divisor * self.value,
                          self.unit)
        return result


class ExtendedSkillMorph(SkillMorph):
    """明确系别与类别的巧变池，随机技能身份仍由玩家提供。"""

    revision = 2
    pool: Literal[
        "magic", "wing_defense", "fire_attack", "water_attack", "dragon_status",
        "poison_status", "dark_attack", "illusion_attack",
    ]


class DeclaredSkillMorph(ExtendedSkillMorph):
    """未确定原生巧变范围也显式占位，禁止特性追加范围把它覆盖。"""

    revision = 3
    pool: Literal["mechanical_any", "unresolved_freeze", "unresolved_lifesteal"]

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if self.pool.startswith("unresolved_"):
            raise MissingFact("原生巧变的确切技能范围尚未确认，不由追加特性覆盖")
        return super().propose(use, slot)


class ConditionalCharge(ChargeRequirement):
    """满足已确认累计蓄力次数后免准备，仍沿用正常付费与释放成功检查。"""

    revision = 2
    threshold: int = Field(strict=True, ge=1)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        if use.charge is None:
            raise MissingFact("缺少蓄力释放阶段")
        history_bypass = False
        if not use.charge.bypass and not use.charge.ready_skill_id:
            if metric_value(use, "battle_charge_count") >= self.threshold:
                history_bypass = True
                use = use.model_copy(update={
                    "charge": use.charge.model_copy(update={"bypass": True}),
                })
        result = super().propose(use, slot)
        if history_bypass and result.unit == "charge_bypassed":
            return Change("charge_history_threshold", 0, result.unit)
        return result


class OpponentCooldown(Mechanism):
    """应对成功即可让被应对技能冷却，不要求发生打断。"""

    operation = "opponent_cooldown"
    targets = ("opponent",)
    turns: int = Field(strict=True, ge=1)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        action = use.opponent_action
        if not action or not action.confirmed or not action.slot_id:
            raise MissingFact("被应对技能槽尚未确认")
        return Change(action.slot_id, self.turns, "set_cooldown")


class SettleStatus(Mechanism):
    """请求一次完整异常结算，层数衰减与相关特性由统一写入层执行。"""

    operation = "settle_status"
    targets = ("opponent", "actor")
    effect_id: Literal["effect_burn", "effect_poison"]

    def effect_ids(self) -> tuple[str, ...]:
        return (self.effect_id,)

    def propose(self, use: Use, slot: Slot | None) -> Change:
        return Change(self.effect_id, 1, "requested_full_status_settlement")


class Registry:
    """只注册程序内的类型。编译和能力审计共用此表，规则文件不可指定代码路径。"""

    def __init__(self, *types: type[Mechanism]):
        self._entries: dict[tuple[str, int], type[Mechanism]] = {}
        for item in types:
            key = (item.operation, item.revision)
            if key in self._entries:
                raise ValueError(f"重复注册机制 {key}")
            self._entries[key] = item

    def resolve(self, name: str, revision: int) -> type[Mechanism]:
        if item := self._entries.get((name, revision)):
            return item
        raise ValueError(f"未注册机制或版本 {name}@{revision}")

    def supports(self, name: str, revision: int) -> bool:
        """只检查能力依赖，不实例化参数，供规则包导入前做兼容性校验。"""
        return (name, revision) in self._entries

    def capabilities(self) -> tuple[dict[str, object], ...]:
        """返回稳定、可展示的能力清单，不暴露可执行类路径。"""
        return tuple(
            {
                "id": operation,
                "revision": revision,
                "phases": tuple(sorted(cls.phases)),
                "targets": tuple(sorted(cls.targets)),
            }
            for (operation, revision), cls in sorted(self._entries.items())
        )


DEFAULT_REGISTRY = Registry(
    SkillGrant,
    MirrorBuff,
    EntryCopySkill,
    AttackTarget,
    ThreatWatch,
    BurstInheritance,
    SuccessorBenefit,
    ResponseEvolution,
    StagedEffectPower,
    ShuffleSlots,
    ExchangeLoadouts,
    StatusTimedCost,
    RandomStatAllocation,
    ProfileEffect,
    WeatherElement,
    CuteRecovery,
    HistoryLayers,
    HealthEnergyPayment,
    HealInversion,
    RandomSkillOffer,
    NonlethalPayment,
    SurvivingPayment,
    ObservedLowHealthPayment,
    ConfirmedLowHealthPayment,
    OverhealLayers,
    ReplaceRespondedSkill,
    LifecycleValue,
    ExtendedSkillMorph,
    DeclaredSkillMorph,
    ConditionalCharge,
    LethalTrait,
    PrioritizedLethalTrait,
    AdjacentGrowth,
    MilestoneGrowth,
    SurviveLethalTurn,
    SettleStatus,
    FactValue,
    OpponentCooldown,
    ResponseDedication,
    AdjacentPower,
    AppliedStatus,
    GroupChange,
    TeamResource,
    MarkHealing,
    TimedSkillCost,
    RespondedSkillCost,
    SkillMorph,
    CuteGrowth,
    FieldPolicy,
    EtchPoison,
    ActionModifier,
    FormationModifier,
    ReturnToField,
    TurnReward,
    RandomDedication,
    SlotPower,
    StatBoost,
    TraitLayers,
    TraitAttack,
    PassiveStats,
    LeaderWish,
    InitialResource,
    TeamEntryReward,
    AddLayers,
    ReceivedSkillAttackEffect,
    ResponseLayers,
    DefeatPoisonMark,
    EnergyGain,
    InterruptAction,
    RefundInterruptedEnergy,
    SkillCooldown,
    UsedSkillCooldown,
    SwapAdjacentSlots,
    ChangeWeather,
    WeatherOnThreshold,
    ReplaceWeatherEffect,
    SkillGrowth,
    PermanentDiscount,
    HealthRecovery,
    ResponseRecovery,
    EnergyLoss,
    CurrentAttack,
    CurrentCost,
    EntryTurnStat,
    BurstUseCount,
    BurstModifier,
    DedicationGain,
    DedicationSkillGrowth,
    ConditionalModifier,
    Dispel,
    RemovedMarkReward,
    ScaleLayers,
    PerHitEffect,
    LifestealFromDamage,
    HealFromDamageReduced,
    NextAttackPower,
    SelfLeaveBattlefield,
    ChargeRequirement,
    ChargeDamagePower,
    ChargeOption,
    StealEnergy,
)
