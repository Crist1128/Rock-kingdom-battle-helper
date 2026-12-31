"""
战斗相关 Schema 定义模块。

本模块定义战斗相关的 Pydantic Schema，用于：
- 战斗创建请求和响应
- 战斗状态查询响应
- 阵容录入请求
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import ORMBase
from app.schemas.event import BattleEventOut
from app.schemas.player_build import IndividualTalentInput
from app.schemas.resonance import Bloodline, Magic
from app.schemas.threat import ThreatConfirmationState


class BattleCreate(BaseModel):
    """
    战斗创建请求 Schema。

    用于创建新战斗时的请求数据校验。

    Attributes:
        battle_name: 战斗名称（可选）
        notes: 备注信息（可选）
    """
    battle_name: str | None = Field(default=None, description="战斗名称，可为空")
    notes: str | None = Field(default=None, description="备注信息")


class BattleOut(ORMBase):
    """
    战斗基础信息输出 Schema。

    用于 API 响应中返回战斗的基本信息。

    Attributes:
        battle_id: 战斗唯一标识
        battle_name: 战斗名称
        phase: 当前阶段
        turn_number: 当前回合数
        self_active_elf_id: 己方当前上场精灵 ID
        enemy_active_elf_id: 敌方当前上场精灵 ID
        current_snapshot_id: 当前状态快照 ID
        notes: 备注信息
    """
    battle_id: str
    battle_name: str | None = None
    phase: str
    turn_number: int
    self_active_elf_id: str | None = None
    enemy_active_elf_id: str | None = None
    current_snapshot_id: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class StepChoiceInput(BaseModel):
    """玩家根据本次踏雷返场的局内结果，逐技能确认或清空。"""

    entry_id: str = Field(min_length=1, description="本次踏雷自动返场事件")
    skill_id: str = Field(min_length=1, description="携带的攻击技能")
    effect_key: str | None = Field(description="局内观察到的历史效果键，空值清除确认")


class SkillPreviewInput(BaseModel):
    """按当前对局试算一招，不改变携带技能或确认记录。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    side: Literal["self", "enemy"] = Field(description="试算方")
    elf_id: str = Field(min_length=1, description="当前上场精灵的原始 ID")
    skill_id: str = Field(min_length=1, description="要预览的图鉴技能 ID")
    power: int | None = Field(
        default=None, ge=0, le=999, strict=True, description="仅本次试算的威力"
    )


class BattleStateOut(BaseModel):
    """
    战斗完整状态输出 Schema。

    用于 API 响应中返回战斗的完整状态，包括：
    - 战斗基本信息
    - 所有参战精灵状态
    - 当前生效的状态效果
    - 最新快照 ID

    Attributes:
        battle: 战斗基础信息
        elves: 精灵状态列表（字典格式）
        active_effects: 生效状态效果列表（字典格式）
        latest_snapshot_id: 最新快照 ID
    """
    resonance: dict[str, dict] = Field(default_factory=dict, description="双方共鸣与剩余次数")
    model_config = ConfigDict(from_attributes=True)

    battle: BattleOut
    elves: list[dict] = Field(
        default_factory=list,
        description="精灵状态，含当前特性 ability 与场上异常预扣 ailment_preview",
    )
    active_effects: list[dict] = Field(default_factory=list, description="生效状态效果列表")
    skill_slots: list[dict] = Field(
        default_factory=list, description="运行时技能槽，element_locked 表示非本系限制",
    )
    mana: dict[str, int] = Field(
        default_factory=dict, description="双方剩余魔力 self / enemy，各 0 至 4 点，归零提示落败"
    )
    return_bonuses: dict[str, dict] = Field(
        default_factory=dict,
        description="本回合返场使用次数、踏雷候选、可继承技能 ID、逐招确认和确认事件 ID",
    )
    threat_confirmations: dict[Literal["self", "enemy"], ThreatConfirmationState] = Field(
        default_factory=dict, description="当前场上威胁特性的局内确认状态与可操作范围"
    )
    speed_preview: dict | None = Field(
        default=None,
        description="速度观察预览：我方当前上场对敌方当前/全队的假设速度对比",
    )
    latest_snapshot_id: str | None = Field(default=None, description="最新快照 ID")


class LineupElfInput(BaseModel):
    """
    阵容录入-精灵输入 Schema。

    用于录入战斗阵容时指定单个精灵的信息。

    Attributes:
        side: 所属阵营（self/enemy）
        elf_id: 精灵定义 ID
        build_id: 己方配置 ID（仅己方需要）
        is_active_elf: 是否首发上场
    """
    bloodline: Bloodline | None = Field(
        default=None, description="实际血脉，留空时己方继承配置、敌方保持未知"
    )
    side: str = Field(..., description="所属阵营")
    elf_id: str = Field(..., description="精灵 ID")
    build_id: str | None = Field(default=None, description="配置 ID（己方）")
    source_preset_id: str | None = Field(default=None, description="使用保留配置时的原己方配队 ID")
    is_active_elf: bool = Field(default=False, description="是否首发")


class LineupInput(BaseModel):
    """
    阵容录入请求 Schema。

    用于录入战斗的完整阵容。

    Attributes:
        elves: 精灵列表，包含双方六只精灵
    """
    self_resonance: Magic | None = Field(default=None, description="己方共鸣")
    enemy_resonance: Magic | None = Field(default=None, description="敌方共鸣")
    elves: list[LineupElfInput] = Field(..., description="精灵列表")


class StartBattleInput(BaseModel):
    """
    进入战斗阶段请求。

    准备阶段阵容录入后，调用此请求确认双方首发并切换到 battle 阶段。
    如果阵容录入时已经设置首发，也可以不传 active_elf_id。
    """

    self_active_elf_id: str | None = Field(default=None, description="己方首发精灵 ID")
    enemy_active_elf_id: str | None = Field(default=None, description="敌方首发精灵 ID")


class SwitchElfInput(BaseModel):
    """
    切换当前上场精灵请求。

    切换时会触发 clear_on_switch 规则：可切换清除的状态会失效，不能
    切换清除的状态会保留，并记录状态变化事件。
    """

    side: str = Field(..., description="切换阵营：self 或 enemy")
    elf_id: str = Field(..., description="新上场精灵 ID")
    turn_number: int | None = Field(default=None, description="发生回合，默认使用战斗当前回合")
    notes: str | None = Field(default=None, description="备注")


class LevelChangeInput(BaseModel):
    level: int = Field(ge=1, le=99, description="局内实际等级，不修改配置")


class SelfBuildChangeInput(BaseModel):
    """修正本局己方精灵的培养快照，使用玩家看到的资质数值。"""

    nature_id: str = Field(min_length=1, description="本局性格 ID")
    individual_talent_distribution: IndividualTalentInput = Field(description="本局六维个体资质")
    scope: Literal["battle", "global"] = Field("battle", description="仅本场或同时写回己方配置")
    build_id: str | None = Field(None, min_length=1, description="应用到全局时确认的己方配置 ID")


class RuntimeFormChangeInput(BaseModel):
    """手动调整战斗中的有效形态。

    effective_elf_id 传入目标精灵表示退化/形态回退到该种族；传 null 表示恢复为原始精灵。
    该操作只重算面板，不触发切换清除、返场、入场结算或首回合机制。
    """

    effective_elf_id: str | None = Field(
        default=None,
        description="运行时有效形态精灵 ID；null 表示恢复原始形态",
    )
    hp_policy: str = Field(
        default="keep_percent",
        description="生命处理策略；当前仅支持 keep_percent（保留当前 HP 百分比）",
    )
    reason: str | None = Field(default=None, description="形态调整原因，例如退化/萌化面板回退")
    notes: str | None = Field(default=None, description="备注")


class SkillSlotRuntimeUpdateInput(BaseModel):
    """
    技能槽运行时手动修正请求。

    当前主要用于把“本场战斗中某个携带技能的威力变化”直接写入技能槽。
    `current_power=null` 表示清除手动/运行时威力覆盖，重新回到静态基础威力。
    """

    current_power: int | None = Field(
        default=None,
        ge=0,
        le=999,
        description="当前技能威力；null 表示清除威力覆盖",
    )
    current_energy_cost: int | None = Field(
        default=None,
        ge=0,
        le=99,
        description="当前技能能耗；null 表示清除能耗覆盖",
    )
    notes: str | None = Field(default=None, description="备注")


class EndTurnInput(BaseModel):
    """结束当前回合请求。

    阶段 C 起会在记录 turn_end 前执行 P0 回合末状态自动结算。
    """

    notes: str | None = Field(default=None, description="备注")


class EndTurnResult(BaseModel):
    """结束回合响应。"""

    battle: BattleOut
    battle_event: BattleEventOut
    ended_turn_number: int
    next_turn_number: int
    snapshot_id: str
    settlement_status: str = Field(
        default="settled",
        description="回合末自动结算状态：settled/partial",
    )
    settlement_events: list[dict] = Field(
        default_factory=list,
        description="本次结束回合触发或跳过的自动结算摘要",
    )


class LineupOut(BaseModel):
    """
    阵容录入响应。

    返回本次生成的战斗精灵状态数量。
    """

    battle_id: str
    created_elf_state_count: int
    self_active_elf_id: str | None = None
    enemy_active_elf_id: str | None = None
