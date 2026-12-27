"""规则预演与能力发现接口的输入输出结构。"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.battle_engine.schema import Use


class CapabilityOut(BaseModel):
    """已安装能力的公开描述，不暴露 Python 类路径或可执行代码。"""

    id: str = Field(min_length=1, description="稳定能力 ID")
    revision: int = Field(ge=1, description="能力协议版本")
    phases: tuple[str, ...] = Field(description="支持的结算阶段")
    targets: tuple[str, ...] = Field(description="支持的目标类型")


class ChoiceRepeatPreviewIn(BaseModel):
    """选择技能追加使用的只读输入。"""

    use: Use = Field(description="主技能已确认完成后的冻结输入")
    choice_id: str = Field(min_length=1, description="被追加使用的选择分支标识")
    option_ids: tuple[str, str] = Field(description="该分支的两个有效选项")
    mode: Literal["same", "opposite"] = Field(description="追加时沿用或切换到另一选项")
    extra_uses: int = Field(ge=1, le=2, description="追加使用次数")

    @model_validator(mode="after")
    def validate_option_ids(self):
        if self.option_ids[0] == self.option_ids[1]:
            raise ValueError("选择技能的两个选项必须不同")
        return self


class ChoiceRepeatStepOut(BaseModel):
    """一项待玩家或正式事务逐次处理的追加使用。"""

    action_id: str
    use_index: int = Field(ge=2)
    choice_id: str
    option_id: str
    original_option_id: str
    cost_is_independent: bool
    requires_refreshed_snapshot: bool


class ChoiceRepeatPreviewOut(BaseModel):
    """追加使用计划，不代表已经扣费或执行技能效果。"""

    status: Literal["planned"] = "planned"
    steps: tuple[ChoiceRepeatStepOut, ...]
