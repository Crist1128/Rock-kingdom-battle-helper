"""读取候选中的二选一声明，验证玩家输入并筛选当前选项的待办。"""

from app.battle_engine.compiler import Program
from app.battle_engine.schema import Definition, SkillChoice, Use
from app.battle_engine.skill_grants import granted_choices


def available_choices(program: Program, use: Use) -> tuple[SkillChoice, ...]:
    """供后续界面或适配器读取选项，按本次实际使用的技能定位。"""
    if use.trigger != "skill":
        return ()
    actual = next(s for s in use.slots if s.slot_id == use.used_slot)
    definition = next(
        (d for d in program.rules.definitions if d.kind == "skill" and d.id == actual.skill_id),
        None,
    )
    return (definition.choices if definition else ()) + granted_choices(program, use)


def validate_choices(program: Program, use: Use) -> tuple[SkillChoice, ...]:
    """带选择声明的新候选严格校验选项，旧候选维持既有输入行为。"""
    choices = available_choices(program, use)
    if not choices:
        return ()
    allowed = {c.id: {o.id for o in c.options} for c in choices}
    selected = {c.choice_id: c.option_id for c in use.choices or ()}
    if any(key not in allowed or option not in allowed[key] for key, option in selected.items()):
        raise ValueError("本次选择不属于当前技能的可用选项")
    return tuple(c for c in choices if c.id not in selected)


def selected_pending(definition: Definition, use: Use) -> tuple[str, ...]:
    """全量待办仍存候选，只在本次预演中排除未选项的待办。"""
    if not definition.choices or use.trigger != "skill":
        return definition.pending
    actual = next(s for s in use.slots if s.slot_id == use.used_slot)
    if actual.skill_id != definition.id:
        return definition.pending
    selected = {c.choice_id: c.option_id for c in use.choices or ()}
    option_pending = {p for c in definition.choices for o in c.options for p in o.pending}
    active = {
        p
        for c in definition.choices
        for o in c.options
        if selected.get(c.id, o.id) == o.id
        for p in o.pending
    }
    return tuple(p for p in definition.pending if p not in option_pending or p in active)


def unresolved_selected(program: Program, use: Use) -> tuple[str, ...]:
    """当前选中选项仍含未建模效果时，阻止把部分结算当成完整执行。"""
    if use.trigger != "skill" or use.choices is None:
        return ()
    actual = next(s for s in use.slots if s.slot_id == use.used_slot)
    definition = next(
        (d for d in program.rules.definitions if d.kind == "skill" and d.id == actual.skill_id),
        None,
    )
    if not definition:
        return ()
    result = []
    for selected in use.choices:
        choice = next((c for c in definition.choices if c.id == selected.choice_id), None)
        if not choice:
            continue
        option = next((o for o in choice.options if o.id == selected.option_id), None)
        if option:
            result.extend(option.pending)
    return tuple(result)
