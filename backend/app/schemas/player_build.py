"""
玩家己方配置 Schema。

己方配置是准备阶段复制到 BattleElfState 的确定信息来源。创建配置时，
服务层会根据精灵种族资质、性格和个体资质计算面板属性并缓存。
"""

from pydantic import BaseModel, Field, field_validator

from app.schemas.resonance import Bloodline
from app.schemas.static import AbilityOut


class IndividualTalentInput(BaseModel):
    """
    个体资质输入。

    当前需求规定：存在个体资质的维度取 7-10，不存在的维度按 0 计算。
    为了允许用户逐步录入，本 Schema 只限制范围为 0-10；“1-3 个维度”
    的完整规则在后续可按严格模式校验。
    """

    hp: int = Field(default=0, ge=0, le=10)
    physical_attack: int = Field(default=0, ge=0, le=10)
    physical_defense: int = Field(default=0, ge=0, le=10)
    magic_attack: int = Field(default=0, ge=0, le=10)
    magic_defense: int = Field(default=0, ge=0, le=10)
    speed: int = Field(default=0, ge=0, le=10)


class PlayerElfBuildCreate(BaseModel):
    """
    创建己方精灵配置请求。

    Attributes:
        elf_id: 精灵 ID。
        nature_id: 性格 ID。
        individual_talent_distribution: 六维个体资质。
        skill_ids: 携带技能列表，按槽位顺序保存。
        build_name: 用户自定义配置名。
        is_default: 是否作为该精灵默认配置。
        notes: 备注。
    """

    elf_id: str = Field(..., description="精灵 ID")
    nature_id: str = Field(..., description="性格 ID")
    level: int | None = Field(None, ge=1, le=99, description="配置等级")
    bloodline: Bloodline | None = Field(default=None, description="血脉，留空时默认精灵本系")
    individual_talent_distribution: IndividualTalentInput = Field(..., description="个体资质")
    skill_ids: list[str] = Field(default_factory=list, description="按槽位顺序排列的技能 ID")
    build_name: str | None = Field(default=None, description="配置名称")
    is_default: bool = Field(default=False, description="是否默认配置")
    notes: str | None = Field(default=None, description="备注")

    @field_validator("skill_ids")
    @classmethod
    def validate_skill_count(cls, value: list[str]) -> list[str]:
        """限制第一阶段手动配置最多 4 个技能槽。"""
        if len(value) > 4:
            raise ValueError("最多只能配置 4 个技能")
        if len(set(value)) != len(value):
            raise ValueError("技能列表不能包含重复 skill_id")
        return value


class PlayerElfBuildOut(BaseModel):
    """
    己方配置输出。

    skill_ids 来自 player_elf_build_skill 表，服务层负责合并。为了让前端在配置
    列表和准备阶段下拉框中稳定显示中文精灵名，本输出同时冗余返回精灵展示
    字段；这些字段只读，不改变数据库结构。
    """

    build_id: str
    build_name: str | None = None
    elf_id: str
    elf_name: str | None = None
    ability: AbilityOut | None = Field(default=None, description="配置精灵的特性")
    avatar: str | None = None
    element_types_json: str | None = None
    nature_id: str
    level: int = Field(60, ge=1, le=99, description="配置等级")
    bloodline: Bloodline = Field(description="配置保存的血脉，缺省按图鉴本系解析")
    individual_talent_distribution_json: str
    final_stats_json: str | None = None
    skill_ids: list[str] = Field(default_factory=list)
    is_default: bool = False
    notes: str | None = None


class PlayerElfBuildUpdate(PlayerElfBuildCreate):
    """
    更新己方精灵配置请求。

    当前采用“整单替换”策略：前端提交编辑页上的完整配置，后端重新计算面板
    属性并按 skill_ids 顺序重建技能槽。这样可以避免局部 PATCH 时出现技能槽
    顺序和面板缓存不一致的问题。
    """


class PlayerElfBuildSkillReplace(BaseModel):
    """替换己方配置技能槽请求，skill_ids 的顺序就是最终槽位顺序。"""

    skill_ids: list[str] = Field(default_factory=list, description="按槽位顺序排列的技能 ID")

    @field_validator("skill_ids")
    @classmethod
    def validate_skill_count(cls, value: list[str]) -> list[str]:
        """技能槽最多 4 个，且不能重复。"""
        if len(value) > 4:
            raise ValueError("最多只能配置 4 个技能")
        if len(set(value)) != len(value):
            raise ValueError("技能列表不能包含重复 skill_id")
        return value
