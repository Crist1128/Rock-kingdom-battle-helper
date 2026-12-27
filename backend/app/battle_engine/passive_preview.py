"""候选受击特性使用冻结的对方形态和条件，不读取数据库当前场面。"""

from decimal import Decimal

from app.battle_engine.charge_defense import stage_components
from app.battle_engine.compiler import Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.mechanisms import PassiveStats
from app.battle_engine.schema import Use
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.modifier_resolver import stat_stage_multiplier


def resolve_passive_defense(
    program: Program,
    use: Use,
    context: DamageFormulaContext,
    unknown: list[str],
    *,
    category: str,
) -> DamageFormulaContext:
    """候选防御贡献按目标单独计算，已有正式冻结贡献时避免重复加入。"""
    frozen = context.rule_resolution_details.get("conditional_trait_stats", [])
    if any(isinstance(row, dict) and row.get("role") == "defender" for row in frozen):
        return context
    definitions = [
        b
        for b in program.branches
        if b.definition.kind == "trait"
        and isinstance(b.mechanism, PassiveStats)
        and b.mechanism.rule.stat in ("dual_defense", "physical_defense")
        and (b.mechanism.rule.stat != "physical_defense" or category == "physical")
    ]
    if not definitions:
        return context
    facts = use.conditions
    if not facts or not facts.opponent_form_id:
        unknown.append("防御方特性形态未确认，未计入持续特性")
        return context
    matches = [b for b in definitions if facts.opponent_form_id in b.definition.elf_ids]
    if not matches:
        return context
    if len(matches) != 1:
        unknown.append("防御方持续特性存在重复绑定，未叠加")
        return context
    branch = matches[0]
    rule = branch.mechanism.rule
    marks = context.snapshot_payload
    starfall = None
    if isinstance(marks, list):
        starfall = sum(
            row.get("layers", 0)
            for row in marks
            if isinstance(row, dict)
            and row.get("owner_scope") == "side"
            and row.get("owner_side") == use.side
            and row.get("effect_id") == "effect_starfall_mark"
        )
    try:
        percent = rule.evaluate(
            energy=use.opponent_energy,
            costs=facts.opponent_skill_costs,
            starfall=starfall,
        )
    except MissingFact as exc:
        unknown.append(str(exc))
        return context
    values = stage_components(context)
    if values is None:
        unknown.append("原攻防分项未知，未叠加防御方持续特性")
        return context
    values[2] += Decimal(percent) / 100
    names = ("attack_up", "attack_down", "defense_up", "defense_down")
    return context.model_copy(
        update={
            "stat_stage_multiplier": stat_stage_multiplier(*values),
            "rule_resolution_details": {
                **context.rule_resolution_details,
                "passive_defense": dict(
                    definition_id=branch.definition.id,
                    percent=percent,
                    stat=rule.stat,
                ),
                "stat_stage_multiplier": {
                    **dict(zip(names, map(str, values), strict=True)),
                    "source": "snapshot_stat_modifiers",
                },
            },
        }
    )
