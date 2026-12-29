"""队伍共享迸发历史。只接受实际触发记录，随机结果仍须来自玩家的局内信息。"""

from collections.abc import Iterator

from app.battle_engine.compiler import CompiledBranch, Program
from app.battle_engine.conditions import MissingFact
from app.battle_engine.mechanisms import Change, NotTriggered
from app.battle_engine.schema import BurstEffectFact, BurstHistory, StepInheritance, Use
from app.services.data_packages.archive import digest, encode


def direct_burst(item: CompiledBranch) -> tuple[str, int] | None:
    """只收录已安装的直接效果，未知能力不能仅凭自报的数值冒充历史。"""
    branch, mechanism = item.branch, item.mechanism
    if branch.operation == "burst_modifier" and branch.revision == 1:
        return mechanism.field, mechanism.delta
    if branch.operation == "burst_use_count" and branch.revision == 1:
        return "use_count", mechanism.delta
    if (branch.operation == "lifecycle_value" and branch.revision == 1
            and branch.target == "opponent" and branch.phase == "after_use"
            and mechanism.field == "energy" and mechanism.unit == "ordinary_flat_add"
            and mechanism.metric is None and mechanism.other_metric is None
            and mechanism.when and mechanism.when.kind == "attack_skill"
            and len(mechanism.gates) == 1
            and mechanism.gates[0].metric == "burst_active"
            and mechanism.gates[0].comparison == "ge" and mechanism.gates[0].value == 1):
        return "opponent_energy_cost", mechanism.value
    return None


def effect_key(effect: BurstEffectFact) -> tuple[str, str, str, int]:
    """沿用正式历史的来源与效果身份，同一招重复使用不会增加种类。"""
    return effect.source_kind, effect.source_id, effect.field, effect.value


def _direct(program: Program, use: Use) -> Iterator[tuple[CompiledBranch, tuple[str, int]]]:
    """读取本次直接生效的来源，供历史捕获与避免重复叠加共同使用。"""
    actual = next(s for s in use.slots if s.slot_id == use.used_slot)
    for item in program.branches:
        source = direct_burst(item)
        if source is None:
            continue
        definition, branch = item.definition, item.branch
        if definition.kind == "skill" and definition.id != actual.skill_id:
            continue
        if definition.kind == "trait" and use.form_id not in definition.elf_ids:
            continue
        if branch.element:
            from app.core.element_aliases import element_type_matches

            if not use.element:
                raise MissingFact("直接迸发的出招系别未知，不能判断与继承是否重叠")
            if not element_type_matches(branch.element, use.element):
                continue
        try:
            item.mechanism.propose(use, actual if definition.kind == "skill" else None)
        except NotTriggered:
            continue
        yield item, source


def capture_burst(
    program: Program, use: Use, event_id: str,
) -> tuple[BurstEffectFact, ...]:
    """整次技能确认成功后捕获直接迸发，继承结果不重新注册为新种类。"""
    if (use.trigger != "skill" or not use.confirmed or not use.history or not event_id
            or use.skill_completion != "completed"):
        raise MissingFact("记录迸发需要实际事件、回合及成功完成的技能")
    actual = next(s for s in use.slots if s.slot_id == use.used_slot)
    if not actual.confirmed:
        raise MissingFact("本次使用的技能未确认")
    if not use.conditions or use.conditions.burst_active is None:
        raise MissingFact("本次迸发资格未知")
    if not use.conditions.burst_active:
        return ()
    return tuple(BurstEffectFact(
        battle_id=use.battle_id, side=use.side, event_id=event_id,
        action_id=use.action_id, use_index=use.use_index, turn=use.history.turn,
        actor_id=use.actor_id, form_id=use.form_id, source_kind=item.definition.kind,
        source_id=item.definition.id, branch=item.branch.key,
        definition_digest=digest(encode(item.definition.model_dump(mode="json"))),
        field=source[0], value=source[1],
    ) for item, source in _direct(program, use) if source[1] != 0)


def freeze_burst_history(
    program: Program, use: Use, effects: tuple[BurstEffectFact, ...], *, complete: bool,
) -> Use:
    """冻结当前行动前的历史，调用方应从真实事件流保证同回合的先后顺序。"""
    if not use.history:
        raise MissingFact("冻结迸发历史需要实际回合")
    history = BurstHistory(
        season=program.rules.season, version=program.rules.version,
        battle_id=use.battle_id, side=use.side, action_id=use.action_id,
        use_index=use.use_index, turn=use.history.turn, effects=effects, complete=complete,
    )
    after = Use.model_validate({**use.model_dump(), "burst_history": history})
    validate_burst_history(program, after)
    return after


def validate_burst_history(program: Program, use: Use) -> None:
    """来源摘要、能力、值和形态一并校验，不允许继承监听递归进入历史。"""
    if use.burst_history:
        _validate_history(program, use.burst_history)
    if use.step_inheritance:
        _validate_history(program, use.step_inheritance.history)


def _validate_history(program: Program, history: BurstHistory) -> None:
    if (history.season, history.version) != (program.rules.season, program.rules.version):
        raise ValueError("迸发历史与规则版本不符")
    for fact in history.effects:
        item = next((b for b in program.branches
                     if b.definition.kind == fact.source_kind and b.definition.id == fact.source_id
                     and b.branch.key == fact.branch), None)
        if (item is None or direct_burst(item) != (fact.field, fact.value)
                or fact.definition_digest != digest(encode(item.definition.model_dump(mode="json")))
                or item.definition.kind == "trait" and fact.form_id not in item.definition.elf_ids):
            raise ValueError("迸发历史的来源定义、效果或持有形态不符")


def _recorded_effect(program: Program, item: dict) -> BurstEffectFact | None:
    """按实际来源和数值核对选定版本。正式特性用名称标识，候选用定义 ID。"""
    origin = item.get("origin")
    kind, key = item.get("source_kind"), item.get("source_id")
    field, value = item.get("field"), item.get("value")
    if not isinstance(origin, dict) or not key or kind not in ("skill", "trait"):
        return None
    if kind == "skill" and key != origin.get("skill_id"):
        return None
    if item.get("effect_key") != f"{kind}:{key}:{field}:{value}":
        return None
    matches = [
        b for b in program.branches if b.definition.kind == kind
        and (b.definition.id == key if kind == "skill" else (
            b.definition.name == key and origin.get("form_id") in b.definition.elf_ids
        ))
        and direct_burst(b) == (field, value)
    ]
    if len(matches) != 1:
        return None
    branch, = matches
    try:
        return BurstEffectFact(
            battle_id=origin.get("battle_id"), side=origin.get("side"),
            event_id=item.get("source_event_id"), action_id=origin.get("action_id"),
            use_index=1, turn=origin.get("turn"), actor_id=origin.get("actor_id"),
            form_id=origin.get("form_id"), source_kind=kind, source_id=branch.definition.id,
            branch=branch.branch.key, field=field, value=value,
            definition_digest=digest(encode(branch.definition.model_dump(mode="json"))),
        )
    except ValueError:
        return None


def bind_recorded_inheritance(program: Program, use: Use, recorded: dict) -> Use:
    """只用出招载荷映射规则包。未记录、未确认或版本不匹配的历史不能按零种解析。"""
    if not use.history or use.trigger != "skill":
        return use
    effects = recorded.get("effects", [])
    if not isinstance(effects, list):
        raise ValueError("迸发继承效果记录格式无效")
    items = {i["effect_key"]: i for i in effects
             if isinstance(i, dict) and isinstance(i.get("effect_key"), str)}

    def history(keys: list[str], *, pending: bool = False) -> BurstHistory:
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            raise ValueError("迸发继承来源键列表无效")
        facts = tuple(f for k in dict.fromkeys(keys)
                      if (f := _recorded_effect(program, items.get(k, {}))))
        return BurstHistory(
            season=program.rules.season, version=program.rules.version, side=use.side,
            battle_id=use.battle_id, action_id=use.action_id, use_index=use.use_index,
            turn=use.history.turn, effects=facts, complete=not pending and len(facts) == len(keys),
        )

    data = use.model_dump()
    if "thunder_effect_keys" in recorded:
        data["burst_history"] = history(recorded["thunder_effect_keys"])
    if "step" in recorded:
        step = recorded["step"]
        if (not isinstance(step, dict) or not isinstance(step.get("pending"), bool)
                or not {"entry_id", "mode", "effect_keys"} <= step.keys()):
            raise ValueError("踏雷继承缺少返场或确认记录")
        actual = next(s for s in use.slots if s.slot_id == use.used_slot)
        data["step_inheritance"] = StepInheritance(
            entry_id=step["entry_id"], mode=step["mode"], skill_id=actual.skill_id,
            choice_event_id=step.get("choice_event_id"),
            history=history(step["effect_keys"], pending=step["pending"]),
        )
    return Use.model_validate(data)


def step_changes(program: Program, use: Use) -> list[tuple[str, Change]]:
    """只追加踏雷独有的实际增量，不给踏雷计算雷暴的按种类奖励。"""
    step = use.step_inheritance
    if not step:
        return []
    if not any(d.kind == "skill" and d.id == step.skill_id for d in program.rules.definitions):
        raise MissingFact("规则版本缺少踏雷继承的目标技能")
    seen = set()
    if use.burst_history and use.conditions.burst_active and any(
        b.definition.id == step.skill_id and b.branch.operation == "burst_inheritance"
        for b in program.branches
    ):
        if use.burst_history.complete:
            seen.update(effect_key(e) for e in use.burst_history.effects)
    if not step.history.complete:
        raise MissingFact("踏雷本招继承尚未确认或来源规则不匹配")
    seen.update((b.definition.kind, b.definition.id, *source)
                for b, source in _direct(program, use))
    totals: dict[str, int] = {}
    for fact in step.history.effects:
        key = effect_key(fact)
        if key not in seen:
            seen.add(key)
            totals[fact.field] = totals.get(fact.field, 0) + fact.value
    changes = []
    for field, amount in totals.items():
        if field == "opponent_energy_cost":
            if use.skill_completion == "interrupted":
                continue
            if use.skill_completion != "completed" or not use.opponent_id:
                raise MissingFact("踏雷继承对手加费需确认目标及整招完成")
            change = Change("energy", amount, "ordinary_flat_add")
        else:
            unit = "current_cost_add" if field == "energy" else "current_add"
            change = Change(field, amount, unit)
        changes.append((field, change))
    return changes


def inherit_burst(program: Program, use: Use, field: str, per_effect: int) -> Change:
    """实际附加效果与每种奖励分开计数，本次直接触发过的效果不再重复相加。"""
    if not use.conditions or use.conditions.burst_active is None:
        raise MissingFact("本次迸发资格未知")
    if not use.conditions.burst_active:
        raise NotTriggered("本次已超过迸发生效时限")
    if use.burst_history is None or not use.burst_history.complete:
        raise MissingFact("队伍已触发的迸发历史尚未完整确认")
    unique = {effect_key(effect): effect for effect in use.burst_history.effects}
    direct = {(item.definition.kind, item.definition.id, source[0], source[1])
              for item, source in _direct(program, use)}
    amount = len(unique) * per_effect + sum(
        effect.value for key, effect in unique.items()
        if effect.field == field and key not in direct
    )
    if field == "opponent_energy_cost":
        if amount == 0:
            raise NotTriggered("没有需要继承的对手加费")
        if use.skill_completion != "completed":
            raise MissingFact("继承的对手加费需确认整招成功完成")
    unit = {"power": "current_add", "energy": "current_cost_add",
            "use_count": "current_add", "opponent_energy_cost": "ordinary_flat_add"}[field]
    return Change("energy" if field == "opponent_energy_cost" else field, amount, unit)
