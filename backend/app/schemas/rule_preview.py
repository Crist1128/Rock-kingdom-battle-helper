"""规则预演与能力发现接口的输入输出结构。"""

from typing import Any, Literal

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


class SkillChoiceOptionOut(BaseModel):
    """规则包中的一个可选项，只读返回给局内录入窗口。"""

    id: str = Field(min_length=1, description="选项 ID")
    label: str = Field(min_length=1, description="选项展示文本")
    pending: tuple[str, ...] = Field(default=(), description="仍未接入自动结算的效果键")


class SkillChoiceOut(BaseModel):
    """一个技能选择分支及其可选结果。"""

    id: str = Field(min_length=1, description="选择分支 ID")
    options: tuple[SkillChoiceOptionOut, ...] = Field(min_length=1, description="可选结果")


class SkillChoicesOut(BaseModel):
    """指定规则版本下某技能的选择元数据。"""

    status: Literal["available", "none"]
    skill_id: str
    season: str
    version: str
    fingerprint: str
    choices: tuple[SkillChoiceOut, ...] = ()


class RuleExecutionIn(BaseModel):
    """显式执行已保存技能事件的规则版本参数。

    ``commit`` 默认为 false。正式对局接入前，维护工具可以先用同一输入查看
    blockers 和 operations，只有明确提交时才写入状态与资源事件。
    """

    event_id: str = Field(min_length=1, description="已保存的技能事件 ID")
    season: str = Field(min_length=1, max_length=64, description="赛季标识")
    version: str = Field(min_length=1, max_length=64, description="规则版本标识")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$", description="规则包 SHA-256 指纹")
    commit: bool = Field(default=False, description="是否实际写入统一状态和资源事件")
    applied_keys: tuple[str, ...] = Field(default=(), description="已执行决策键，用于幂等重试")


class RuleExecutionOut(BaseModel):
    """规则桥接报告，不把计划结果伪装成已执行结果。"""

    status: str = Field(
        description="planned 计划、verified 已核对无须重写、blocked 阻断、executed 已执行",
    )
    season: str
    version: str
    fingerprint: str
    event_id: str
    decisions: tuple[dict[str, Any], ...] = Field(description="规划器决策摘要")
    operations: tuple[dict[str, Any], ...] = Field(description="执行器操作摘要")
    applied_keys: tuple[str, ...] = Field(description="已记录的幂等决策键")
    blockers: tuple[str, ...] = Field(description="阻断执行的原因")
    dry_run: bool = Field(description="是否为只读预演")
