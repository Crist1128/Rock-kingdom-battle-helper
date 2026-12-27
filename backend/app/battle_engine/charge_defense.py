"""蓄力双防是状态存在期间的被动修正，不额外写入一份普通双防层数。"""

from decimal import Decimal, InvalidOperation

from app.battle_engine.compiler import Program
from app.battle_engine.mechanisms import ChargeOption
from app.battle_engine.schema import Use
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.modifier_resolver import stat_stage_multiplier


def _charging(use: Use, context: DamageFormulaContext) -> bool | None:
    """历史受击只看该次完整快照。当前试算可使用已冻结的敌方精灵状态。"""
    if context.snapshot_id is not None or context.snapshot_payload is not None:
        rows = context.snapshot_payload
        if not isinstance(rows, list) or not context.defender_elf_id or not context.defender_side:
            return None
        if context.defender_side == use.side:
            raise ValueError("受击方与攻击方阵营相同")
        for row in rows:
            if not isinstance(row, dict) or row.get("battle_id") != use.battle_id:
                raise ValueError("状态快照所属战斗不符")
        return any(
            row.get("owner_scope") == "elf"
            and row.get("owner_side") == context.defender_side
            and row.get("owner_elf_id") == context.defender_elf_id
            and row.get("effect_id") == "effect_charge_ready"
            and row.get("is_active")
            and row.get("remaining_turns") != 0
            for row in rows
        )
    if not use.opponent_id or use.opponent_effects is None:
        return None
    return any(e.effect_id == "effect_charge_ready" for e in use.opponent_effects)


def resolve_charge_defense(
    program: Program,
    use: Use,
    context: DamageFormulaContext,
    unknown: list[str],
) -> tuple[Decimal, dict | None]:
    """仅对相应形态应用已确认的加成，保留手填最终值，不重复乘算已有双防。"""
    stage = Decimal(str(context.stat_stage_multiplier))
    if context.display_power is not None or not program.rules.charge_selection:
        return stage, None
    form = use.conditions.opponent_form_id if use.conditions else None
    options = [
        b
        for b in program.branches
        if isinstance(b.mechanism, ChargeOption) and b.mechanism.defense_percent
    ]
    if not options:
        return stage, None
    option = next((b for b in options if form in b.definition.elf_ids), None)
    if form and not option:
        return stage, None
    active = _charging(use, context)
    if active is False:
        return stage, None
    if not option or active is None:
        unknown.append("缺少受击方当时的形态或蓄力状态，无法确定蓄力双防")
        return stage, None
    details = context.rule_resolution_details.get("stat_stage_multiplier")
    if isinstance(details, dict) and details.get("source") == "manual_payload":
        return stage, None
    values = stage_components(context)
    if values is None:
        unknown.append("已有属性倍率缺少可核对的攻防分项，未叠加蓄力双防")
        return stage, None
    percent = option.mechanism.defense_percent
    values[2] += Decimal(percent) / 100
    updated = stat_stage_multiplier(*values)
    return updated, dict(trait=option.definition.id, percent=percent, multiplier=str(updated))


def stage_components(context: DamageFormulaContext) -> list[Decimal] | None:
    """只有已知的攻防分项才能叠加临时修正，手填倍率保持原值。"""
    stage = Decimal(str(context.stat_stage_multiplier))
    details = context.rule_resolution_details.get("stat_stage_multiplier")
    if isinstance(details, dict) and details.get("source") == "manual_payload":
        return None
    try:
        if details:
            if not isinstance(details, dict) or details.get("source") != "snapshot_stat_modifiers":
                raise ValueError
            values = [
                Decimal(str(details[k]))
                for k in ("attack_up", "attack_down", "defense_up", "defense_down")
            ]
            if any(not x.is_finite() or x < 0 for x in values):
                raise ValueError
        else:
            values = [Decimal(0)] * 4
        if stat_stage_multiplier(*values) != stage:
            raise ValueError
    except (ValueError, InvalidOperation, KeyError):
        return None
    return values
