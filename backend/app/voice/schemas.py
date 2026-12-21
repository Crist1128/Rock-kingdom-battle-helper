"""语音伤害计算 API 的结构化输入输出。"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.damage_calculator import DamageCalculatorCalculateInput, DamageCalculatorResultOut


class VoiceDamageCommandInput(BaseModel):
    """浏览器 ASR 转写后的单次完整指令。"""

    transcript: str = Field(..., min_length=1, max_length=1000, description="一次性语音转写文本")
    auto_calculate: bool = Field(default=True, description="解析成功后是否立即调用伤害计算器")


class VoiceEntityMatch(BaseModel):
    """一个实体的候选匹配及其来源。"""

    kind: Literal["elf", "skill", "nature"]
    text: str
    entity_id: str
    entity_name: str
    confidence: float = Field(ge=0, le=1)
    source: Literal["exact", "alias", "fuzzy", "deepseek"]


class VoiceDamageCommandOut(BaseModel):
    """语音指令解析、默认值和计算结果。"""

    transcript: str
    normalized_text: str
    parse_mode: Literal["local", "deepseek"]
    resolved_form: DamageCalculatorCalculateInput | None = None
    entity_matches: list[VoiceEntityMatch] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)
    defaults_applied: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    calculation_result: DamageCalculatorResultOut | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
