"""统一的伤害规则解析与公式分发入口。"""

from typing import Any

from sqlalchemy.orm import Session

from app.calculation.damage_calculator import DamageCalculator
from app.calculation.formula_context import CalculationPlaceholderResult, DamageFormulaContext
from app.calculation.rule_resolver import RuleResolver


def calculate_formula(context: DamageFormulaContext) -> CalculationPlaceholderResult:
    """使用唯一公式分发器计算已完成规则解析的上下文。"""
    return DamageCalculator().calculate(context)


def calculate_resolved_damage(
    db: Session,
    context: DamageFormulaContext,
    rule_payload: dict[str, Any] | None = None,
) -> tuple[CalculationPlaceholderResult, DamageFormulaContext]:
    """先解析通用规则，再交给公式计算器，统一返回结果和最终上下文。"""
    resolved_context = RuleResolver(db).resolve_damage_context(context, rule_payload or {})
    return calculate_formula(resolved_context), resolved_context
