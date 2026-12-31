"""工作台和工具包共用的普通攻击明细。只读取本次求值结果。"""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.calculation.attack_damage import effective_power, level_factor, stage_terms
from app.calculation.formula_context import CalculationPlaceholderResult, DamageFormulaContext


class StatSource(BaseModel):
    """当前攻击或防御通道实际使用的百分比修正。"""

    name: str = Field(description="特性或效果名称")
    value: str = Field(description="有符号比例，0.2 表示提升 20%")


class StatLayer(BaseModel):
    stat: str = Field(description="实际使用的物理或魔法面板字段")
    panel: int = Field(description="未乘攻防状态的面板值")
    sources: list[StatSource] = Field(description="该侧的增减益，统一在攻防比中合并")


class PowerSource(BaseModel):
    name: str = Field(description="已识别的技能或状态来源")
    flat: str = Field(description="已计入固定增量的威力点数")
    multiplier: str = Field(description="已计入技能倍率的系数")


class PowerLayer(BaseModel):
    sources: list[PowerSource] = Field(description="能定位到状态的修正明细，已包含在合计中")
    base: str = Field(description="当前单段基础威力，包含槽位替换或手动覆盖")
    response: str = Field(description="只作用于当前基础威力的应对倍率")
    flat: str = Field(description="固定威力增量合计")
    skill: str = Field(description="技能、状态及手动威力倍率合计")
    trait: str = Field(description="独立特性威力倍率")
    effective: str = Field(description="进入本系等修正之前的有效威力")
    stab: str = Field(description="本系倍率")
    type: str = Field(description="合成后的属性克制倍率")
    weather: str = Field(description="天气倍率")
    stage: str = Field(description="攻防状态倍率")
    stage_terms: tuple[str, str] | None = Field(description="有快照依据时的攻防倍率分子和分母")


class SettlementLayer(BaseModel):
    display_power: str = Field(description="含攻防状态、本系、克制及天气的显示威力")
    attacker_level: int = Field(60, description="攻击方实际等级")
    defender_level: int = Field(60, description="防御方实际等级")
    level_vulnerability: str = Field("1", description="等级特性承伤倍率")
    level_factor: str = Field(description="等级系数分数")
    extra: str = Field(description="额外伤害倍率")
    reductions: list[str] = Field(description="逐项减伤比例")
    reduction_product: str = Field(description="各项减伤后剩余比例的乘积")
    raw_single: str = Field(description="单段取整前伤害的小数表示")
    single: int = Field(description="单段向下取整伤害")
    hits: int = Field(description="单次使用的段数")
    total: int = Field(description="单次使用总伤害，不含额外使用、星陨与异常")
    rounding: Literal["floor_per_hit"] = "floor_per_hit"


class DamageLayers(BaseModel):
    attack: StatLayer
    defense: StatLayer
    power: PowerLayer | None = Field(description="直接指定显示威力时为空，不再重复应用修正")
    settlement: SettlementLayer


def damage_layers(
    context: DamageFormulaContext, result: CalculationPlaceholderResult,
) -> DamageLayers | None:
    """从同一个目标的公式现场构建展示层，未求值时不生成推测明细。"""
    if result.formula_type != "attack" or result.status != "calculated":
        return None
    values = result.explanation
    details = context.rule_resolution_details
    terms = stage_terms(context) if context.display_power is None else None
    items = details["stat_stage_multiplier"].get("items", []) if terms else []

    def stat_layer(role: str, field: str, panel: str) -> StatLayer:
        return StatLayer(
            stat=f"{context.skill_category}_{field}", panel=int(values[panel]),
            sources=[
                StatSource(
                    name=item.get("effect_name") or (
                        "入场加成" if item.get("source") == "entry_turn_stat" else "属性修正"
                    ),
                    value=str(item["value"]),
                )
                for item in items if item.get("role") == role
            ],
        )

    factors = details.get("power_factors", {})
    return DamageLayers(
        attack=stat_layer("attacker", "attack", "offense_stat"),
        defense=stat_layer("defender", "defense", "defense_stat"),
        power=None if context.display_power is not None else PowerLayer(
            sources=[
                PowerSource(
                    name=item.get("effect_name") or "技能状态",
                    flat=item["power_add"], multiplier=item["multiplier"],
                )
                for item in details.get("skill_modifier", [])
                if Decimal(item["power_add"]) or Decimal(item["multiplier"]) != 1
            ] + ([PowerSource(name=details["followup_source"],
                              flat=str(details["current_attack"]["value"]), multiplier="1")]
                 if details.get("followup_source") else []),
            base=str(context.base_power), response=str(context.response_multiplier),
            flat=str(context.flat_power_bonus),
            skill=factors.get("skill", str(context.power_multiplier)),
            trait=factors.get("trait", "1"), effective=str(effective_power(context)),
            stab=str(context.stab_multiplier), type=str(context.type_multiplier),
            weather=str(context.weather_multiplier), stage=str(context.stat_stage_multiplier),
            stage_terms=(str(terms[0]), str(terms[1])) if terms else None,
        ),
        settlement=SettlementLayer(
            display_power=values["display_power"],
            level_factor=str(level_factor(context.attacker_level)),
            attacker_level=context.attacker_level, defender_level=context.defender_level,
            level_vulnerability=str(context.level_vulnerability),
            extra=values["unstable_multiplier"], reductions=values["damage_reductions"],
            reduction_product=values["reduction_product"], raw_single=values["raw_single_damage"],
            single=values["single_damage"], hits=values["hit_count"], total=values["total_damage"],
        ),
    )
