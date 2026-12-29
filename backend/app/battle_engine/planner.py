"""按一次使用产生候选变化。只读、可重放，不在预览时消耗触发次数。"""

from dataclasses import dataclass, replace
from typing import Literal

from app.battle_engine.choices import selected_pending, unresolved_selected, validate_choices
from app.battle_engine.compiler import CompiledBranch, Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.mechanisms import Change, NotTriggered
from app.battle_engine.schema import Definition, Slot, Use
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type, element_type_matches
from app.core.enums import Side
from app.services.data_packages.archive import digest, encode


@dataclass(frozen=True)
class Decision:
    key: str
    definition_id: str
    branch: str
    phase: str
    source_slot: str | None
    target: str | None
    status: Literal["proposed", "skipped", "unknown", "duplicate", "conflict"]
    reason: str
    change: Change | None = None
    growth: tuple[str, str, int] | None = None


@dataclass(frozen=True)
class Plan:
    fingerprint: str
    before: Use
    decisions: tuple[Decision, ...]
    pending: tuple[str, ...]

    @property
    def proposed(self) -> tuple[Decision, ...]:
        return tuple(d for d in self.decisions if d.status == "proposed")

    @property
    def selection_blocked(self) -> bool:
        return any(
            d.phase == "selection"
            and (
                not d.change
                or d.change.unit != "charge_cancelled"
                or (
                    self.before.charge and self.before.charge.outcome in ("interrupted", "defeated")
                )
            )
            for d in self.decisions
        )

    @property
    def choice_blocked(self) -> bool:
        return any(d.phase == "skill_choice" for d in self.decisions)


@dataclass(frozen=True)
class HitSequence:
    """按实际命中段保存独立提案。每段可分别确认、抵抗、免疫或重试。"""

    fingerprint: str
    action_id: str
    hit_count: int
    blocked: tuple[Decision, ...]
    hits: tuple[Plan, ...]


def _instances(definition: Definition, use: Use) -> tuple[Slot | None, ...]:
    if definition.kind == "trait":
        return (None,) if use.form_id in definition.elf_ids else ()
    return tuple(s for s in use.slots if s.skill_id == definition.id)


def _evaluate(
    item: CompiledBranch, use: Use, slot: Slot | None, applied: frozenset[str],
    program: Program,
) -> Decision:
    branch, definition = item.branch, item.definition
    source = slot.slot_id if slot else None
    target = {
        "actor": use.actor_id,
        "opponent": use.opponent_id,
        "source_slot": source,
        "field": "field",
        "actor_side": f"side:{use.side}",
        "opponent_side": "side:enemy" if use.side == Side.SELF else "side:self",
    }[branch.target]
    # action_id 由调用方分配，补录和多段沿用同一使用序号。替换版本不得绕过去重。
    key_parts = [
        use.battle_id,
        use.action_id if branch.phase != "after_effect" else None,
        use.use_index if branch.phase != "after_effect" else None,
        use.side,
        use.actor_id,
        definition.kind,
        definition.id,
        branch.key,
        source,
        target,
        use.hit_index if branch.phase == "after_hit" else None,
    ]
    # 仅新能力增加事实维度，既有分支保持原去重键和已保存记录的兼容。
    if branch.operation == "applied_status":
        key_parts.append(sorted({e.event_id for e in use.confirmed_effects}))
    if branch.operation == "shuffle_slots":
        # 同一实际回合只接受一次排列，采集包装 ID 和使用序号变化不能重新洗牌。
        key_parts[1] = use.history.turn if use.history else None
        key_parts[2] = None
    if branch.operation == "threat_watch" and branch.phase == "turn_start":
        # 同一实际回合只发一次奖励，采集重试和额外使用次数不增加叠层。
        key_parts[1] = use.history.turn if use.history else None
        key_parts[2] = None
    if branch.operation == "successor_benefit":
        # 离场是单个实际事件，采集重试中的使用序号不能重复生成接收凭据。
        key_parts[2] = None
    if branch.operation == "entry_copy_skill":
        entry = use.conditions.entry if use.conditions else None
        key_parts[1] = entry.entry_event_id if entry else None
        key_parts[2] = None
    if branch.phase == "reaction":
        # 同一结果被不同采集调用重试时仍只触发一次，不依赖外层行动包装 ID。
        key_parts[1] = use.reaction.event_id if use.reaction else None
        key_parts[2] = None
        key_parts.append(use.reaction.event_id if use.reaction else None)
    if branch.operation == "profile_effect" and branch.phase == "entry":
        # 同次入场更换采集包装不能重复发奖，返场则以新的入场事件独立结算。
        entry = use.conditions.entry if use.conditions else None
        key_parts[1] = entry.entry_event_id if entry else None
        key_parts[2] = None
    if branch.operation == "lethal_trait":
        key_parts[1] = use.lethal_damage.event_id if use.lethal_damage else None
        key_parts[2] = None
    if branch.operation == "milestone_growth":
        # 整局原精灵原技能的门槛奖励。行动、结果事件和槽号均不能使其重复领取。
        key_parts = [use.battle_id, use.side, use.actor_id, definition.id,
                     branch.key, "milestone_growth"]
    if branch.operation == "lifecycle_value" and item.mechanism.once_scope:
        key_parts = [use.battle_id, use.side, use.actor_id, definition.id, branch.key,
                     item.mechanism.once_scope]
        if item.mechanism.once_scope == "turn":
            key_parts.append(use.history.turn if use.history else None)
        if item.mechanism.moved_skill_only:
            key_parts.append(use.reaction.skill_id if use.reaction else None)
    key = digest(encode(key_parts))
    result = Decision(key, definition.id, branch.key, branch.phase, source, target, "unknown", "")
    # 已确认整招打断时，成功使用后的奖励不再发放。已发生的逐段命中、
    # 实际施加和驱散事实各自处理，不能回滚此前已经结算的段。
    if (
        use.trigger == "skill"
        and use.skill_completion == "interrupted"
        and (branch.phase == "after_use")
    ):
        return replace(result, status="skipped", reason="技能被打断，取消使用后的效果")
    if branch.phase == "after_hit":
        if use.hit_result is None or use.hit_result == "unknown":
            return replace(result, reason="当前连击段是否命中尚未确认")
        prevented = branch.operation == "heal_from_damage_reduced" and use.hit_result == "blocked"
        if use.hit_result != "connected" and not prevented:
            return replace(result, status="skipped", reason=f"当前连击段未命中（{use.hit_result}）")
    if (
        slot
        and use.trigger == "skill"
        and branch.listen != "carried_slot"
        and (slot.slot_id == use.used_slot) != (branch.listen == "used_slot")
    ):
        return replace(result, status="skipped", reason="技能槽不匹配")
    if branch.slot_positions is not None and slot is not None:
        if use.used_slot_position == 0:
            return replace(result, reason="实际出招槽位未确认")
        slot_position = use.used_slot_position or next(
            (index + 1 for index, item in enumerate(use.slots) if item.slot_id == slot.slot_id),
            None,
        )
        if slot_position not in branch.slot_positions:
            return replace(
                result,
                status="skipped",
                reason=f"技能位于{slot_position or '未知'}号位，位置条件不满足",
            )
    actual = next((s for s in use.slots if s.slot_id == use.used_slot), None)
    if not use.confirmed or (actual and not actual.confirmed) or (slot and not slot.confirmed):
        return replace(result, reason="行动或携带技能尚未确认")
    if target is None:
        return replace(result, reason="缺少目标")
    if (branch.operation == "threat_watch" and use.threat_assessment
            and use.threat_assessment.trait_id != definition.id):
        return replace(result, reason="威胁确认不属于本条特性")
    if (branch.operation == "response_evolution" and use.response_progress
            and use.response_progress.trait_id != definition.id):
        return replace(result, reason="应对进度不属于本条特性")
    if key in applied:
        return replace(result, status="duplicate", reason="已结算，跳过重复触发")
    if branch.choice_id:
        if use.choices is None:
            return replace(result, reason="本次技能的选择结果未知")
        selected = next((item for item in use.choices if item.choice_id == branch.choice_id), None)
        if selected is None:
            return replace(result, status="skipped", reason="本次没有提交该选择")
        if selected.option_id != branch.choice_option:
            return replace(result, status="skipped", reason="选择了其他执行效果")
    condition = getattr(item.mechanism, "when", None) or getattr(item.mechanism, "condition", None)
    if condition is not None:
        try:
            if not condition.factor(use):
                return replace(result, status="skipped", reason="选择或行动条件不满足")
        except MissingFact as exc:
            return replace(result, reason=str(exc))
    if item.mechanism.response:
        if use.response is None:
            return replace(result, reason="缺少应对结果")
        if use.response != item.mechanism.response:
            return replace(result, status="skipped", reason="应对条件不满足")
    if branch.element:
        if canonical_element_type(use.element) not in ELEMENT_ALIASES.values():
            return replace(result, reason="实际技能系别未知")
        if not element_type_matches(branch.element, use.element):
            return replace(result, status="skipped", reason="系别不匹配")
    reason = "条件满足"
    if gate := item.mechanism.requires:
        count = gate.read(use)
        if count is None:
            return replace(result, reason=f"缺少完整历史 {gate.metric}")
        if branch.phase == "after_effect":
            if count >= gate.minimum:
                return replace(result, status="skipped", reason="此前已经达标")
            for fact in use.confirmed_effects:
                if fact.subject != gate.subject or fact.target_side == use.side:
                    continue
                if fact.target_side is None:
                    return replace(result, reason="本次状态目标阵营未知")
                count += fact.amount
        reason = f"{gate.metric} {count} / {gate.minimum}"
        if count < gate.minimum:
            return replace(result, status="skipped", reason=reason)
    if (
        use.trigger == "skill" and use.skill_completion == "unknown"
        and branch.phase == "after_use"
    ):
        return replace(result, reason="整招是否完成尚未确认")
    try:
        if branch.operation == "burst_inheritance":
            from app.battle_engine.burst_history import inherit_burst

            change = inherit_burst(program, use, item.mechanism.field, item.mechanism.per_effect)
        else:
            change = item.mechanism.propose(use, slot)
    except MissingFact as exc:
        return replace(result, reason=str(exc))
    except NotTriggered as exc:
        return replace(result, status="skipped", reason=str(exc))
    if branch.phase == "after_dispel" and change.value == 0:
        return replace(result, status="skipped", reason="实际驱散层数为零")
    growth = item.mechanism.growth()
    if (
        branch.operation in ("fact_value", "lifecycle_value")
        and branch.target == "source_slot"
        and change.unit in ("permanent_add", "permanent_reduce")
        and change.field in ("power", "energy", "hits")
        and change.value > 0
    ):
        growth = (
            change.field, "reduce" if change.unit == "permanent_reduce" else "add", change.value,
        )
    if branch.operation == "adjacent_growth":
        growth = (change.field,
                  "reduce" if change.unit == "permanent_reduce" else "add", change.value)
    return replace(result, status="proposed", reason=reason, change=change, growth=growth)


def _selection(
    program: Program, use: Use, actual: Slot, applied: frozenset[str]
) -> Decision | None:
    """先检查蓄力中唯一默认允许的聚能和规则包明确授权的改选。"""
    state = use.charge
    if not state or not state.ready_skill_id:
        return None
    key = digest(encode([use.battle_id, use.action_id, use.use_index, use.actor_id, "selection"]))
    blocked = Decision(
        key,
        actual.skill_id,
        "selection",
        "selection",
        actual.slot_id,
        use.actor_id,
        "unknown",
        "蓄力来源或释放回合不匹配",
    )
    if state.started_turn != state.turn - 1 or not any(
        item.branch.phase == "charge" and item.definition.id == state.ready_skill_id
        for item in program.branches
    ):
        return blocked
    if actual.skill_id == state.ready_skill_id:
        return None
    if actual.skill_id == DEFAULT_COMMON_SKILL_ID:
        return Decision(
            key,
            actual.skill_id,
            "selection",
            "selection",
            actual.slot_id,
            use.actor_id,
            "proposed",
            "蓄力期间允许使用聚能，原蓄力取消",
            Change("effect_charge_ready", 0, "charge_cancelled"),
        )
    if not program.rules.charge_selection:
        return replace(blocked, status="skipped", reason="蓄力期间只允许原技能、聚能或切换")
    for item in program.branches:
        if item.branch.phase != "selection":
            continue
        if item.definition.kind == "skill" and item.definition.id == actual.skill_id:
            return _evaluate(item, use, actual, applied, program)
        if item.definition.kind == "trait" and use.form_id in item.definition.elf_ids:
            return _evaluate(item, use, None, applied, program)
    return replace(blocked, status="skipped", reason="蓄力中没有改选该技能的权限")


def _switch_cancels_charge(use: Use) -> Decision | None:
    """切换行动会取消当前蓄力，但不替换为一招虚构的技能。"""
    state = use.charge
    if use.trigger != "exit" or not state or not state.ready_skill_id:
        return None
    key = digest(
        encode([use.battle_id, use.action_id, use.use_index, use.actor_id, "switch_charge_cancel"])
    )
    return Decision(
        key,
        state.ready_skill_id,
        "switch_charge_cancel",
        "selection",
        use.used_slot,
        use.actor_id,
        "proposed",
        "切换精灵，原蓄力技能取消",
        Change("effect_charge_ready", 0, "charge_cancelled"),
    )


def plan(program: Program, use: Use, applied: frozenset[str] = frozenset()) -> Plan:
    """不猜测同一目标上多个绝对写入的优先级。未实现内容与正常分支分开返回。"""
    from app.battle_engine.burst_history import step_changes, validate_burst_history
    from app.battle_engine.skill_grants import grant_decisions, grants_for_use, replaces_focus

    validate_burst_history(program, use)
    try:
        grants_for_use(program, use)
    except MissingFact as exc:
        return Plan(program.fingerprint, use, (Decision(
            digest(encode([use.battle_id, use.action_id, "skill_grant_input"])),
            "skill_grant", "input", "skill_choice", use.used_slot, use.actor_id,
            "unknown", str(exc),
        ),), ())
    if use.threat_assessment:
        definition = next((d for d in program.rules.definitions
                           if d.kind == "trait" and d.id == use.threat_assessment.trait_id), None)
        if (not definition or use.form_id not in definition.elf_ids
                or not any(b.operation == "threat_watch" for b in definition.branches)):
            raise ValueError("威胁确认与持有者特性不符")
    for result in use.pre_damage_effects:
        definition = next((d for d in program.rules.definitions
                           if d.id == result.skill_id and d.kind == "skill"), None)
        if (result.season != program.rules.season or result.version != program.rules.version
                or definition is None
                or result.definition_digest != digest(encode(definition.model_dump(mode="json")))):
            raise ValueError("伤害前施加结果属于其他规则版本或技能定义")
        if not any(b.operation == "staged_effect_power"
                   and b.params.get("part") == "effect"
                   and b.params.get("effect_id") == result.effect_id
                   and b.params.get("layers") == result.requested_layers
                   for b in definition.branches):
            raise ValueError("伤害前施加结果与来源技能请求不符")
    if use.response_progress:
        definition = next((d for d in program.rules.definitions
                           if d.id == use.response_progress.trait_id and d.kind == "trait"), None)
        if (not definition or use.form_id not in definition.elf_ids
                or not any(b.operation == "response_evolution" for b in definition.branches)):
            raise ValueError("应对进度与当前持有者的特性不符")
    pending = tuple(
        f"{d.id} {reason}"
        for d in program.rules.definitions
        if _instances(d, use)
        for reason in selected_pending(d, use)
    )
    decisions = []
    missing_choices = validate_choices(program, use)
    for choice in missing_choices:
        decisions.append(
            Decision(
                digest(
                    encode([use.battle_id, use.action_id, use.use_index, use.actor_id, choice.id])
                ),
                next(s.skill_id for s in use.slots if s.slot_id == use.used_slot),
                choice.id,
                "skill_choice",
                use.used_slot,
                use.actor_id,
                "unknown",
                "需要玩家确认本次技能的二选一结果",
            )
        )
    if missing_choices:
        return Plan(program.fingerprint, use, tuple(decisions), pending)
    for reason in unresolved_selected(program, use):
        decisions.append(
            Decision(
                digest(encode([use.battle_id, use.action_id, use.use_index, reason])),
                next(s.skill_id for s in use.slots if s.slot_id == use.used_slot),
                "unresolved_choice",
                "skill_choice",
                use.used_slot,
                use.actor_id,
                "unknown",
                reason,
            )
        )
    if unresolved_selected(program, use):
        return Plan(program.fingerprint, use, tuple(decisions), pending)
    if cancellation := _switch_cancels_charge(use):
        decisions.append(cancellation)
    writers: dict[tuple[str | None, str], list[int]] = {}
    phases = ("on_use", "after_use", "after_dispel", "after_effect")
    if use.hit_index is not None:
        phases = (*phases, "after_hit")
    if use.trigger != "skill":
        phases = (use.trigger,)
    else:
        actual = next(s for s in use.slots if s.slot_id == use.used_slot)
        release_use = use
        if choice := _selection(program, use, actual, applied):
            decisions.append(choice)
            partial = Plan(program.fingerprint, use, tuple(decisions), pending)
            if partial.selection_blocked:
                return partial
            # 原招已取消。若新招也需蓄力，必须重新准备或独立满足免蓄力条件。
            release_use = use.model_copy(
                update={
                    "charge": use.charge.model_copy(
                        update={"ready_skill_id": None, "started_turn": None}
                    )
                }
            )
        for item in program.branches:
            if item.branch.phase != "charge" or item.definition.id != actual.skill_id:
                continue
            check = _evaluate(item, release_use, actual, applied, program)
            decisions.append(check)
            if not check.change or check.change.unit not in ("charge_released", "charge_bypassed"):
                return Plan(program.fingerprint, use, tuple(decisions), pending)
        if step := use.step_inheritance:
            identity = [use.battle_id, use.action_id, use.use_index, step.entry_id, step.skill_id]
            try:
                if not use.confirmed:
                    raise MissingFact("踏雷继承需要确认出招")
                for field, change in step_changes(program, use):
                    enemy = field == "opponent_energy_cost"
                    key = digest(encode([*identity, "step", field]))
                    decisions.append(Decision(
                        key, step.skill_id, "step_inherit_" + field,
                        "after_use" if enemy else "on_use", use.used_slot,
                        use.opponent_id if enemy else use.used_slot,
                        "duplicate" if key in applied else "proposed", "踏雷返场继承",
                        None if key in applied else change,
                    ))
            except MissingFact as exc:
                decisions.append(Decision(
                    digest(encode([*identity, "step"])), step.skill_id, "step_inherit_unknown",
                    "on_use", use.used_slot, use.actor_id, "unknown", str(exc),
                ))
    for phase in phases:
        for item in program.branches:
            if item.branch.phase != phase:
                continue
            if item.branch.operation == "skill_grant":
                continue
            if item.branch.operation == "skill_morph" and use.used_slot in use.morphed_slots:
                continue
            if (use.trigger == "skill" and item.definition.id == DEFAULT_COMMON_SKILL_ID
                    and replaces_focus(program, use)):
                continue
            instances = _instances(item.definition, use)
            if item.branch.operation == "milestone_growth" or (
                item.branch.operation == "lifecycle_value" and item.mechanism.once_scope
            ):
                if use.trigger == "skill" and item.branch.listen == "used_slot":
                    instances = tuple(s for s in instances
                                      if s is not None and s.slot_id == use.used_slot)
                instances = instances[:1]
            for slot in instances:
                attempts = (use,)
                if item.branch.operation == "applied_status" and use.confirmed_effects:
                    # 每段施加独立触发。混合补录 A/B 时已执行的 A 仍可正确跳过。
                    unique = {e.event_id: e for e in use.confirmed_effects}
                    attempts = tuple(
                        use.model_copy(update={"confirmed_effects": (fact,)})
                        for fact in unique.values()
                    )
                for attempt in attempts:
                    result = _evaluate(item, attempt, slot, applied, program)
                    if result.change and result.change.unit in ("set", "weather_turn_ends"):
                        name = (
                            "weather"
                            if result.change.unit == "weather_turn_ends"
                            else result.change.field
                        )
                        field = (result.target, name)
                        writers.setdefault(field, []).append(len(decisions))
                    decisions.append(result)
    decisions.extend(grant_decisions(program, use, applied))
    for indexes in writers.values():
        if len(indexes) > 1:
            for index in indexes:
                decisions[index] = replace(
                    decisions[index], status="conflict", change=None, reason="写入顺序未确定"
                )
    return Plan(program.fingerprint, use, tuple(decisions), pending)


def plan_hits(
    program: Program,
    use: Use,
    hit_count: int,
    applied: frozenset[str] = frozenset(),
    hit_results: tuple[Literal["connected", "blocked", "missed", "unknown"], ...] | None = None,
) -> HitSequence:
    """先按最终连击数展开，再为每段生成独立状态、回复等效果提案。"""
    if use.trigger != "skill" or not use.confirmed:
        raise ValueError("逐段结算需要已确认的技能行动")
    if not 1 <= hit_count <= 99:
        raise ValueError("连击段数必须在 1 至 99 之间")
    if hit_results is not None and len(hit_results) != hit_count:
        raise ValueError("逐段结果数量必须与连击段数一致")
    whole = plan(program, use, applied)
    blocked = tuple(
        d
        for d in whole.decisions
        if d.phase == "skill_choice"
        or d.phase == "selection"
        and whole.selection_blocked
        or d.phase == "charge"
        and (not d.change or d.change.unit not in ("charge_released", "charge_bypassed"))
    )
    if blocked:
        return HitSequence(program.fingerprint, use.action_id, hit_count, blocked, ())
    hits = tuple(
        _per_hit_plan(
            plan(
                program,
                use.model_copy(
                    update={
                        "hit_index": index,
                        "hit_count": hit_count,
                        "hit_result": hit_results[index - 1] if hit_results else "connected",
                    }
                ),
                applied,
            )
        )
        for index in range(1, hit_count + 1)
    )
    return HitSequence(program.fingerprint, use.action_id, hit_count, (), hits)


def _per_hit_plan(result: Plan) -> Plan:
    """连击展开仅回传该段动作，避免使用后奖励按命中数重复结算。"""
    return replace(result, decisions=tuple(d for d in result.decisions if d.phase == "after_hit"))


def apply_slot_swap(use: Use, decision: Decision) -> Use:
    """将已确认的换槽提案应用到后续行动快照，不写数据库或回改原行动。"""
    change = decision.change
    if decision.status != "proposed" or change is None or change.unit != "swap_adjacent_slots":
        raise ValueError("需要已提出的相邻技能槽交换提案")
    if change.related_slots is None or len(set(change.related_slots)) != 2:
        raise ValueError("技能槽交换提案缺少两个目标槽位")
    positions = {slot.slot_id: index for index, slot in enumerate(use.slots)}
    try:
        first, second = (positions[slot_id] for slot_id in change.related_slots)
    except KeyError as exc:
        raise ValueError("技能槽交换提案与后续快照不匹配") from exc
    slots = list(use.slots)
    left, right = slots[first], slots[second]
    slots[first] = left.model_copy(
        update={
            "skill_id": right.skill_id,
            "power": right.power,
            "energy": right.energy,
            "power_is_runtime": right.power_is_runtime,
            "energy_is_runtime": right.energy_is_runtime,
            "confirmed": right.confirmed,
        }
    )
    slots[second] = right.model_copy(
        update={
            "skill_id": left.skill_id,
            "power": left.power,
            "energy": left.energy,
            "power_is_runtime": left.power_is_runtime,
            "energy_is_runtime": left.energy_is_runtime,
            "confirmed": left.confirmed,
        }
    )
    return use.model_copy(update={"slots": tuple(slots)})
