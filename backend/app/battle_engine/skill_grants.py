"""特性追加巧变和选择的共用解析。授予不改写技能定义或原技能的永久成长。"""

from dataclasses import dataclass

from app.battle_engine.compiler import CompiledBranch, Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.mechanisms import Change
from app.battle_engine.schema import ChoiceOption, SkillChoice, Use
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import canonical_element_type
from app.services.data_packages.archive import digest, encode


@dataclass(frozen=True)
class Grant:
    source: CompiledBranch
    owner_id: str
    entry_id: str | None

    @property
    def choice_id(self) -> str:
        return f"grant_{self.source.definition.id}_{self.source.branch.key}"


def grants_for_use(program: Program, use: Use) -> tuple[Grant, ...]:
    """自身特性按冻结形态匹配，外部来源需绑定原文摘要和已确认有效期。"""
    grants = []
    entry = use.conditions.entry if use.conditions else None
    for item in program.branches:
        if item.branch.operation != "skill_grant":
            continue
        if use.form_id in item.definition.elf_ids:
            grants.append(Grant(item, use.actor_id, entry.entry_event_id if entry else None))
    for source in use.grant_sources or ():
        definition = next((d for d in program.rules.definitions
                           if d.kind == "trait" and d.id == source.trait_id), None)
        if (not definition or source.form_id not in definition.elf_ids
                or source.definition_digest != digest(encode(definition.model_dump(mode="json")))):
            raise ValueError("外部技能授予来源的特性、形态或规则摘要不符")
        if source.owner_id == use.actor_id and (
            source.form_id != use.form_id or not entry
            or source.entry_event_id != entry.entry_event_id
        ):
            raise ValueError("自身技能授予来源必须属于当前形态和本次入场")
        items = [i for i in program.branches
                 if i.definition.id == definition.id and i.branch.operation == "skill_grant"]
        if not items:
            raise ValueError("外部特性未声明技能授予能力")
        if not source.active or source.owner_id == use.actor_id:
            continue
        for item in items:
            kind = item.mechanism.kind
            if (kind == "field_morph" and source.owner_id == use.opponent_id
                    and source.side != use.side
                    or kind == "bug_song_morph" and source.side == use.side):
                grants.append(Grant(item, source.owner_id, source.entry_event_id))
    opponent_form = use.conditions.opponent_form_id if use.conditions else None
    if (use.trigger == "skill" and opponent_form
            and any(i.branch.operation == "skill_grant"
                    and i.mechanism.kind == "field_morph"
                    and opponent_form in i.definition.elf_ids for i in program.branches)
            and not any(s.owner_id == use.opponent_id for s in use.grant_sources or ())):
        raise MissingFact("已知对手具有魔术帽，仍需确认当前有效的外部授予来源")
    if use.trigger != "skill":
        return ()
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    skill = next((d for d in program.rules.definitions
                  if d.kind == "skill" and d.id == slot.skill_id), None)
    basis = skill.provenance.basis if skill and skill.provenance else None
    result = []
    for grant in grants:
        rule = grant.source.mechanism
        if rule.kind == "focus_steal_choice":
            matches = slot.skill_id == DEFAULT_COMMON_SKILL_ID
        else:
            if not basis:
                raise MissingFact("当前技能系别与类别未知，无法解析特性追加规则")
            element = canonical_element_type(basis.element)
            matches = (
                rule.kind == "field_morph"
                or rule.kind == "sound_morph" and slot.skill_id in rule.skill_ids_filter
                or rule.kind == "bug_song_morph" and element == "bug"
                or rule.kind == "wing_drain_choice" and element == "wing"
                and basis.category in ("physical", "magic")
            )
        if matches:
            result.append(grant)
    return tuple(result)


def granted_choices(program: Program, use: Use) -> tuple[SkillChoice, ...]:
    result = []
    for grant in grants_for_use(program, use):
        rule = grant.source.mechanism
        if rule.kind not in ("wing_drain_choice", "focus_steal_choice"):
            continue
        label = (f"能耗 +{rule.cost_add}，逐段吸血 {rule.lifesteal_percent}%"
                 if rule.kind == "wing_drain_choice" else f"改为偷取敌方 {rule.steal_amount} 能量")
        result.append(SkillChoice(id=grant.choice_id, options=(
            ChoiceOption(id="normal", label="使用原效果"),
            ChoiceOption(id="enhanced", label=label),
        )))
    return tuple(result)


def replaces_focus(program: Program, use: Use) -> bool:
    chosen = {c.choice_id: c.option_id for c in use.choices or ()}
    return any(g.source.mechanism.kind == "focus_steal_choice"
               and chosen.get(g.choice_id) == "enhanced" for g in grants_for_use(program, use))


def grant_decisions(program: Program, use: Use, applied: frozenset[str]):
    """使用相同原事件和逐段去重键展开提案。预演不确认任何随机身份或实际治疗。"""
    from app.battle_engine.planner import Decision

    if use.trigger != "skill":
        return ()
    slot = next(s for s in use.slots if s.slot_id == use.used_slot)
    skill = next((d for d in program.rules.definitions
                  if d.kind == "skill" and d.id == slot.skill_id), None)
    basis = skill.provenance.basis if skill and skill.provenance else None
    native_morph = bool(skill and any(b.operation == "skill_morph" for b in skill.branches))
    selected = {c.choice_id: c.option_id for c in use.choices or ()}
    results, pools = [], set()
    for grant in grants_for_use(program, use):
        rule, source = grant.source.mechanism, grant.source

        def emit(suffix, phase, target, change=None, reason="条件满足", status="proposed",
                 source=source, grant=grant):
            key = digest(encode([use.battle_id, use.action_id, use.use_index, use.actor_id,
                                 slot.slot_id, slot.skill_id, source.definition.id,
                                 source.branch.key, grant.owner_id, grant.entry_id, suffix,
                                 use.hit_index if phase == "after_hit" else None]))
            if key in applied:
                change, status, reason = None, "duplicate", "已结算，跳过重复触发"
            results.append(Decision(key, source.definition.id, source.branch.key + "." + suffix,
                                    phase, slot.slot_id, target, status, reason, change))

        if not use.confirmed or not slot.confirmed:
            emit("confirmation", "on_use", use.actor_id,
                 reason="实际出招尚未确认", status="unknown")
            continue
        if rule.kind.endswith("morph"):
            if native_morph or slot.slot_id in use.morphed_slots:
                continue
            pool = ("skill:" + rule.replacement_id if rule.kind == "bug_song_morph"
                    else "element:" + canonical_element_type(basis.element))
            # 多个完全相同的授予不让一次使用变成多次随机巧变。
            if pool in pools:
                continue
            pools.add(pool)
            if use.skill_completion == "interrupted":
                continue
            if use.skill_completion != "completed":
                emit("morph", "after_use", slot.slot_id,
                     reason="技能完成情况未确认，不提前巧变", status="unknown")
            else:
                emit("morph", "after_use", slot.slot_id,
                     Change(pool, 1, "request_random_skill_morph"))
        elif selected.get(grant.choice_id) == "enhanced":
            if rule.kind == "wing_drain_choice":
                emit("cost", "on_use", use.actor_id,
                     Change("energy", rule.cost_add, "current_cost_add"))
                if use.hit_index is not None and use.hit_result == "connected":
                    if use.hit_damage is None:
                        emit("lifesteal", "after_hit", use.actor_id,
                             reason="需确认本段实际伤害后计算吸血", status="unknown")
                    else:
                        emit("lifesteal", "after_hit", use.actor_id,
                             Change("hp", use.hit_damage * rule.lifesteal_percent // 100,
                                    "requested_heal_value"))
            elif rule.kind == "focus_steal_choice":
                if use.skill_completion == "interrupted":
                    continue
                if use.skill_completion != "completed" or not use.opponent_id:
                    emit("steal", "after_use", use.actor_id,
                         reason="需确认成功使用及实际偷能对象", status="unknown")
                    continue
                emit("steal_gain", "after_use", use.actor_id,
                     Change("energy", rule.steal_amount, "requested_gain"))
                if use.opponent_energy is None:
                    emit("steal_loss", "after_use", use.opponent_id,
                         reason="敌方实际能量未知", status="unknown")
                else:
                    emit("steal_loss", "after_use", use.opponent_id,
                         Change("energy", min(rule.steal_amount, use.opponent_energy),
                                "actual_loss"))
    morphs = [d for d in results if d.change and d.change.unit == "request_random_skill_morph"]
    if len({d.change.field for d in morphs}) > 1:
        from dataclasses import replace

        results = [replace(d, status="conflict", change=None,
                           reason="多个不同巧变范围同时授予，需确认局内实际结果及采用范围")
                   if d in morphs else d for d in results]
    return tuple(results)
