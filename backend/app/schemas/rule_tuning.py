"""本机赛季数值维护协议。"""

from typing import Annotated

from pydantic import Field

from app.battle_engine.schema import Adjustment, Frozen, Key, Tuning

Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Version(Frozen):
    season: Key = Field(description="赛季")
    version: Key = Field(description="规则候选版本号")
    fingerprint: Fingerprint = Field(description="内容摘要")
    skill_count: int = Field(description="收录技能数")
    note: str | None = Field(description="调整说明，原始候选为空")


class Parameter(Frozen):
    branch: Key | None = Field(description="分支键，基础面板为空")
    field: Key = Field(description="参数名")
    label: str = Field(description="适用目标及数值单位")
    value: int = Field(description="当前候选中的值")
    minimum: int = Field(description="输入下限")
    maximum: int = Field(description="输入上限")


class SkillParameters(Frozen):
    skill_id: Key = Field(description="技能 ID")
    name: str = Field(description="技能名称")
    description: str = Field(description="原始资料，仅作对照")
    pending: tuple[str, ...] = Field(description="未执行的子句")
    parameters: list[Parameter] = Field(description="可调整的已建模数值")


class SkillCatalog(Frozen):
    tuning: Tuning | None = Field(description="本版的基线与变更记录")
    skills: list[SkillParameters] = Field(description="按资料顺序列出技能")


class Draft(Tuning):
    season: Key = Field(description="新赛季标识，可沿用原赛季")
    version: Key = Field(description="新版本号，目标不可覆盖")


class SaveDraft(Draft):
    preview_token: Fingerprint = Field(description="预览凭证，仅限完全相同的调整")


class Difference(Adjustment):
    name: str = Field(description="技能名")
    label: str = Field(description="调整项目")


class TuningResult(Frozen):
    fingerprint: Fingerprint = Field(description="调整后候选版本的摘要")
    differences: list[Difference] = Field(description="经服务端核实的变更")
    preview_token: Fingerprint | None = Field(description="仅预览成功后返回")
    created: bool = Field(description="本次是否新建候选文件")
    already_staged: bool = Field(description="同内容版本已存在")
