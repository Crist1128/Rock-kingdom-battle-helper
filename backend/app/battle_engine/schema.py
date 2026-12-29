"""规则源文件和不可变的行动前输入。所有标识均来自项目，不按中文名执行。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.battle_engine.rule_facts import (
    LethalDamageFact,
    ReactionFact,
    RuleFacts,
    TraitProfileFact,
)
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type
from app.core.enums import Side

Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")]
Source = Literal["skill", "trait"]
ResponseOutcome = Literal["attack", "defense", "status", "failed"]
Target = Literal["actor", "opponent", "source_slot", "opponent_side", "actor_side", "field"]
Phase = Literal[
    "on_use",
    "after_use",
    "after_hit",
    "after_effect",
    "before_weather_effect",
    "after_dispel",
    "entry",
    "exit",
    "opponent_exit",
    "leader_activation",
    "battle_start",
    "turn_end",
    "turn_start",
    "charge",
    "selection",
    "reaction",
    "incoming_attack",
]
Identifier = Annotated[str, Field(min_length=1, max_length=256)]


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Branch(Frozen):
    """每个分支只有一个能力，后续能力只接受自己的参数。"""

    key: Key
    phase: Phase
    target: Target
    operation: Key
    revision: int = Field(strict=True, ge=1)
    params: dict[str, object]
    element: str | None = None
    listen: Literal["used_slot", "other_slot", "actor", "carried_slot"] = "used_slot"
    slot_positions: tuple[int, ...] | None = Field(
        default=None, description="技能槽位置条件，使用 1 至 4 的槽位编号"
    )
    choice_id: Key | None = Field(default=None, description="使用时可选择的分支键")
    choice_option: Key | None = Field(default=None, description="选择分支中的选项键")

    @model_validator(mode="after")
    def check_condition(self) -> Self:
        if self.slot_positions is not None and (
            not self.slot_positions
            or len(set(self.slot_positions)) != len(self.slot_positions)
            or any(position not in (1, 2, 3, 4) for position in self.slot_positions)
        ):
            raise ValueError("技能槽位置条件必须是 1 至 4 的唯一槽位编号")
        if self.slot_positions is not None and self.listen != "used_slot":
            raise ValueError("技能槽位置条件只适用于本次使用的技能")
        if self.element is not None and (
            canonical_element_type(self.element) not in ELEMENT_ALIASES.values()
        ):
            raise ValueError("未知触发系别")
        if (self.choice_id is None) != (self.choice_option is None):
            raise ValueError("选择分支必须同时提供选择键和选项键")
        return self


class ChoiceOption(Frozen):
    """保留选项原文及未完成子句，未实现的选项也能被界面明确展示。"""

    id: Key
    label: Identifier
    pending: tuple[Identifier, ...] = ()


class SkillChoice(Frozen):
    """一次技能使用由玩家二选一，额外使用的选择效果另行建模。"""

    id: Key
    options: tuple[ChoiceOption, ChoiceOption]

    @model_validator(mode="after")
    def unique_options(self) -> Self:
        if self.options[0].id == self.options[1].id:
            raise ValueError("选择选项 ID 重复")
        return self


class SkillBasis(Frozen):
    """来源中的数值只描述基础面板，额外效果由独立规则分支处理。"""

    category: Literal["physical", "magic", "defense", "status"]
    element: Key
    energy: int = Field(strict=True, ge=0, description="来源给出的基础能耗")
    power: int | None = Field(strict=True, ge=0, description="变化威力和非攻击技能留空")
    hits: int | None = Field(strict=True, ge=1, description="可确定的初始段数")
    reduction: int | None = Field(strict=True, ge=0, le=100, description="防御基础减伤百分比")
    dedication_affected: bool = Field(
        default=False, strict=True, description="技能说明明确标注会受队伍奉献影响"
    )
    dynamic_power_rule: dict[str, object] | None = Field(
        default=None,
        description="动态威力接口。公式未确认时只保留类型和待确认状态",
    )


DedicationKind = Literal["power", "hits", "poison", "energy", "lifesteal"]


class DedicationCount(Frozen):
    """一个队伍共享的奉献种类及当前层数。"""

    kind: DedicationKind
    layers: int = Field(strict=True, ge=0, le=99)


class DedicationSnapshot(Frozen):
    """行动前队伍奉献快照。缺少整个快照表示未知，空列表表示已确认无层数。"""

    counts: tuple[DedicationCount, ...] = ()

    @model_validator(mode="after")
    def unique_kinds(self) -> Self:
        if len({item.kind for item in self.counts}) != len(self.counts):
            raise ValueError("奉献快照同一类型不能重复")
        return self

    def layers(self, kind: str) -> int:
        return next((item.layers for item in self.counts if item.kind == kind), 0)


class Provenance(Frozen):
    """来源文本和版本随定义一起冻结，不读取旧的人工规则。"""

    source_key: Key
    description: str = Field(min_length=1, max_length=2000, description="本次采集的原文")
    basis: SkillBasis | None = None
    topics: tuple[str, ...] = ()


class Definition(Frozen):
    """资料可先收录，未完成或不确定的分支必须明确列出。"""

    kind: Source
    id: Key
    name: Identifier
    source: Identifier
    elf_ids: tuple[Key, ...] = ()
    branches: tuple[Branch, ...] = ()
    pending: tuple[Identifier, ...] = ()
    provenance: Provenance | None = None
    choices: tuple[SkillChoice, ...] = Field(
        default=(), max_length=1, description="技能二选一元数据"
    )

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if (self.kind == "trait") != bool(self.elf_ids):
            raise ValueError("仅特性需绑定精灵形态")
        basis = self.provenance.basis if self.provenance else None
        if self.kind == "trait" and basis:
            raise ValueError("特性不能携带技能基础面板")
        if self.choices and self.kind != "skill":
            raise ValueError("当前选择元数据仅支持技能，特性追加选择仍需独立建模")
        if (
            not self.branches
            and not self.pending
            and not (
                basis and basis.category in ("physical", "magic") and basis.hits and basis.power
            )
        ):
            raise ValueError("缺少规则或待处理说明")
        if len({b.key for b in self.branches}) != len(self.branches):
            raise ValueError("同一定义存在重复分支")
        for b in self.branches:
            if (b.listen == "actor") != (self.kind == "trait"):
                raise ValueError("特性只监听持有者，技能须指定技能槽")
            if self.kind == "trait" and b.target == "source_slot":
                raise ValueError("特性没有来源技能槽")
            if b.choice_id and not any(
                c.id == b.choice_id and any(o.id == b.choice_option for o in c.options)
                for c in self.choices
            ):
                raise ValueError("分支引用了未声明的选择或选项")
        if any(p not in self.pending for c in self.choices for o in c.options for p in o.pending):
            raise ValueError("选择选项待办必须同时保留在定义待办中")
        return self


class Adjustment(Frozen):
    """用稳定技能 ID 和分支键寻址，基础面板的分支键为空。"""

    skill_id: Key = Field(description="技能 ID")
    branch: Key | None = Field(default=None, description="操作分支键，基础面板为空")
    field: Key = Field(description="允许调整的数值字段")
    before: int = Field(strict=True, description="基线原值，分支修正可为负数")
    after: int = Field(strict=True, description="调整后整数值，范围由参数目录限定")

    @model_validator(mode="after")
    def nonnegative_basis(self) -> Self:
        if self.branch is None and min(self.before, self.after) < 0:
            raise ValueError("基础面板不能为负数")
        return self


class Tuning(Frozen):
    base_season: Key = Field(description="基线赛季")
    base_version: Key = Field(description="基线版本")
    base_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$", description="基线内容摘要")
    note: Identifier = Field(description="本次变更依据")
    changes: tuple[Adjustment, ...] = Field(min_length=1, max_length=4096, description="调整明细")


class CapabilityRequirement(Frozen):
    """规则包声明的内置能力依赖。

    ``id`` 当前与机制注册表中的 operation 对齐。以后如果一个能力包含多个
    operation，可以在注册表中增加稳定的能力别名，而不改变已有规则文件。
    """

    id: Key = Field(description="稳定能力 ID")
    revision: int = Field(strict=True, ge=1, description="能力协议版本")


class ExpectedChange(Frozen):
    """规则用例中预期的单条提案变化，允许已注册能力的带前缀值。"""

    field: Identifier
    value: int = Field(strict=True)
    unit: Key
    related_slots: tuple[Identifier, Identifier] | None = None


class ExpectedDecision(Frozen):
    """规则用例中预期的关键分支结果。"""

    definition_id: Key
    branch: Key
    phase: Phase
    status: Literal["proposed", "skipped", "unknown", "duplicate", "conflict"]
    target: Identifier | None = None
    change: ExpectedChange | None = None


class RuleTestVector(Frozen):
    """可重放的规则预演输入与精确决策预期。"""

    id: Key
    use: dict[str, object] = Field(description="符合 Use schema 的冻结行动输入")
    expected_decisions: tuple[ExpectedDecision, ...] = Field(
        description="按规则计划顺序列出全部决策，包含未知与跳过结果"
    )


class RuleSet(Frozen):
    format_version: Literal["battle-rules/1"]
    season: Key
    version: Key
    definitions: tuple[Definition, ...] = Field(min_length=1)
    package_id: Key | None = Field(default=None, description="可选的赛季规则包 ID")
    engine_min_version: str | None = Field(
        default=None, description="可选的最低后端版本，例如 0.1.0"
    )
    required_capabilities: tuple[CapabilityRequirement, ...] = Field(
        default=(), description="导入前必须满足的能力依赖"
    )
    test_vectors: tuple[RuleTestVector, ...] = Field(
        default=(), description="导入前必须通过的只读规则预演用例"
    )
    tuning: Tuning | None = Field(default=None, description="从基线派生的赛季数值微调")
    charge_selection: Literal["locked/1"] | None = Field(
        default=None, description="蓄力就绪只允许释放原招或由指定技能、特性改选"
    )

    def payload(self) -> dict:
        """保持无来源信息的旧版候选文件及其内容摘要不变。"""
        data = self.model_dump(mode="json")
        if self.tuning is None:
            del data["tuning"]
        if self.package_id is None:
            del data["package_id"]
        if self.engine_min_version is None:
            del data["engine_min_version"]
        if not self.required_capabilities:
            del data["required_capabilities"]
        if not self.test_vectors:
            del data["test_vectors"]
        if self.charge_selection is None:
            del data["charge_selection"]
        for row in data["definitions"]:
            if row["provenance"] is None:
                del row["provenance"]
            if not row["choices"]:
                del row["choices"]
            for branch in row["branches"]:
                for key in ("choice_id", "choice_option", "slot_positions"):
                    if branch[key] is None:
                        del branch[key]
        return data

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({(d.kind, d.id) for d in self.definitions}) != len(self.definitions):
            raise ValueError("定义 ID 重复")
        ids = [i for d in self.definitions for i in d.elf_ids]
        if len(set(ids)) != len(ids):
            raise ValueError("同一形态重复绑定特性")
        requirements = {(item.id, item.revision) for item in self.required_capabilities}
        if len(requirements) != len(self.required_capabilities):
            raise ValueError("规则包能力依赖重复")
        if len({item.id for item in self.test_vectors}) != len(self.test_vectors):
            raise ValueError("规则包测试用例 ID 重复")
        return self


class Slot(Frozen):
    """一次行动前冻结的技能槽事实。

    ``power`` 和 ``energy`` 保留技能槽当前可见值，来源标记决定它是否覆盖
    版本化技能基础值。未标记为运行时覆盖时，预演会回退到版本化基础值，再叠加
    本次传入的已确认永久成长。这样可以区分“没有覆盖”和“覆盖为 0”，也避免
    把实时槽值与预演成长重复叠加。旧的手工构造 ``Slot(power=...)`` 默认视为
    静态事实，保持历史规则测试和旧预演记录的兼容性。
    """

    slot_id: Identifier
    skill_id: Identifier
    power: int | None = Field(default=None, ge=0, strict=True)
    energy: int | None = Field(default=None, ge=0, strict=True)
    power_is_runtime: bool = Field(default=False, strict=True)
    energy_is_runtime: bool = Field(default=False, strict=True)
    confirmed: bool = Field(strict=True)


class TransmissionSlot(Frozen):
    """回合开始时用于传动预演的技能槽快照。

    传动只改变本场技能槽顺序，不改变技能本身的永久强化归属。层数必须由
    技能描述、特性或玩家已确认的局内事实提供，缺失时调用方应保持未知。
    """

    slot_id: Identifier
    skill_id: Identifier
    layers: int = Field(strict=True, ge=0, le=99)
    locked: bool = Field(default=False, strict=True, description="主轴或其他规则锁定此槽位")


class TransmissionSnapshot(Frozen):
    """四个携带技能槽在一个回合开始时的传动输入。"""

    slots: tuple[TransmissionSlot, ...]
    main_axis_slot_id: Identifier | None = Field(default=None, description="主轴固定槽位")

    @model_validator(mode="after")
    def validate_slots(self) -> Self:
        if len(self.slots) != 4:
            raise ValueError("传动预演必须提供四个技能槽")
        if len({slot.slot_id for slot in self.slots}) != 4:
            raise ValueError("传动预演技能槽不能重复")
        if self.main_axis_slot_id and self.main_axis_slot_id not in {
            slot.slot_id for slot in self.slots
        }:
            raise ValueError("主轴槽位不存在")
        fixed_ids = {slot.slot_id for slot in self.slots if slot.locked}
        if self.main_axis_slot_id:
            fixed_ids.add(self.main_axis_slot_id)
        if len(fixed_ids) > 1:
            raise ValueError("当前只支持一个主轴固定槽位")
        return self


class ActiveEffect(Frozen):
    effect_id: Identifier
    layers: int = Field(ge=0, strict=True)


class Fact(Frozen):
    """一条已确认结果。多段攻击的每次施加须用不同记录 ID，重试沿用原 ID。"""

    event_id: Identifier
    turn: int = Field(strict=True, ge=1)
    actor_id: Identifier
    target_id: Identifier | None = None
    target_side: Side | None = Field(default=None, description="实际受影响阵营，印记归属阵营")
    kind: Literal["effect_added", "energy_spent", "skill_used"]
    subject: Key | None = None
    amount: int = Field(strict=True, gt=0)

    @model_validator(mode="after")
    def check_fact(self) -> Self:
        if (self.kind == "energy_spent") != (self.subject is None):
            raise ValueError("施加和技能事实需要定义 ID，能量只记录实付值")
        if self.kind == "effect_added" and self.target_id is None:
            raise ValueError("缺少实际状态目标")
        if self.kind == "skill_used" and self.amount != 1:
            raise ValueError("一次确认使用只计一次")
        return self


class History(Frozen):
    """由调用方从行动前的有效事件生成。缺失维度不能按零处理。"""

    battle_id: Identifier
    turn: int = Field(strict=True, ge=1)
    complete: tuple[Literal["effect_added", "energy_spent", "skill_used"], ...]
    facts: tuple[Fact, ...]
    incomplete_subjects: tuple[Key, ...] = Field(
        default=(), description="来源或新增层数不明的状态，仅挂起相应计数"
    )

    @model_validator(mode="after")
    def check_events(self) -> Self:
        seen = {}
        for fact in self.facts:
            if fact.turn > self.turn:
                raise ValueError("历史包含未来回合")
            if seen.setdefault(fact.event_id, fact) != fact:
                raise ValueError("同一历史事件有冲突结果")
        return self


class ChargeContext(Frozen):
    """已确认的蓄力和释放事实，准备来自原有状态实例。"""

    turn: int = Field(strict=True, ge=1, description="本次行动所在回合")
    ready_skill_id: Identifier | None = None
    started_turn: int | None = Field(
        default=None, strict=True, ge=1, description="实际进入蓄力的回合"
    )
    bypass: bool = Field(default=False, strict=True, description="已有免蓄力效果或已确认达成条件")
    outcome: Literal["success", "interrupted", "defeated"] | None = None
    received_attack: bool | None = Field(
        default=None,
        strict=True,
        description="蓄力期间是否确认受到一次攻击，连击只记录被选中的一段",
    )
    received_attack_power: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="蓄力期间选定受击段的最终技能威力，需包含敌方增益和减益",
    )

    @model_validator(mode="after")
    def validate_ready(self) -> Self:
        if bool(self.ready_skill_id) != bool(self.started_turn):
            raise ValueError("蓄力准备必须同时提供技能与回合")
        if self.started_turn and self.started_turn > self.turn:
            raise ValueError("准备回合不能晚于当前回合")
        if self.received_attack is False and self.received_attack_power is not None:
            raise ValueError("未受到攻击时不能提供受击技能威力")
        if self.received_attack_power is not None and self.received_attack is not True:
            raise ValueError("受击技能威力需要同时确认蓄力期间受到攻击")
        return self


class EntryContext(Frozen):
    """相对行动时点的最近入场。首回合与可延长的迸发资格分开计算。"""

    entry_turn: int = Field(ge=0, strict=True, description="最近一次入场回合")
    entry_event_id: Identifier | None = Field(default=None, description="首发或换入事件 ID")
    entry_reason: Literal["initial", "switch", "return", "state_fallback"] = Field(
        description="首发、换入、返场或兼容旧状态"
    )
    elapsed_turns: int = Field(ge=0, strict=True, description="从入场起已过的回合数")

    def within(self, turns: int = 1) -> bool:
        return self.elapsed_turns < turns


class ElementUses(Frozen):
    """按标准系别聚合的整招完成次数。"""

    element: Key
    count: int = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def valid_element(self) -> Self:
        if self.element not in ELEMENT_ALIASES.values():
            raise ValueError("出招历史需要标准系别")
        return self


class ActionFacts(Frozen):
    """行动前的条件依据。缺失不等于零，先后手以实际行动为准。"""

    entry_actions: int | None = Field(
        default=None, strict=True, ge=0,
        description="本次入场后已完成行动数，额外使用和连击不重复计数",
    )

    entry_skill_elements: tuple[Key, Key, Key, Key] | None = Field(
        default=None, description="本次换入时已确认的四槽系别"
    )
    opponent_skill_elements: tuple[Key, Key, Key, Key] | None = Field(
        default=None, description="对方出招时的四槽系别"
    )
    opponent_skill_costs: tuple[Annotated[int, Field(strict=True, ge=0)], ...] | None = Field(
        default=None, min_length=4, max_length=4, description="对方四槽各自修正后非负单次费用"
    )
    previous_elements: tuple[Key, ...] | None = Field(
        default=None, description="上一回合双方实际成功出招系别，存在未确认出招则未知"
    )
    skill_category: Literal["physical", "magic", "defense", "status"] | None = Field(
        default=None, description="出招时实际技能类别"
    )
    base_energy_cost: int | None = Field(
        default=None, ge=0, strict=True, description="技能原始费用"
    )
    turn_energy_spent: int | None = Field(
        default=None, ge=0, strict=True, description="本回合实际耗能"
    )
    turn_focus_count: int | None = Field(
        default=None, ge=0, strict=True, description="本回合聚能次数"
    )
    actor_hp_percent: float | None = Field(default=None, ge=0, le=100, strict=True)
    actor_cute_layers: int | None = Field(default=None, ge=0, strict=True, description="自身萌化层")
    actor_elements: tuple[str, ...] | None = Field(default=None, description="当前形态系别")
    skill_name: str | None = Field(default=None, description="本次出招名，供指定招式特性使用")
    actor_energy: int | None = Field(default=None, ge=0, strict=True, description="行动前己方能量")
    team_element_uses: tuple[ElementUses, ...] | None = Field(
        default=None, description="入场前同方完成出招的系别和次数，空元组代表已确认零次"
    )
    actor_entry_mana: int | None = Field(
        default=None, ge=0, le=4, strict=True, description="本次入场时己方队伍魔力"
    )
    opponent_entry_mana: int | None = Field(
        default=None, ge=0, le=4, strict=True, description="本次入场时对方队伍魔力"
    )
    unit_energy_cost: int | None = Field(
        default=None, ge=0, strict=True, description="增减费后单次费用，不乘额外使用次数"
    )
    actor_alive_after_use: bool | None = Field(
        default=None, strict=True, description="技能结算后行动方是否仍存活"
    )
    opponent_hp_percent: float | None = Field(default=None, ge=0, le=100, strict=True)
    opponent_switched: bool | None = Field(default=None, strict=True, description="敌方本回合换宠")
    order: Literal["first", "last"] | None = Field(default=None, description="本次攻击的实际先后")
    previous_status: bool | None = Field(
        default=None, strict=True, description="上回合用过状态技能"
    )
    previous_response: bool | None = Field(default=None, strict=True, description="上回合成功应对")
    weather: tuple[Key, ...] | None = Field(default=None, description="当前天气，空元组表示无天气")
    opponent_marks: tuple[ActiveEffect, ...] | None = Field(
        default=None, description="敌方阵营的印记，独立于场上精灵状态"
    )
    debuff_layers: int | None = Field(
        default=None, strict=True, ge=0, description="已确认自身减益层数"
    )
    actor_skill_costs: tuple[Annotated[int, Field(strict=True, ge=0)], ...] | None = Field(
        default=None, min_length=4, max_length=4, description="本方当前四槽非负单次费用"
    )
    defeated_allies: int | None = Field(
        default=None, strict=True, ge=0, description="出招时本方已记录力竭数"
    )
    defeated_opponents: int | None = Field(
        default=None, strict=True, ge=0, description="敌方力竭数"
    )
    opponent_defeated: bool | None = Field(
        default=None, strict=True, description="本次已确认是否击败当前敌方精灵"
    )
    external_cost_delta: int | None = Field(
        default=None, strict=True, description="已核实的外部能耗修正，不含本技能成长和条件减费"
    )
    opponent_form_id: Identifier | None = Field(default=None, description="受击当时的敌方形态")
    received_damage_hits: int | None = Field(
        default=None,
        strict=True,
        ge=0,
        description="整招实际造成正伤害的段数，未确认不按理论连击推算",
    )
    received_skill_attack: bool | None = Field(
        default=None,
        strict=True,
        description="本次是否确认受到一次技能攻击。调用方按整次技能提供，连击不重复提交",
    )
    actor_energy_empty_after_use: bool | None = Field(
        default=None,
        strict=True,
        description="本次支付后行动方能量是否确认耗尽",
    )
    actor_energy_empty_at_turn_end: bool | None = Field(
        default=None,
        strict=True,
        description="回合结束时行动方能量是否确认归零",
    )
    actor_dealt_super_effective: bool | None = Field(
        default=None,
        strict=True,
        description="本次攻击是否确认造成属性克制伤害",
    )
    entry: EntryContext | None = Field(default=None, description="行动前冻结的本次入场事实")
    attack_skill: bool | None = Field(default=None, strict=True, description="本招是否攻击技能")
    burst_active: bool | None = Field(
        default=None,
        strict=True,
        description="本次行动是否满足迸发时限，包含连续负荷延长",
    )


class ChoiceSelection(Frozen):
    """已确认的一组选项及结果。缺少 choices 与明确未选项区分。"""

    choice_id: Key
    option_id: Key


class OpponentAction(Frozen):
    """当前被应对的敌方技能。蓄力不是可被技能打断的行动。"""

    action_id: Identifier
    skill_id: Identifier
    slot_id: Identifier | None = Field(default=None, description="技能所在运行时槽位，用于冷却定位")
    category: Literal["physical", "magic", "defense", "status"]
    energy_paid: int = Field(strict=True, ge=0, description="本次实际支付能量，供截拳读取")
    is_charge: bool = Field(default=False, strict=True, description="目标是否仍处于蓄力阶段")
    confirmed: bool = Field(strict=True, description="已确认这是正在被应对的技能")
    interrupted: bool | None = Field(
        default=None, strict=True, description="打断是否实际成功，未知与失败分开记录"
    )

    @model_validator(mode="after")
    def validate_interrupt_result(self) -> Self:
        if self.interrupted is not None and not self.confirmed:
            raise ValueError("未确认的敌方行动不能记录打断结果")
        if self.interrupted is True and self.is_charge:
            raise ValueError("蓄力过程不可被打断")
        return self


class PreDamageEffect(Frozen):
    """本次技能伤害前的实际施加结果，零层明确表示施加未成功。"""

    season: Key = Field(description="提出施加请求的赛季")
    version: Key = Field(description="提出施加请求的候选版本")
    definition_digest: str = Field(pattern=r"^[a-f0-9]{64}$", description="来源技能定义摘要")
    event_id: Identifier = Field(description="实际施加或失败尝试的事件 ID")
    battle_id: Identifier
    action_id: Identifier
    use_index: int = Field(strict=True, ge=1)
    turn: int = Field(strict=True, ge=1)
    actor_id: Identifier
    target_id: Identifier
    slot_id: Identifier
    skill_id: Key
    effect_id: Key
    requested_layers: int = Field(strict=True, gt=0)
    added_layers: int = Field(strict=True, ge=0)

    @model_validator(mode="after")
    def bounded_result(self) -> Self:
        if self.added_layers > self.requested_layers:
            raise ValueError("伤害前实际新增层数不能超过本次请求")
        return self


class ResponseProgress(Frozen):
    """原精灵原特性的整局应对进度，离场不会清零。"""

    battle_id: Identifier
    owner_id: Identifier
    trait_id: Key
    count: int = Field(strict=True, ge=0, description="本次技能之前的合格应对次数")
    transformed: bool = Field(strict=True, description="本局是否已经完成该特性的变身")


class BurstEffectFact(Frozen):
    """已实际触发的单项迸发。继承监听和雷暴按种类加费本身不进入历史。"""

    battle_id: Identifier
    side: Side
    event_id: Identifier
    action_id: Identifier
    use_index: int = Field(strict=True, ge=1)
    turn: int = Field(strict=True, ge=1)
    actor_id: Identifier
    form_id: Identifier
    source_kind: Source
    source_id: Key
    branch: Key
    definition_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    field: Literal["power", "energy", "use_count", "opponent_energy_cost"]
    value: int = Field(strict=True)

    @model_validator(mode="after")
    def nonzero_effect(self) -> Self:
        if self.value == 0:
            raise ValueError("零增量不注册为已触发的迸发种类")
        return self


class BurstHistory(Frozen):
    """本次行动前的队伍共享历史。完整空表表示零种，缺失或不完整均为未知。"""

    season: Key
    version: Key
    battle_id: Identifier
    side: Side
    action_id: Identifier
    use_index: int = Field(strict=True, ge=1)
    turn: int = Field(strict=True, ge=1)
    complete: bool = Field(strict=True)
    effects: tuple[BurstEffectFact, ...] = ()

    @model_validator(mode="after")
    def consistent_events(self) -> Self:
        seen = {}
        for fact in self.effects:
            identity = (fact.action_id, fact.use_index, fact.turn, fact.actor_id, fact.form_id)
            if seen.setdefault(fact.event_id, identity) != identity:
                raise ValueError("同一实际迸发事件的行动、精灵或回合互相冲突")
        return self


class StepInheritance(Frozen):
    """踏雷只冻结本招实际获得的迸发，不把全部候选当作已选。"""

    entry_id: Identifier
    skill_id: Key
    mode: Literal["manual", "all"]
    choice_event_id: Identifier | None = None
    history: BurstHistory

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        if self.mode == "manual" and self.history.effects:
            if len(self.history.effects) != 1 or not self.choice_event_id:
                raise ValueError("踏雷普通继承只能使用一条有局内确认来源的结果")
        if self.mode == "all" and self.choice_event_id:
            raise ValueError("踏雷应对成功不接受随机分配")
        return self


class ThreatAssessment(Frozen):
    """局内确认的致命威胁及哨兵本次入场进度，不把热门推荐当作已知招式。"""

    battle_id: Identifier
    owner_id: Identifier
    trait_id: Key
    entry_event_id: Identifier
    turn: int = Field(strict=True, ge=1)
    lethal_threat: bool | None = Field(default=None, strict=True)
    activated_this_entry: bool | None = Field(default=None, strict=True)


class GrantSource(Frozen):
    """行动时仍有效的外部技能授予来源，由事件快照确认，不从当前数据库回读。"""

    battle_id: Identifier
    owner_id: Identifier
    form_id: Identifier
    side: Side
    trait_id: Key
    entry_event_id: Identifier
    definition_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    active: bool = Field(strict=True, description="本次快照中该来源授予是否仍有效")


class BuffGain(Frozen):
    """一次真实新增的增益，复制派生事件携带标记以阻断双边递归。"""

    event_id: Identifier
    target_id: Identifier
    effect_id: Key
    layers: int = Field(strict=True, ge=0)
    category: Literal["ordinary_buff", "protected_buff", "negative", "mark"]
    mirrored: bool = Field(strict=True)
    remaining_turns: int | None = Field(default=None, strict=True, ge=0)
    remaining_uses: int | None = Field(default=None, strict=True, ge=0)


class EntrySkillCopy(Frozen):
    """确认为空的技能槽与敌方最近实际技能，未知槽不能列入空槽。"""

    battle_id: Identifier
    actor_id: Identifier
    entry_event_id: Identifier
    empty_slot_ids: tuple[Identifier, ...] = Field(max_length=4)
    slot_order: tuple[Identifier, Identifier, Identifier, Identifier]
    opponent_id: Identifier
    last_event_id: Identifier
    last_skill_id: Key
    turn: int = Field(strict=True, ge=1)


class Use(Frozen):
    """冻结一次使用前的事实。相同使用的多段伤害、重试与补录共用 use_index。"""

    battle_id: Identifier
    action_id: Identifier
    use_index: int = Field(default=1, ge=1, strict=True)
    hit_index: int | None = Field(
        default=None, ge=1, le=99, strict=True, description="本次命中的连击段"
    )
    hit_count: int | None = Field(
        default=None, ge=1, le=99, strict=True, description="已确定的总段数"
    )
    hit_result: Literal["connected", "blocked", "missed", "unknown"] | None = Field(
        default=None, description="当前段实际结果；逐段效果只在确认命中时提出"
    )
    hit_damage: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="本段确认造成的实际伤害，用于按伤害结算的附加效果",
    )
    damage_reduced: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="本段实际减免的伤害，用于逐段减伤转治疗等效果",
    )
    skill_completion: Literal["completed", "interrupted", "unknown"] | None = Field(
        default=None,
        description="整次技能的结算事实；完成、被打断或未知。缺失时按未知处理",
    )
    target_poison_immunity: bool | None = Field(
        default=None,
        strict=True,
        description="目标对中毒的已确认免疫事实；缺失时未知",
    )
    side: Side
    actor_id: Identifier
    form_id: Identifier
    opponent_id: Identifier | None = None
    opponent_action: OpponentAction | None = Field(
        default=None, description="响应技能时正在被应对的敌方技能事实"
    )
    choices: tuple[ChoiceSelection, ...] | None = Field(
        default=None, description="实际选择的规则分支；空元组表示确认没有选择"
    )
    burst_history: BurstHistory | None = Field(
        default=None, description="本次行动前冻结的同队已触发迸发历史，不读取当前数据库替代"
    )
    step_inheritance: StepInheritance | None = Field(
        default=None, description="本次攻击在踏雷返场后获得的已确认迸发及来源"
    )
    threat_assessment: ThreatAssessment | None = Field(
        default=None, description="预警、先知和哨兵的人工威胁事实与入场内激活状态"
    )
    grant_sources: tuple[GrantSource, ...] | None = Field(
        default=None, description="其他精灵提供且本次仍有效的技能授予来源"
    )
    morphed_slots: tuple[Identifier, ...] = Field(
        default=(), description="当前仍在等待使用一次后恢复的巧变槽，不再次触发巧变"
    )
    buff_gain: BuffGain | None = Field(
        default=None, description="衡量监听的真实新增增益，保留原期限及复制派生标记"
    )
    entry_skill_copy: EntrySkillCopy | None = Field(
        default=None, description="翻垃圾桶的空槽与最近实际敌方出招事实"
    )
    used_slot: Identifier | None = None
    used_slot_position: int | None = Field(
        default=None, ge=0, le=4, strict=True,
        description="出招时真实槽序 1 至 4，0 表示未知，旧快照未提供时沿用原顺序",
    )
    trigger: Literal[
        "skill",
        "entry",
        "exit",
        "opponent_exit",
        "turn_end",
        "turn_start",
        "leader_activation",
        "battle_start",
        "reaction",
        "incoming_attack",
    ] = "skill"
    charge: ChargeContext | None = None
    rule_facts: RuleFacts | None = Field(
        default=None, description="当前事件冻结的扩展机制指标，缺失保持未知"
    )
    reaction: ReactionFact | None = Field(
        default=None, description="已确认的受击或恢复等结果事件，仅 reaction 触发使用"
    )
    lethal_damage: LethalDamageFact | None = Field(
        default=None, description="独立伤害事件的保命事实，只有 incoming_attack 触发使用",
    )
    trait_profile: TraitProfileFact | None = Field(
        default=None, description="当前入场的特性选择结果，缺失保持未知，不自动抽签",
    )
    conditions: ActionFacts | None = None
    dedications: DedicationSnapshot | None = Field(
        default=None, description="双方行动前的己方队伍共享奉献层数，缺失时为未知"
    )
    opponent_energy: int | None = Field(default=None, strict=True, ge=0, description="敌方实际能量")
    element: str | None = None
    slots: tuple[Slot, ...]
    confirmed: bool = Field(strict=True)
    opponent_effects: tuple[ActiveEffect, ...] | None = None
    history: History | None = None
    response: ResponseOutcome | None = Field(
        default=None, description="获确认的应对结果，未知保持为空"
    )
    dispelled_actor_marks: int | None = Field(
        default=None, ge=0, strict=True, description="本次实际驱散的己方印记层数，未知时不可奖励"
    )
    dispelled_opponent_marks: int | None = Field(
        default=None, ge=0, strict=True, description="本次确实驱散的敌方印记层数，未知时不可奖励"
    )
    confirmed_effects: tuple[Fact, ...] = Field(
        default=(), description="本次使用实际产生的施加结果，独立于使用前历史和请求层数"
    )
    pre_damage_effects: tuple[PreDamageEffect, ...] = Field(
        default=(), description="伤害前已确认的施加尝试，新增零层与尚未确认严格区分"
    )
    response_progress: ResponseProgress | None = Field(
        default=None, description="原精灵原特性的整局应对计数，切换保留，不按入场重置"
    )
    transmission: TransmissionSnapshot | None = Field(
        default=None, description="可选的回合开始传动快照，缺失表示未录入传动事实"
    )

    @model_validator(mode="after")
    def validate_slots(self) -> Self:
        if self.grant_sources:
            seen_sources = set()
            for source in self.grant_sources:
                key = (source.owner_id, source.trait_id)
                if source.battle_id != self.battle_id or key in seen_sources:
                    raise ValueError("技能授予来源跨对局或重复")
                if ((source.owner_id == self.actor_id and source.side != self.side)
                        or (source.owner_id == self.opponent_id and source.side == self.side)):
                    raise ValueError("技能授予来源阵营与行动双方矛盾")
                seen_sources.add(key)
        if self.buff_gain and (
            self.trigger != "reaction" or not self.reaction
            or self.buff_gain.event_id != self.reaction.event_id
            or self.buff_gain.target_id != self.opponent_id
            or self.reaction.subject != "opponent"
            or self.reaction.kind != "ordinary_buff_gained"
            or self.reaction.subject_id != self.buff_gain.target_id
        ):
            raise ValueError("镜像增益事实须绑定当前敌方实际新增事件")
        if self.entry_skill_copy:
            fact = self.entry_skill_copy
            occupied = {s.slot_id for s in self.slots}
            empty = set(fact.empty_slot_ids)
            entry = self.conditions.entry if self.conditions else None
            if (self.trigger != "entry" or not entry
                    or (fact.battle_id, fact.actor_id, fact.opponent_id)
                    != (self.battle_id, self.actor_id, self.opponent_id)
                    or fact.entry_event_id != entry.entry_event_id
                    or not self.history or fact.turn > self.history.turn
                    or len(empty) != len(fact.empty_slot_ids) or empty & occupied
                    or len(empty | occupied) != 4
                    or len(set(fact.slot_order)) != 4
                    or set(fact.slot_order) != empty | occupied
                    or any(not s.confirmed for s in self.slots)):
                raise ValueError("入场复制需要本次入场、真实敌方出招与完整四槽的占用或空置事实")
            actual = [f for f in self.history.facts
                      if f.kind == "skill_used" and f.actor_id == self.opponent_id]
            if ("skill_used" not in self.history.complete or not actual
                    or (actual[-1].event_id, actual[-1].subject, actual[-1].turn)
                    != (fact.last_event_id, fact.last_skill_id, fact.turn)
                    or any(f.turn > fact.turn for f in actual)):
                raise ValueError("入场复制的最近敌方技能不符合完整的实际出招历史")
        if (len(set(self.morphed_slots)) != len(self.morphed_slots)
                or set(self.morphed_slots) - {s.slot_id for s in self.slots}):
            raise ValueError("巧变中的槽位必须唯一且仍存在")
        if self.response_progress and (
            self.response_progress.battle_id != self.battle_id
            or self.response_progress.owner_id != self.actor_id
        ):
            raise ValueError("应对变身进度不属于本局当前精灵")
        if self.pre_damage_effects:
            if self.trigger != "skill" or not self.confirmed or not self.history:
                raise ValueError("伤害前施加结果需要已确认技能和本次回合历史")
            slot = next((s for s in self.slots if s.slot_id == self.used_slot), None)
            seen_events, seen_effects = set(), set()
            for result in self.pre_damage_effects:
                if (not slot or not slot.confirmed or result.battle_id != self.battle_id
                        or result.action_id != self.action_id or result.use_index != self.use_index
                        or result.actor_id != self.actor_id or result.target_id != self.actor_id
                        or result.turn != self.history.turn or result.slot_id != self.used_slot
                        or result.skill_id != slot.skill_id):
                    raise ValueError("伤害前施加结果与本次使用的来源或目标不符")
                if (result.event_id in seen_events or result.effect_id in seen_effects
                        or any(f.event_id == result.event_id for f in self.history.facts)):
                    raise ValueError("伤害前施加结果重复或已经混入行动前历史")
                for fact in self.confirmed_effects:
                    if fact.event_id == result.event_id and (
                        fact.subject != result.effect_id or fact.target_id != result.target_id
                        or fact.amount != result.added_layers
                    ):
                        raise ValueError("伤害前施加结果与实际施加记录矛盾")
                seen_events.add(result.event_id)
                seen_effects.add(result.effect_id)
        if self.trait_profile and self.trait_profile.owner_id != self.actor_id:
            raise ValueError("特性选择结果必须属于当前持有者")
        if self.lethal_damage and (
            self.trigger != "incoming_attack" or self.lethal_damage.owner_id != self.actor_id
        ):
            raise ValueError("致命伤害事实必须属于当前受击者并使用 incoming_attack 触发")
        if self.reaction and (
            self.trigger != "reaction" or self.reaction.owner_id != self.actor_id
        ):
            raise ValueError("结果事件必须属于当前监听者且使用 reaction 触发")
        if self.reaction and self.reaction.subject == "opponent" and not self.opponent_id:
            raise ValueError("敌方结果事件必须明确敌方精灵")
        if self.reaction and self.reaction.subject_id is not None:
            expected = self.actor_id if self.reaction.subject == "actor" else self.opponent_id
            if self.reaction.subject_id != expected:
                raise ValueError("结果事件的精灵身份与当前冻结目标不一致")
        if self.rule_facts:
            from app.battle_engine.conditions import MissingFact
            from app.battle_engine.rule_facts import metric_value

            legacy = self.model_copy(update={"rule_facts": None})
            for row in self.rule_facts.values:
                try:
                    actual = metric_value(legacy, row.metric)
                except MissingFact:
                    continue
                if row.value != actual:
                    raise ValueError(f"扩展指标 {row.metric} 与既有快照矛盾")
        if (self.hit_index is not None) != (self.hit_count is not None):
            raise ValueError("逐段结算必须同时提供当前段数和总段数")
        if self.hit_index is not None and self.hit_index > self.hit_count:
            raise ValueError("当前连击段不能超过总段数")
        if self.hit_result is not None and self.hit_index is None:
            raise ValueError("逐段结果必须同时指定当前段数和总段数")
        if self.hit_damage is not None and self.hit_result != "connected":
            raise ValueError("本段实际伤害只能在已确认命中后录入")
        if self.damage_reduced is not None and self.hit_result not in ("connected", "blocked"):
            raise ValueError("本段实际减免伤害需要确认命中或防御挡下")
        if (
            self.skill_completion == "completed"
            and self.hit_index is not None
            and self.hit_index != self.hit_count
        ):
            raise ValueError("整招完成只能标记在最后一段")
        if self.trigger != "skill" and self.hit_index is not None:
            raise ValueError("非技能事件不能指定连击段")
        if self.trigger != "skill" and self.skill_completion is not None:
            raise ValueError("非技能事件不能提供技能完成结果")
        if self.threat_assessment:
            fact = self.threat_assessment
            entry = self.conditions.entry if self.conditions else None
            if (not self.history or not entry
                    or (fact.battle_id, fact.owner_id, fact.turn, fact.entry_event_id)
                    != (self.battle_id, self.actor_id, self.history.turn, entry.entry_event_id)):
                raise ValueError("致命威胁必须绑定当前精灵、本回合及有效入场")
        step = self.step_inheritance
        if step and (
            not self.conditions or self.conditions.attack_skill is not True
            or not any(s.slot_id == self.used_slot and s.skill_id == step.skill_id
                       and s.confirmed for s in self.slots)
        ):
            raise ValueError("踏雷继承必须绑定本次已确认的攻击技能")
        for frozen in (self.burst_history, step.history if step else None):
            if not frozen:
                continue
            if (self.trigger != "skill" or not self.history
                    or (frozen.battle_id, frozen.side, frozen.action_id,
                        frozen.use_index, frozen.turn)
                    != (self.battle_id, self.side, self.action_id,
                        self.use_index, self.history.turn)):
                raise ValueError("迸发历史必须冻结在同一对局阵营的本次技能之前")
            for effect in frozen.effects:
                if ((effect.battle_id, effect.side) != (self.battle_id, self.side)
                        or effect.turn > frozen.turn
                        or effect.action_id == self.action_id
                        and (effect.turn != frozen.turn or effect.actor_id != self.actor_id
                             or effect.use_index >= self.use_index)):
                    raise ValueError("迸发历史混入其他对局、阵营或本次及未来使用")
        if self.history and self.history.battle_id != self.battle_id:
            raise ValueError("引用了其他对局的事实")
        if self.opponent_action and not self.opponent_id:
            raise ValueError("被应对技能需要对应的敌方精灵")
        if self.trigger == "opponent_exit" and (
            self.opponent_id is None or self.opponent_id == self.actor_id
        ):
            raise ValueError("敌方离场事件需要明确且不同于持有者的敌方精灵")
        if self.choices and len({item.choice_id for item in self.choices}) != len(self.choices):
            raise ValueError("同一行动不能重复提交同一选择")
        if self.confirmed_effects:
            if not self.history or not self.confirmed:
                raise ValueError("实际施加结果需要已确认行动和行动前历史")
            seen = {f.event_id for f in self.history.facts}
            for f in self.confirmed_effects:
                if (
                    f.kind != "effect_added"
                    or f.actor_id != self.actor_id
                    or f.turn != self.history.turn
                    or f.event_id in seen
                ):
                    raise ValueError("本次施加结果与行动或历史不符")
                seen.add(f.event_id)
        ids = {s.slot_id for s in self.slots}
        if len(ids) != len(self.slots) or (self.trigger == "skill" and self.used_slot not in ids):
            raise ValueError("技能槽重复或实际使用的技能槽不存在")
        if self.trigger != "skill" and (self.used_slot or self.charge or self.confirmed_effects):
            raise ValueError("非技能触发不能提供使用中的技能或蓄力结果")
        if self.charge and self.history and self.charge.turn != self.history.turn:
            raise ValueError("蓄力与历史必须属于同一回合")
        return self
