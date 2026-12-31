"""
战斗事件 Schema 定义模块。

本模块定义通用战斗事件和伤害事件的输入/输出结构。第一阶段以手动录入为主，
伤害公式尚未确认，因此伤害事件只负责记录事实、创建快照并返回公式占位状态。
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.enums import DamageDisplayType
from app.schemas.common import ORMBase

SkillCompletion = Literal["completed", "interrupted", "unknown"]
HitResult = Literal["connected", "blocked", "missed", "unknown"]


class BattleEventCreate(BaseModel):
    """
    战斗事件创建请求 Schema。

    用于创建通用战斗事件。具体事件详情可写入 payload_json，或通过更专门的
    端点创建，例如 /damage-events。\n
    Attributes:
        turn_number: 发生回合。
        event_type: 事件类型。
        actor_side: 行动方阵营。
        actor_elf_id: 行动方精灵 ID。
        target_side: 目标方阵营。
        target_elf_id: 目标方精灵 ID。
        skill_id: 关联技能 ID。
        skill_confirmed: 技能是否已确认。
        snapshot_id: 关联快照 ID。
        source: 事件来源。
        recognition_confidence: 识别可信度。
        manual_override: 是否被手动覆盖。
        payload_json: 附加数据 JSON 字符串。
        notes: 备注。
    """

    turn_number: int = Field(..., description="回合数")
    action_order: int | None = Field(default=None, description="同一回合内的人工排序号")
    event_type: str = Field(..., description="事件类型")
    actor_side: str | None = Field(default=None, description="行动方阵营")
    actor_elf_id: str | None = Field(default=None, description="行动方精灵 ID")
    target_side: str | None = Field(default=None, description="目标方阵营")
    target_elf_id: str | None = Field(default=None, description="目标方精灵 ID")
    skill_id: str | None = Field(default=None, description="技能 ID")
    skill_confirmed: bool = Field(default=False, description="技能是否已确认")
    snapshot_id: str | None = Field(default=None, description="快照 ID")
    source: str = Field(default="manual_input", description="事件来源")
    recognition_confidence: float | None = Field(default=None, description="识别可信度")
    manual_override: bool = Field(default=False, description="是否手动覆盖")
    corrected_event_id: str | None = Field(default=None, description="当前事件修正的历史事件 ID")
    is_voided: bool = Field(default=False, description="当前事件是否已作废")
    payload_json: str | None = Field(
        default=None, description="mana_set 用 target_side 指定阵营，mana 为 0 至 4 的整数"
    )
    notes: str | None = Field(default=None, description="备注")


class BattleEventOut(ORMBase):
    """战斗事件输出 Schema。"""

    event_id: str
    battle_id: str
    turn_number: int
    action_order: int | None = None
    event_type: str
    actor_side: str | None = None
    actor_elf_id: str | None = None
    target_side: str | None = None
    target_elf_id: str | None = None
    skill_id: str | None = None
    skill_confirmed: bool
    snapshot_id: str | None = None
    source: str
    recognition_confidence: float | None = None
    manual_override: bool
    corrected_event_id: str | None = None
    is_voided: bool = False
    payload_json: str | None = Field(
        default=None,
        description=(
            "事件 JSON。技能事件可含 entry_context、扣能前的 skill_runtime.rule_input、"
            "completed_use、entry_damage_bonus、mana_losses、return_plan、trait_results。"
            "每条 mana_losses 保存 side、elf_id、hostile、direct、victim_trait、"
            "attacker_trait、base、victim_modifier、attacker_modifier 及合计 amount。"
            "首发和换入记录双方 entry_mana，回合末记录 scheduled_returns，返场记录 return_sources "
            "和 return_bonus，踏雷逐技能确认由 step_choice 事件记录。"
            "action_event_id 关联同次出招，attack_snapshot_id 保存使用前状态，"
            "skill_runtime.unit_energy_cost 为单次费用，end_turn_policy 保存结算次数及来源。"
            "S6 可含 s6_uses（逐次威力、段数与共鸣依据）、s6_effects（效果触发事实），"
            "completed_use.resonance_spent 为该行动实际消耗次数。"
        ),
    )
    notes: str | None = None


class SkillChoiceSelectionInput(BaseModel):
    """技能选择窗口提交的一项局内事实。"""

    choice_id: str = Field(min_length=1, max_length=128, description="选择分支 ID")
    option_id: str = Field(min_length=1, max_length=128, description="选中的选项 ID")


class SkillUseEventCreate(BaseModel):
    """专用技能使用事件输入。

    该结构会被 API 层转换成通用 `BattleEventCreate(event_type="skill_use")`，
    供现有 `EffectOperationExecutor` 执行 `effect_operations_json`。
    """

    turn_number: int | None = Field(default=None, description="发生回合，默认使用战斗当前回合")
    action_order: int | None = Field(default=None, description="同回合内的人工排序号")
    actor_side: str | None = Field(default=None, description="行动方阵营")
    actor_elf_id: str | None = Field(default=None, description="行动方精灵 ID")
    target_side: str | None = Field(default=None, description="目标方阵营")
    target_elf_id: str | None = Field(default=None, description="目标方精灵 ID")
    skill_id: str = Field(..., description="使用的技能 ID")
    responded_skill_id: str | None = Field(
        default=None, description="确认打断的对方技能 ID，未知时不推断冷却目标"
    )
    responded_skill_energy_cost: int | None = Field(
        default=None, ge=0, strict=True,
        description="玩家确认的被打断技能当次实际能耗，含增减费。未知不回退基础值，0 不回能",
    )
    observed_energy_cost: int | None = Field(
        default=None, ge=0, strict=True,
        description="出招横幅显示的单次费用，仅作核对，不覆盖结算费用",
    )
    skill_confirmed: bool = Field(default=True, description="技能是否已确认")
    skill_completion: SkillCompletion | None = Field(
        default=None,
        description="整次技能的结算事实；完成、被打断或未知。未确认时保持为空",
    )
    target_poison_immunity: bool | None = Field(
        default=None,
        description="中毒免疫以手动确认为先，未填按目标当时形态判断，形态不明保持未知",
    )
    actor_energy_empty_at_turn_end: bool | None = Field(
        default=None,
        description="回合末规则使用的事实：行动方能量是否确认归零",
    )
    hit_index: int | None = Field(
        default=None,
        ge=1,
        description="当前连击段，从 1 开始；填写后必须同时提供 hit_count",
    )
    hit_result: HitResult | None = Field(
        default=None,
        description="当前连击段结果；connected/blocked/missed/unknown",
    )
    hit_damage: int | None = Field(
        default=None,
        ge=0,
        description="当前命中段实际伤害，仅接受人工确认的实测数值",
    )
    damage_reduced: int | None = Field(
        default=None,
        ge=0,
        description="当前命中段实际减免的伤害，用于减伤转治疗等逐段效果",
    )
    hit_count: int | None = Field(
        default=None,
        ge=1,
        description="本次状态/辅助类技能的实际连击次数；手动填写优先于技能库规则",
    )
    charge_received_attack: bool | None = Field(
        default=None,
        description="蓄力期间是否确认受到一次攻击，连击只记录其中一段",
    )
    charge_received_attack_power: int | None = Field(
        default=None,
        ge=0,
        description="蓄力期间选定受击段的最终技能威力，需包含敌方增益和减益",
    )
    charge_release_outcome: Literal["success", "interrupted", "defeated"] | None = Field(
        default=None,
        description="蓄力行动结果；释放成功、释放过程被打断或行动方力竭",
    )
    combo_count_source: str | None = Field(
        default="manual_input",
        description="连击次数来源",
    )
    condition_flags: dict[str, bool] | None = Field(
        default=None,
        description="技能结构化操作的条件旗标，例如 response_defense_success",
    )
    manual_flags: dict[str, bool] | None = Field(
        default=None,
        description="人工标记旗标；保留给后续规则分支读取",
    )
    choices: list["SkillChoiceSelectionInput"] | None = Field(
        default=None,
        description="技能选择、随机结果、奉献重分配或焚尽巧变的局内确认结果",
    )
    notes: str | None = Field(default=None, description="备注")

    @model_validator(mode="after")
    def validate_hit_facts(self) -> "SkillUseEventCreate":
        """连击段和整招事实必须保持同一套边界。"""
        if self.responded_skill_energy_cost is not None and not self.responded_skill_id:
            raise ValueError("被打断技能实际能耗必须同时提供 responded_skill_id")
        if self.hit_index is not None:
            if self.hit_count is None:
                raise ValueError("hit_index 必须同时提供 hit_count")
            if self.hit_index > self.hit_count:
                raise ValueError("hit_index 不能大于 hit_count")
            if self.skill_completion == "completed" and self.hit_index != self.hit_count:
                raise ValueError("整招完成只能标记在最后一段")
        if self.hit_result is not None and self.hit_index is None:
            raise ValueError("hit_result 必须同时提供 hit_index")
        if self.hit_damage is not None:
            if self.hit_index is None or self.hit_count is None:
                raise ValueError("hit_damage 必须同时提供 hit_index 和 hit_count")
            if self.hit_result != "connected":
                raise ValueError("hit_damage 只能用于已确认命中的段")
        if self.damage_reduced is not None:
            if self.hit_index is None or self.hit_count is None:
                raise ValueError("damage_reduced 必须同时提供 hit_index 和 hit_count")
            if self.hit_result not in ("connected", "blocked"):
                raise ValueError("damage_reduced 需要确认命中或防御挡下")
        if self.charge_received_attack is False and self.charge_received_attack_power is not None:
            raise ValueError("未受到攻击时不能提供蓄力受击技能威力")
        if (
            self.charge_received_attack_power is not None
            and self.charge_received_attack is not True
        ):
            raise ValueError("蓄力受击技能威力需要同时确认受到攻击")
        if self.charge_release_outcome is not None and self.charge_release_outcome != "success":
            if self.charge_received_attack_power is not None:
                raise ValueError("蓄力未成功释放时不能录入释放威力依据")
        if self.choices is not None:
            choice_ids = [item.choice_id for item in self.choices]
            if len(choice_ids) != len(set(choice_ids)):
                raise ValueError("同一技能事件不能重复提交同一选择分支")
        return self


class DamageEventCreate(BaseModel):
    """
    伤害事件创建请求。

    三种伤害显示类型的校验规则：\n
    - single_damage：传 damage_value。攻击有受击后 HP 时可省略未知飘字。
    - visual_total_damage：必须传 final_total_damage_value；服务层会同步为 damage_value。
    - combo_repeated_damage：传 hit_count 和单段伤害。攻击有受击后 HP 时可省略未知飘字。

    伤害公式尚未完全确认；开启 sync_observation 时只会更新敌方实时面板估计。
    """

    responded_skill_id: str | None = Field(default=None, description="截拳应对的状态技能 ID")
    responded_skill_energy_cost: int | None = Field(
        default=None, ge=0, strict=True, description="被截拳打断的状态技能实际费用",
    )
    observed_energy_cost: int | None = Field(
        default=None, ge=0, strict=True,
        description="攻击出招横幅显示的单次费用，仅作核对，不覆盖结算费用",
    )
    choices: list[SkillChoiceSelectionInput] | None = Field(
        default=None, description="独立攻击首段的实际技能选择，补录沿用原行动",
    )
    charge_received_attack: bool | None = Field(
        default=None, description="独立录入释放伤害时确认蓄力期间是否受击",
    )
    charge_received_attack_power: int | None = Field(
        default=None, ge=0, strict=True, description="所选受击段计入增减益后的单段威力",
    )
    action_event_id: str | None = Field(
        default=None, min_length=1, description="本次出招的技能事件或独立伤害首段事件 ID"
    )
    skill_use_index: int | None = Field(
        default=None, strict=True, ge=1,
        description="关联行动内第几次使用技能，从 1 开始，独立于连击段",
    )
    new_action: bool = Field(default=False, description="同回合同招另一次独立使用，重新扣费")
    turn_number: int | None = Field(default=None, description="发生回合，默认使用战斗当前回合")
    attacker_side: str | None = Field(default=None, description="攻击方阵营")
    attacker_elf_id: str | None = Field(default=None, description="攻击方精灵 ID")
    defender_side: str | None = Field(default=None, description="防御方阵营")
    defender_elf_id: str | None = Field(default=None, description="防御方精灵 ID")
    skill_id: str | None = Field(default=None, description="技能 ID")
    skill_confirmed: bool = Field(default=False, description="技能是否确认")
    skill_completion: SkillCompletion | None = Field(
        default=None,
        description="整次技能的结算事实；完成、被打断或未知。未确认时保持为空",
    )
    target_poison_immunity: bool | None = Field(
        default=None,
        description="中毒免疫以手动确认为先，未填按目标当时形态判断，形态不明保持未知",
    )
    actor_energy_empty_at_turn_end: bool | None = Field(
        default=None,
        description="回合末规则使用的事实：行动方能量是否确认归零",
    )
    hit_index: int | None = Field(
        default=None,
        ge=1,
        description="当前连击段，从 1 开始；填写后必须同时提供 hit_count",
    )
    hit_result: HitResult | None = Field(
        default=None,
        description="当前连击段结果；connected/blocked/missed/unknown",
    )
    formula_type: str = Field(
        default="attack",
        description="伤害公式类型：attack 普通攻击；status 灼烧/中毒/棘刺等状态结算",
    )
    effect_id: str | None = Field(default=None, description="状态结算伤害关联的状态/印记 ID")
    effect_layers: int | None = Field(default=None, ge=1, description="状态结算层数")
    skill_element_type: str | None = Field(
        default=None,
        description="本次伤害用于克制/抵抗计算的属性；状态结算可由后端按 effect_id 自动补全",
    )
    defense_skill_id: str | None = Field(
        default=None,
        description="防御方本次用于应对/防御的技能 ID",
    )
    response_attack_success: bool | None = Field(default=None, description="本次是否成功应对攻击")
    response_defense_success: bool | None = Field(default=None, description="本次是否成功应对防御")
    response_status_success: bool | None = Field(default=None, description="本次是否成功应对状态")
    condition_flags: dict[str, bool] | None = Field(
        default=None,
        description="本次伤害可供规则分支读取的通用条件标记，例如 target_switched_this_turn",
    )
    damage_display_type: DamageDisplayType = Field(..., description="伤害显示类型")
    damage_reduced: int | None = Field(
        default=None, strict=True, ge=0, description="本段实际减免伤害，不能用整招合计或理论值",
    )
    damage_value: int | None = Field(default=None, ge=0, description="单次或总伤害")
    final_total_damage_value: int | None = Field(
        default=None,
        ge=0,
        description="动画多段最终总伤害",
    )
    per_hit_damage_value: int | None = Field(default=None, ge=0, description="连击单段伤害")
    hit_count: int | None = Field(default=None, ge=1, description="连击次数")
    combo_count_source: str | None = Field(default="manual_input", description="连击次数来源")
    combo_confidence: float | None = Field(default=1.0, ge=0, le=1, description="连击可信度")
    hp_percent_before: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="受击前生命百分比",
    )
    hp_percent_after: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="受击后生命百分比",
    )
    hp_value_before: int | None = Field(
        default=None,
        ge=0,
        description="受击前精确生命值；主要用于我方受击时记录屏幕可见数值",
    )
    hp_value_after: int | None = Field(
        default=None,
        ge=0,
        description="受击后精确生命值；主要用于我方受击时记录屏幕可见数值",
    )
    enemy_hp_percent_damage: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="扣血百分比",
    )
    sync_observation: bool = Field(
        default=True,
        description="是否由伤害事件服务同步写入实时面板估计观测",
    )
    damage_tolerance: int = Field(default=0, ge=0, description="整数伤害匹配容差")
    percent_tolerance: float = Field(default=1.0, ge=0, description="扣血百分比匹配容差")
    notes: str | None = Field(default=None, description="备注")

    @model_validator(mode="after")
    def validate_damage_payload(self) -> "DamageEventCreate":
        """按 damage_display_type 校验必填字段。"""
        if self.skill_use_index is not None and not self.action_event_id:
            raise ValueError("逐次补录必须指定原出招")
        if self.action_event_id and self.new_action:
            raise ValueError("新行动不能同时指定已有行动")
        if (self.action_event_id or self.new_action) and (
            self.formula_type == "status" or not self.skill_confirmed or not self.skill_id
            or not self.attacker_side or not self.attacker_elf_id
        ):
            raise ValueError("行动关联需要已确认的攻击技能和行动方")
        if self.hit_index is not None:
            if self.hit_count is None:
                raise ValueError("hit_index 必须同时提供 hit_count")
            if self.hit_index > self.hit_count:
                raise ValueError("hit_index 不能大于 hit_count")
            if self.skill_completion == "completed" and self.hit_index != self.hit_count:
                raise ValueError("整招完成只能标记在最后一段")
        if self.hit_result is not None and self.hit_index is None:
            raise ValueError("hit_result 必须同时提供 hit_index")
        if self.damage_reduced is not None and (
            self.formula_type == "status" or self.hit_result in ("missed", "unknown")
            or self.damage_display_type != DamageDisplayType.SINGLE_DAMAGE and (
                self.damage_display_type != DamageDisplayType.COMBO_REPEATED_DAMAGE
                or self.hit_index is None
            )
        ):
            raise ValueError("实际减免只能用于单次攻击或已逐段录入的攻击")
        if (self.charge_received_attack_power is not None
                and self.charge_received_attack is not True):
            raise ValueError("填写蓄力受击威力前须先确认受击")
        if self.formula_type == "status" and not self.effect_id:
            raise ValueError("status 公式必须提供 effect_id")
        has_hp_result = (
            self.formula_type == "attack" and self.defender_side in {"self", "enemy"}
            and bool(self.defender_elf_id)
            and (self.hp_value_after is not None or self.hp_percent_after is not None)
        )
        if self.damage_display_type == DamageDisplayType.SINGLE_DAMAGE:
            if self.damage_value is None and not has_hp_result:
                raise ValueError("请提供实际伤害或受击目标及受击后 HP")
        elif self.damage_display_type == DamageDisplayType.VISUAL_TOTAL_DAMAGE:
            if self.final_total_damage_value is None:
                raise ValueError("visual_total_damage 必须提供 final_total_damage_value")
        elif self.damage_display_type == DamageDisplayType.COMBO_REPEATED_DAMAGE:
            if self.hit_count is None or (self.per_hit_damage_value is None and not has_hp_result):
                raise ValueError("连击须提供段数，并填写单段伤害或受击目标及受击后 HP")
        return self


class DamageEventOut(ORMBase):
    """伤害事件输出 Schema。"""

    event_id: str
    battle_id: str
    battle_event_id: str
    attacker_side: str | None = None
    attacker_elf_id: str | None = None
    defender_side: str | None = None
    defender_elf_id: str | None = None
    skill_id: str | None = None
    damage_display_type: str
    damage_value: int | None = None
    final_total_damage_value: int | None = None
    per_hit_damage_value: int | None = None
    hit_count: int | None = None
    computed_total_damage_value: int | None = None
    hp_percent_before: float | None = None
    hp_percent_after: float | None = None
    hp_percent_delta: float | None = None
    enemy_hp_percent_damage: float | None = None
    formula_context_json: str | None = None
    calculation_confidence: float | None = None
    manual_override: bool


class DamageEventCreateResult(BaseModel):
    """
    创建伤害事件后的组合响应。

    包含通用事件、伤害详情、快照 ID 和实时估计处理结果，方便前端一次调用后
    立即更新战斗状态与提示信息。
    """

    battle_event: BattleEventOut
    damage_event: DamageEventOut
    snapshot_id: str
    inference_result: dict
    post_settlement_events: list[dict] = Field(
        default_factory=list,
        description="本次伤害事件后自动触发的结算摘要，例如星陨",
    )




class ResourceChangeEventCreate(BaseModel):
    """
    生命 / 能量变化事件创建请求。

    第一阶段用于手动记录治疗、能量消耗、能量获得等非伤害资源变化。
    伤害导致的生命变化会在 DamageEventService 中自动补一条 ResourceChangeEvent，
    这里主要覆盖治疗和能量事件。
    """

    turn_number: int | None = Field(default=None, description="发生回合，默认使用战斗当前回合")
    resource_type: str = Field(..., description="资源类型：hp 或 energy")
    change_type: str = Field(..., description="变化类型：heal/consume/gain/manual_set 等")
    source_side: str | None = Field(default=None, description="来源阵营")
    source_elf_id: str | None = Field(default=None, description="来源精灵 ID")
    target_side: str | None = Field(default=None, description="目标阵营")
    target_elf_id: str | None = Field(default=None, description="目标精灵 ID")
    skill_id: str | None = Field(default=None, description="关联技能 ID")
    value_type: str = Field(default="value", description="数值类型：value 或 percent")
    value: float = Field(..., description="变化数值")
    before_value: float | None = Field(default=None, description="变化前数值")
    after_value: float | None = Field(default=None, description="变化后数值")
    confidence: float | None = Field(default=1.0, ge=0, le=1, description="可信度")
    notes: str | None = Field(default=None, description="备注")


class ResourceChangeEventOut(ORMBase):
    """生命 / 能量变化事件输出 Schema。"""

    event_id: str
    battle_id: str
    battle_event_id: str
    resource_type: str
    change_type: str
    source_side: str | None = None
    source_elf_id: str | None = None
    target_side: str | None = None
    target_elf_id: str | None = None
    value_type: str
    value: float
    before_value: float | None = None
    after_value: float | None = None
    confidence: float | None = None
    manual_override: bool


class ResourceChangeEventCreateResult(BaseModel):
    """创建资源变化事件后的组合响应。"""

    battle_event: BattleEventOut
    resource_change_event: ResourceChangeEventOut
    snapshot_id: str


class BattleTimelineEventOut(BaseModel):
    """战斗时间线中的单条事件。"""

    event: BattleEventOut
    detail_type: str | None = Field(default=None, description="详情类型：damage/effect_change 等")
    detail: dict = Field(default_factory=dict, description="事件详情，来自对应子事件表")


class BattleTimelineTurnOut(BaseModel):
    """按回合聚合后的时间线。"""

    turn_number: int
    events: list[BattleTimelineEventOut] = Field(default_factory=list)


class BattleEventVoidInput(BaseModel):
    """作废历史事件及其显式依赖，运行时重建仍需另行请求重放。"""

    reason: str | None = Field(default=None, description="作废原因")
    create_audit_event: bool = Field(default=True, description="是否创建审计事件")


class BattleEventCorrectInput(BaseModel):
    """创建修正事件请求。

    当前只提供通用事件修正入口，不会自动重放和重算。
    """

    replacement_event: BattleEventCreate = Field(..., description="替换用的新通用事件")
    reason: str | None = Field(default=None, description="修正原因")
    void_original: bool = Field(default=True, description="是否同步作废原事件及其显式依赖事件")


class BattleReplayResult(BaseModel):
    """事件重放响应。

    当前后端先落地 estimate/evidence 层重建；完整战斗状态重演仍是后续能力。
    """

    battle_id: str
    from_event_id: str
    status: str = "runtime_and_estimate_rebuilt"
    replay_scope: str = Field(
        default="full_estimate_rebuild",
        description="重放范围；当前为整场实时估计重建",
    )
    rebuilt_estimate_count: int = Field(default=0, description="重建的敌方估计档案数量")
    replayed_event_count: int = Field(default=0, description="参与扫描的非作废事件数量")
    replayed_observation_count: int = Field(default=0, description="重放写入的 observation 数量")
    skipped_event_count: int = Field(default=0, description="未产生估计 observation 的事件数量")
    runtime_replay_status: str = Field(
        default="partial_runtime_rebuilt",
        description="运行时重放状态；当前为基础运行时状态部分重建",
    )
    runtime_state_updated_count: int = Field(default=0, description="重置并重算的战斗精灵状态数量")
    runtime_switch_event_count: int = Field(default=0, description="重放的切换事件数量")
    runtime_resource_event_count: int = Field(default=0, description="重放的资源事件数量")
    runtime_effect_change_event_count: int = Field(default=0, description="重放的状态变化事件数量")
    runtime_active_effect_count: int = Field(
        default=0,
        description="重放后仍处于生效状态的状态数量",
    )
    runtime_snapshot_id: str | None = Field(
        default=None,
        description="重放完成后最后一张事件后状态快照 ID",
    )
    runtime_snapshot_rebuilt_count: int = Field(
        default=0,
        description="本次重放重新生成并绑定到事件的快照数量",
    )
    runtime_snapshot_effect_count: int = Field(
        default=0,
        description="重放完成后最后一张快照中的生效状态数量",
    )
    runtime_damage_fallback_count: int = Field(
        default=0,
        description="缺少资源子事件时按 DamageEvent 百分比兜底更新的次数",
    )
    runtime_skipped_event_count: int = Field(default=0, description="运行时重放跳过的事件数量")
    runtime_unsupported_event_types: list[str] = Field(
        default_factory=list,
        description="当前骨架尚未重演副作用的事件类型",
    )
    message: str
