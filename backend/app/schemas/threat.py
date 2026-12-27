"""玩家确认回合开始时的致命威胁，不接受推荐技能推断的结果。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ThreatConfirmationInput(BaseModel):
    """客户端必须携带本次入场与回合，避免迟到请求应用到新局面。"""

    model_config = ConfigDict(extra="forbid")

    side: Literal["self", "enemy"] = Field(description="特性持有者的阵营")
    elf_id: str = Field(min_length=1, description="特性持有者的原精灵 ID")
    entry_event_id: str = Field(min_length=1, description="当前有效入场事件 ID")
    turn_number: int = Field(strict=True, ge=1, description="需要确认的当前回合")
    lethal_threat: bool = Field(strict=True, description="玩家确认回合开始时是否存在致命威胁")
    notes: str | None = Field(default=None, max_length=2000, description="局内观察依据或备注")


class ThreatConfirmationState(BaseModel):
    """工作台展示当前可确认范围，入场和回合均由服务端提供。"""

    elf_id: str = Field(description="当前特性持有者原精灵 ID")
    ability_name: str = Field(description="当前威胁特性名称")
    entry_event_id: str | None = Field(default=None, description="有效本次入场事件 ID")
    turn_number: int = Field(description="当前回合")
    can_confirm: bool = Field(description="当前是否允许首次提交确认")
    reason: str | None = Field(default=None, description="无法提交时的原因")
    lethal_threat: bool | None = Field(default=None, description="本回合确认结果，空为未确认")
    confirmation_event_id: str | None = Field(default=None, description="本回合有效确认事件")
    activated_this_entry: bool = Field(default=False, description="哨兵本次入场是否已激活")
    speed_bonus: int = Field(description="本次符合条件时的固定速度增量")
    dual_attack_bonus: int = Field(description="本次符合条件时的双攻百分比增量")
