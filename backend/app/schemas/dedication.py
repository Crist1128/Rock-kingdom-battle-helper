"""奉献局内确认接口的请求和响应结构。"""

from typing import Literal

from pydantic import BaseModel, Field

DedicationKind = Literal["power", "hits", "poison", "energy", "lifesteal"]


class DedicationAllocationInput(BaseModel):
    """一次随机奉献实际落到某一类别的层数。"""

    kind: DedicationKind = Field(description="奉献类别")
    layers: int = Field(gt=0, le=99, description="本次分配到该类别的层数")


class RandomDedicationSubmitInput(BaseModel):
    """玩家或 OCR 确认的随机奉献结果。"""

    side: Literal["self", "enemy"] = Field(description="获得奉献的队伍侧")
    expected_layers: int = Field(ge=1, le=99, description="本次随机产生的奉献总层数")
    allocations: list[DedicationAllocationInput] = Field(
        min_length=1, description="已确认的类别分配，层数总和必须等于 expected_layers"
    )
    source: Literal["manual", "ocr"] = Field(
        default="manual", description="结果来源，OCR 结果仍需用户确认后才能提交"
    )
    confirmed: bool = Field(default=False, description="是否已确认识别或手动输入结果")
    notes: str | None = Field(default=None, max_length=500, description="本次确认备注")


class DedicationCountOut(BaseModel):
    """当前队伍某一奉献类别的累计层数。"""

    kind: DedicationKind
    layers: int = Field(ge=0, le=99)


class DedicationSubmitOut(BaseModel):
    """奉献提交后的累计状态和快照引用。"""

    battle_id: str
    side: Literal["self", "enemy"]
    counts: list[DedicationCountOut]
    source: Literal["manual", "ocr"]
    latest_snapshot_id: str | None = None
    effect_instance_ids: list[str] = Field(default_factory=list)
