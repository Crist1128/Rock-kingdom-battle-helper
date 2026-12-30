"""
面板属性计算模块。

本模块提供 PVP 面板属性的计算功能，包括：
- 六维属性计算（生命、物攻、物防、魔攻、魔防、速度）
- 性格修正应用
- 取整规则处理

计算规则基于需求文档中的 PVP 简化公式：
- 等级默认 60
- 生命成长值 100，非生命成长值 50
- 生命属性基础段四舍五入，性格修正后再四舍五入，最后加 100
- 非生命属性基础段四舍五入，性格修正后再四舍五入，最后加 50
"""

from ctypes import c_float
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from math import floor

from pydantic import BaseModel

from app.core.enums import StatKey

PVP_INDIVIDUAL_TALENT_MULTIPLIER = Decimal("6")


class BaseTalentBlock(BaseModel):
    """
    种族资质数据块。

    存储精灵的六维种族资质值，用于面板属性计算。

    Attributes:
        hp: 生命种族资质
        physical_attack: 物攻种族资质
        physical_defense: 物防种族资质
        magic_attack: 魔攻种族资质
        magic_defense: 魔防种族资质
        speed: 速度种族资质
    """
    hp: int
    physical_attack: int
    physical_defense: int
    magic_attack: int
    magic_defense: int
    speed: int


class IndividualTalentDistribution(BaseModel):
    """
    个体资质分布数据块。

    存储精灵的六维个体资质值，默认所有维度为 0。
    实际培养时，1-3 个维度有值（7-10），其余为 0。

    Attributes:
        hp: 生命个体资质，默认 0
        physical_attack: 物攻个体资质，默认 0
        physical_defense: 物防个体资质，默认 0
        magic_attack: 魔攻个体资质，默认 0
        magic_defense: 魔防个体资质，默认 0
        speed: 速度个体资质，默认 0
    """
    hp: int = 0
    physical_attack: int = 0
    physical_defense: int = 0
    magic_attack: int = 0
    magic_defense: int = 0
    speed: int = 0


class PanelStats(BaseModel):
    """
    面板属性数据块。

    存储计算后的最终六维面板属性值。

    Attributes:
        hp: 最终生命
        physical_attack: 最终物攻
        physical_defense: 最终物防
        magic_attack: 最终魔攻
        magic_defense: 最终魔防
        speed: 最终速度
    """
    hp: int
    physical_attack: int
    physical_defense: int
    magic_attack: int
    magic_defense: int
    speed: int


@dataclass(frozen=True)
class NatureRule:
    """
    性格规则数据类。

    定义性格对属性的修正规则：
    - 正面修正属性 +20%（默认倍率 1.2）
    - 负面修正属性 -10%（默认倍率 0.9）
    - 其他属性不变（默认倍率 1.0）

    Attributes:
        nature_id: 性格标识
        positive_stat: 正面修正属性键
        negative_stat: 负面修正属性键
        positive_multiplier: 正面修正倍率，默认 1.2
        negative_multiplier: 负面修正倍率，默认 0.9
        neutral_multiplier: 中性修正倍率，默认 1.0
    """
    nature_id: str
    positive_stat: StatKey
    negative_stat: StatKey
    positive_multiplier: Decimal = Decimal("1.2")
    negative_multiplier: Decimal = Decimal("0.9")
    neutral_multiplier: Decimal = Decimal("1.0")

    def multiplier_for(self, stat_key: StatKey) -> Decimal:
        """
        获取指定属性的修正倍率。

        Args:
            stat_key: 属性键

        Returns:
            Decimal: 该属性的修正倍率
        """
        if stat_key == self.positive_stat:
            return self.positive_multiplier
        if stat_key == self.negative_stat:
            return self.negative_multiplier
        return self.neutral_multiplier


class StatCalculator:
    """
    PVP 面板属性计算器。

    根据种族资质、个体资质和性格计算最终面板属性。
    使用 PVP 简化公式，等级默认 60，成长值固定（生命 100，非生命 50）。

    说明：玩家录入的是展示个体资质；PVP 公式中的有效个体资质按展示值 * 6 带入。
    面板取整采用分段 ROUND_HALF_UP，避免 Python round 的 bankers rounding。

    Example:
        calculator = StatCalculator()
        panel_stats = calculator.calculate_panel_stats(base, individual, nature)
    """

    @staticmethod
    def calculate_panel_stats(
        base: BaseTalentBlock,
        individual: IndividualTalentDistribution,
        nature: NatureRule,
        level: int = 60,
    ) -> PanelStats:
        """
        计算完整六维面板属性。

        Args:
            base: 种族资质数据块
            individual: 个体资质分布数据块
            nature: 性格规则

        Returns:
            PanelStats: 计算后的六维面板属性
        """
        return PanelStats(
            hp=StatCalculator.calculate_hp(
                base.hp,
                individual.hp,
                nature.multiplier_for(StatKey.HP),
                level,
            ),
            physical_attack=StatCalculator.calculate_non_hp(
                base.physical_attack,
                individual.physical_attack,
                nature.multiplier_for(StatKey.PHYSICAL_ATTACK),
                level,
            ),
            physical_defense=StatCalculator.calculate_non_hp(
                base.physical_defense,
                individual.physical_defense,
                nature.multiplier_for(StatKey.PHYSICAL_DEFENSE),
                level,
            ),
            magic_attack=StatCalculator.calculate_non_hp(
                base.magic_attack,
                individual.magic_attack,
                nature.multiplier_for(StatKey.MAGIC_ATTACK),
                level,
            ),
            magic_defense=StatCalculator.calculate_non_hp(
                base.magic_defense,
                individual.magic_defense,
                nature.multiplier_for(StatKey.MAGIC_DEFENSE),
                level,
            ),
            speed=StatCalculator.calculate_non_hp(
                base.speed,
                individual.speed,
                nature.multiplier_for(StatKey.SPEED),
                level,
            ),
        )

    @staticmethod
    def matches_legacy_panel(
        stored: dict, base: BaseTalentBlock, individual: IndividualTalentDistribution,
        nature: NatureRule,
    ) -> bool:
        """仅识别按旧版十进制公式生成的完整六维缓存，保留手录或缺项面板。"""
        for stat, talent in base.model_dump().items():
            iv = StatCalculator.effective_individual_talent(getattr(individual, stat))
            multiplier = nature.multiplier_for(StatKey(stat))
            core = 2 * talent + iv
            if stat == "hp":
                old = StatCalculator.round_half_up((70 + core * Decimal("0.85")) * multiplier) + 100
            else:
                raw = StatCalculator.round_half_up(10 + core * Decimal("0.55"))
                old = StatCalculator.round_half_up(raw * multiplier) + 50
            if stored.get(stat) != old:
                return False
        return True

    @staticmethod
    def _base_stat(base: int, talent: int, *, hp: bool, level: int) -> int:
        """基础段逐步保留单精度。先除后乘，避免 core=210 的半点偏差。"""
        core = 2 * base + int(StatCalculator.effective_individual_talent(talent))
        ratio = c_float(core / (100 if hp else 200)).value
        scaled = c_float(ratio * (level + (25 if hp else 50))).value
        return floor(c_float(c_float(scaled + (level if hp else 0)).value + 10).value + 0.5)

    @staticmethod
    def calculate_hp(
        base_talent: int, individual_talent: int, nature_multiplier: Decimal, level: int = 60,
    ) -> int:
        """生命与非生命均先对基础段取整，再修正性格，最后加成长值。"""
        base = StatCalculator._base_stat(base_talent, individual_talent, hp=True, level=level)
        return StatCalculator.round_half_up(base * nature_multiplier) + 100

    @staticmethod
    def calculate_non_hp(
        base_talent: int,
        individual_talent: int,
        nature_multiplier: Decimal,
        level: int = 60,
    ) -> int:
        """物攻、物防、魔攻、魔防、速度使用同一基础段。"""
        base = StatCalculator._base_stat(base_talent, individual_talent, hp=False, level=level)
        return StatCalculator.round_half_up(base * nature_multiplier) + 50

    @staticmethod
    def effective_individual_talent(individual_talent: int) -> Decimal:
        """把玩家录入的个体资质转换为 PVP 公式使用的有效个体资质。"""
        return Decimal(individual_talent) * PVP_INDIVIDUAL_TALENT_MULTIPLIER

    @staticmethod
    def round_half_up(value: Decimal) -> int:
        """标准四舍五入，避免 Python 内置 round 的 bankers rounding。"""
        return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
