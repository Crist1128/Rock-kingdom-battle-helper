"""把数据规则编译为可重现的只读计划，拒绝无法解释的字段和未安装的能力。"""

import json
from dataclasses import dataclass

from app.battle_engine.mechanisms import DEFAULT_REGISTRY, Mechanism, Registry
from app.battle_engine.schema import Branch, Definition, RuleSet, Use
from app.services.data_packages.archive import digest, encode

ENGINE_VERSION = "0.1.0"


@dataclass(frozen=True)
class CompiledBranch:
    definition: Definition
    branch: Branch
    mechanism: Mechanism


@dataclass(frozen=True)
class Program:
    rules: RuleSet
    fingerprint: str
    branches: tuple[CompiledBranch, ...]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"JSON 存在重复字段 {k}")
        result[k] = v
    return result


def _version_tuple(value: str) -> tuple[int, int, int]:
    parts = value.strip().split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"无效的后端版本 {value}")
    return tuple(int(part) for part in parts)  # type: ignore[return-value]


def compile_rules(
    raw: bytes, registry: Registry = DEFAULT_REGISTRY, *, engine_version: str = ENGINE_VERSION
) -> Program:
    """语义校验和执行均通过同一版本的注册表。内容摘要包括未执行分支说明。"""
    rules = RuleSet.model_validate(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique))
    current_version = _version_tuple(engine_version)
    if rules.engine_min_version is not None and current_version < _version_tuple(
        rules.engine_min_version
    ):
        raise ValueError(f"规则包要求后端 >= {rules.engine_min_version}，当前为 {engine_version}")
    missing_capabilities = [
        f"{item.id}@{item.revision}"
        for item in rules.required_capabilities
        if not registry.supports(item.id, item.revision)
    ]
    if missing_capabilities:
        raise ValueError("缺少规则包能力依赖：" + ", ".join(missing_capabilities))
    if rules.required_capabilities:
        declared_capabilities = {(item.id, item.revision) for item in rules.required_capabilities}
        used_capabilities = {
            (branch.operation, branch.revision)
            for definition in rules.definitions
            for branch in definition.branches
        }
        undeclared_capabilities = sorted(used_capabilities - declared_capabilities)
        if undeclared_capabilities:
            formatted = ", ".join(
                f"{name}@{revision}" for name, revision in undeclared_capabilities
            )
            raise ValueError("规则包未声明实际使用的能力：" + formatted)
    compiled = []
    errors = []
    for definition in rules.definitions:
        for branch in definition.branches:
            try:
                cls = registry.resolve(branch.operation, branch.revision)
                mechanism = cls.model_validate(branch.params)
                if branch.target not in cls.targets or branch.phase not in cls.phases:
                    raise ValueError("不支持此目标或触发时机")
                if branch.operation in ("skill_grant", "mirror_buff", "entry_copy_skill") and (
                    definition.kind != "trait" or branch.listen != "actor" or branch.element
                ):
                    raise ValueError("技能授予、镜像与入场空槽复制必须绑定特性，不读出招系别")
                if branch.operation == "attack_target" and (
                    definition.kind != "skill" or branch.listen != "used_slot"
                    or not definition.provenance or not definition.provenance.basis
                    or definition.provenance.basis.category != "physical"
                ):
                    raise ValueError("灾厄目标选择须绑定本次物理攻击技能")
                if branch.operation == "threat_watch":
                    departure = mechanism.field == "departure"
                    if (definition.kind != "trait" or branch.listen != "actor"
                            or branch.phase != ("reaction" if departure else "turn_start")
                            or branch.element or branch.choice_id or branch.slot_positions
                            or departure and (not mechanism.once_per_entry or mechanism.value != 1)
                            or mechanism.once_per_entry and mechanism.field == "dual_attack"):
                        raise ValueError("威胁特性须按回合开始发奖或在行动结束后尝试离场")
                    siblings = [b for b in definition.branches if b.operation == "threat_watch"]
                    if mechanism.once_per_entry and (
                        len(siblings) != 2
                        or {b.params.get("field") for b in siblings} != {"speed", "departure"}
                        or any(not b.params.get("once_per_entry") for b in siblings)
                    ):
                        raise ValueError("哨兵的一次速度奖励与行动后离场必须配对")
                if branch.operation == "burst_inheritance":
                    siblings = [b for b in definition.branches
                                if b.operation == "burst_inheritance"]
                    enemy = mechanism.field == "opponent_energy_cost"
                    if (definition.kind != "skill" or branch.listen != "used_slot"
                            or branch.phase != ("after_use" if enemy else "on_use")
                            or branch.target != ("opponent" if enemy else "source_slot")
                            or branch.element or branch.choice_id or branch.slot_positions
                            or len(siblings) != 4
                            or {b.params.get("field") for b in siblings}
                            != {"power", "energy", "use_count", "opponent_energy_cost"}
                            or mechanism.field in ("use_count", "opponent_energy_cost")
                            and mechanism.per_effect != 0):
                        raise ValueError("迸发继承须成组绑定本次技能的四项输出与正确时点")
                if branch.operation == "profile_effect":
                    if (definition.kind != "trait" or branch.listen != "actor"
                            or mechanism.trait_id != definition.id or branch.element
                            or branch.choice_id or branch.slot_positions):
                        raise ValueError("选择表必须唯一绑定对应的持有者特性")
                    mechanism.validate_binding(branch.target, branch.phase)
                if branch.operation == "cute_recovery" and branch.target != mechanism.recipient:
                    raise ValueError("萌化治疗目标必须与实际新增萌化的接收者一致")
                if branch.operation == "successor_benefit" and (
                    definition.kind != "trait" or branch.listen != "actor"
                    or mechanism.requires or mechanism.response or branch.element
                    or branch.choice_id or branch.slot_positions
                    or sum(b.operation == "successor_benefit" for b in definition.branches) != 1
                ):
                    raise ValueError("下一只入场收益须唯一绑定离场特性")
                if branch.operation == "response_evolution" and (
                    definition.kind != "trait" or branch.listen != "actor"
                    or mechanism.requires or mechanism.response or branch.element
                    or branch.choice_id or branch.slot_positions
                    or sum(b.operation == "response_evolution" for b in definition.branches) != 1
                ):
                    raise ValueError("应对变身须唯一绑定原精灵特性，不附加出招过滤条件")
                if branch.operation == "response_evolution" and mechanism.target_forms and (
                    set(mechanism.target_forms) != set(definition.elf_ids)
                ):
                    raise ValueError("应对变身映射须覆盖全部且仅限当前特性绑定的原形态")
                if branch.operation == "staged_effect_power":
                    siblings = [b for b in definition.branches
                                if b.operation == "staged_effect_power"]
                    if (definition.kind != "skill" or branch.listen != "used_slot"
                            or branch.target != ("actor" if mechanism.part == "effect"
                                                 else "source_slot")
                            or mechanism.requires or mechanism.response or branch.element
                            or branch.choice_id or branch.slot_positions
                            or len(siblings) != 2
                            or {b.params.get("part") for b in siblings} != {"effect", "power"}
                            or any({k: b.params.get(k) for k in ("effect_id", "layers")}
                                   != {k: branch.params.get(k) for k in ("effect_id", "layers")}
                                   for b in siblings)):
                        raise ValueError("伤害前状态与本次威力必须成对绑定同一使用技能")
                if branch.operation == "random_stat_allocation" and (
                    definition.kind != "skill" or branch.listen != "used_slot"
                    or branch.target != ("actor" if mechanism.polarity == "buff" else "opponent")
                ):
                    raise ValueError("随机属性须绑定本次使用技能，增益给自己，减益给对手")
                if branch.operation == "status_timed_cost" and (
                    definition.kind != "trait" or branch.listen != "actor"
                    or branch.element or branch.choice_id or branch.slot_positions
                ):
                    raise ValueError("状态出招限时加费须绑定持有者特性")
                if branch.operation == "shuffle_slots" and (
                    definition.kind != "trait" or branch.listen != "actor"
                    or branch.element or branch.choice_id or branch.slot_positions
                    or sum(b.operation == "shuffle_slots" for b in definition.branches) != 1
                ):
                    raise ValueError("回合开始洗牌须唯一绑定持有者特性")
                for skill_id in mechanism.skill_ids():
                    if not any(d.kind == "skill" and d.id == skill_id and d.provenance
                               and d.provenance.basis for d in rules.definitions):
                        raise ValueError(f"引用技能缺少版本化面板 {skill_id}")
                if branch.operation in ("fact_value", "lifecycle_value") and (
                    (branch.phase == "reaction") != bool(mechanism.event)
                ):
                    raise ValueError("结果监听必须使用 reaction 时点，且须声明事件种类")
                if branch.operation == "lifecycle_value":
                    if mechanism.once_scope and mechanism.once_scope == "turn" and (
                        branch.phase not in ("reaction", "turn_end")
                    ):
                        raise ValueError("每回合次数限制只能用于结果监听或回合末")
                    if mechanism.unit == "original_skill_permanent_reduce" and (
                        definition.kind != "trait" or branch.target != "actor"
                    ):
                        raise ValueError("原技能换位减费只能由持有者特性赋予")
                if branch.phase in ("reaction", "incoming_attack"):
                    trait_listener = definition.kind == "trait" and branch.listen == "actor"
                    held_listener = (
                        branch.phase == "reaction" and definition.kind == "skill"
                        and branch.listen == "carried_slot"
                        and branch.operation in (
                            "fact_value", "milestone_growth", "lifecycle_value",
                        )
                        and (branch.target == "source_slot" or (
                            branch.operation == "lifecycle_value" and branch.target == "actor"
                            and mechanism.event == "damage_received"
                            and mechanism.unit == "ordinary_percent_add"
                            and mechanism.response_bound
                            and definition.provenance and definition.provenance.basis
                            and definition.provenance.basis.category == "defense"
                        ))
                    )
                    if not (trait_listener or held_listener) or branch.element:
                        raise ValueError("结果监听须绑定持有者特性或显式持有技能，不读出招系别")
                if branch.operation == "milestone_growth" and (
                    definition.kind != "skill" or branch.listen != "carried_slot"
                ):
                    raise ValueError("门槛强化必须绑定显式持有的原技能")
                if branch.operation in ("adjacent_growth", "skill_morph") and (
                    definition.kind != "skill" or branch.listen != "used_slot"
                ):
                    raise ValueError("两侧技能强化与巧变必须绑定本次成功使用的技能")
                if branch.operation in (
                    "weather_element", "cute_recovery", "history_layers", "heal_inversion",
                    "nonlethal_payment",
                    "replace_responded_skill",
                    "exchange_loadouts",
                ) and (definition.kind != "skill" or branch.listen != "used_slot"):
                    raise ValueError("本次技能专属效果只能绑定实际使用的技能")
                if branch.phase == "turn_start" and branch.operation not in (
                    "shuffle_slots", "threat_watch",
                ) and (
                    branch.operation != "random_skill_offer" or definition.kind != "skill"
                    or branch.listen != "carried_slot" or branch.element
                    or mechanism.requires or mechanism.response
                ):
                    raise ValueError("回合开始随机技能必须绑定持有的原技能且不附带出招条件")
                if branch.operation == "change_weather" and (
                    definition.kind != "skill" or branch.listen != "used_slot"
                ):
                    raise ValueError("主动换天气只能绑定本次使用的技能")
                if branch.operation == "lethal_trait":
                    expected = "opponent" if mechanism.part == "phoenix_burn" else "actor"
                    if branch.target != expected or mechanism.requires or mechanism.response:
                        raise ValueError("致命保护必须绑定对应受击者或灼烧目标，不附加出招条件")
                    siblings = [b for b in definition.branches if b.operation == "lethal_trait"]
                    parts = ({"cocoon_gain", "cocoon_protect"}
                             if mechanism.part.startswith("cocoon_")
                             else {"phoenix_protect", "phoenix_burn"})
                    if (len(siblings) != 2 or {b.params.get("part") for b in siblings} != parts
                            or any(b.params.get("max_uses") != mechanism.max_uses
                                   for b in siblings)):
                        raise ValueError("致命保护与附带效果必须成对且使用相同的整局触发上限")
                if branch.operation == "conditional_modifier" and (
                    branch.listen != "used_slot"
                    or any(
                        b.key != branch.key
                        and b.operation in ("conditional_modifier", "current_attack")
                        and b.params.get("field") == branch.params["field"]
                        for b in definition.branches
                    )
                ):
                    raise ValueError("本次属性修正需要唯一绑定到使用中的技能")
                if branch.phase in ("leader_activation", "battle_start") and (
                    definition.kind != "trait"
                    or branch.listen != "actor"
                    or branch.element
                    or mechanism.response
                    or mechanism.requires
                    or sum(b.phase == branch.phase for b in definition.branches) != 1
                ):
                    raise ValueError("开局资源和首领化各自只能由持有者特性独立触发一次")
                if branch.phase == "after_hit":
                    skill_hit = definition.kind == "skill" and branch.operation in (
                        "per_hit_effect",
                        "lifesteal_from_damage",
                        "heal_from_damage_reduced",
                    )
                    trait_hit = (
                        definition.kind == "trait"
                        and branch.operation in ("trait_layers", "energy_gain")
                        and branch.listen == "actor"
                        and branch.target == "actor"
                        and getattr(mechanism, "when", None) is not None
                        and mechanism.when.kind == "actor_dealt_super_effective"
                    )
                    drain = (
                        definition.kind == "trait"
                        and branch.operation == "lifesteal_from_damage"
                        and branch.listen == "actor"
                        and branch.target == "actor"
                    )
                    if not (skill_hit or trait_hit or drain):
                        raise ValueError("逐段结算仅支持已注册的技能或克制伤害特性")
                if branch.operation == "per_hit_effect" and branch.phase != "after_hit":
                    raise ValueError("逐段效果必须在 after_hit 阶段结算")
                if branch.operation == "lifesteal_from_damage" and branch.phase != "after_hit":
                    raise ValueError("吸血必须在 after_hit 阶段结算")
                if branch.operation == "heal_from_damage_reduced" and branch.phase != "after_hit":
                    raise ValueError("减伤转治疗必须在 after_hit 阶段结算")
                if (
                    branch.operation == "trait_layers"
                    and definition.kind != "trait"
                    and branch.phase == "after_use"
                ):
                    raise ValueError("受保护的增益层只能由特性授予")
                if branch.operation in (
                    "entry_turn_stat",
                    "trait_attack",
                    "team_entry_reward",
                ) and (definition.kind != "trait" or branch.listen != "actor"):
                    raise ValueError("入场或攻击特性只能由持有者监听")
                if branch.operation == "used_skill_cooldown" and definition.kind != "trait":
                    raise ValueError("使用后技能冷却由持有者特性监听")
                if branch.operation == "received_skill_attack_effect" and (
                    definition.kind != "trait" or branch.listen != "actor"
                ):
                    raise ValueError("受击施加状态只能由持有者特性监听")
                if branch.choice_id and branch.phase not in ("on_use", "after_use", "after_hit"):
                    raise ValueError("选择分支只能在技能使用阶段结算")
                if branch.phase in ("entry", "exit", "opponent_exit", "turn_end"):
                    held = (
                        (branch.phase, branch.operation)
                        in {
                            ("turn_end", "permanent_discount"),
                            ("turn_end", "slot_power"),
                            ("entry", "slot_power"),
                        }
                        and branch.listen == "used_slot"
                        and definition.kind == "skill"
                        and branch.target == "source_slot"
                    )
                    if (
                        (definition.kind != "trait" and not held)
                        or branch.element
                        or mechanism.response
                    ):
                        raise ValueError("非技能阶段只支持无招式条件的特性或已注册的持有技能效果")
                if branch.phase == "selection" and (
                    not rules.charge_selection
                    or (branch.params.get("defense_percent") and definition.kind != "trait")
                    or branch.listen == "other_slot"
                    or branch.element
                    or sum(b.phase == "selection" for b in definition.branches) != 1
                ):
                    raise ValueError("蓄力改选权限必须启用选招检查并唯一绑定自身")
                if branch.phase == "charge" and (
                    branch.listen != "used_slot"
                    or branch.element
                    or sum(b.phase == "charge" for b in definition.branches) != 1
                ):
                    raise ValueError("蓄力要求必须唯一绑定本技能")
                if branch.operation == "steal_energy":
                    other = {"gain": "loss", "loss": "gain"}.get(branch.params.get("part"))
                    if (branch.target == "actor") != (other == "loss") or sum(
                        b.operation == "steal_energy"
                        and b.phase == branch.phase
                        and b.params == {**branch.params, "part": other}
                        and b.listen == branch.listen
                        and b.element == branch.element
                        for b in definition.branches
                    ) != 1:
                        raise ValueError("偷能缺少对应的得失分支")
                if branch.phase in ("after_effect", "before_weather_effect") and (
                    definition.kind != "trait" or branch.element is not None
                ):
                    raise ValueError("此阶段只支持不依赖招式系别的特性")
                if branch.phase == "after_dispel":
                    source = getattr(mechanism, "removed_from", "opponent")
                    targets = {
                        "actor": ("actor_side",),
                        "opponent": ("opponent_side",),
                        "both": ("actor_side", "opponent_side"),
                    }[source]
                    if any(
                        not any(
                            sibling.operation == "dispel_all"
                            and sibling.target == target
                            and sibling.params == {"group": "mark"}
                            and sibling.listen == branch.listen
                            and sibling.element == branch.element
                            for sibling in definition.branches
                        )
                        for target in targets
                    ):
                        raise ValueError("缺少对应来源的印记驱散分支")
                compiled.append(CompiledBranch(definition, branch, mechanism))
            except ValueError as exc:
                errors.append(f"{definition.id}/{branch.key} {exc}")
    if errors:
        raise ValueError("\n".join(errors))
    fingerprint = digest(encode(rules.payload()))
    program = Program(rules, fingerprint, tuple(compiled))
    if rules.test_vectors:
        from app.battle_engine.planner import plan

        for vector in rules.test_vectors:
            try:
                use = Use.model_validate(vector.use)
                actual = plan(program, use).decisions
                actual_summary = [
                    {
                        "definition_id": item.definition_id,
                        "branch": item.branch,
                        "phase": item.phase,
                        "status": item.status,
                        "target": item.target,
                        "change": (
                            {
                                "field": item.change.field,
                                "value": item.change.value,
                                "unit": item.change.unit,
                                "related_slots": item.change.related_slots,
                            }
                            if item.change
                            else None
                        ),
                    }
                    for item in actual
                ]
            except ValueError as exc:
                raise ValueError(f"规则包测试用例 {vector.id} 输入无效：{exc}") from exc
            expected_summary = [item.model_dump(mode="json") for item in vector.expected_decisions]
            actual_summary = json.loads(json.dumps(actual_summary, ensure_ascii=False))
            if actual_summary != expected_summary:
                raise ValueError(f"规则包测试用例 {vector.id} 未通过：预期决策与实际预演不一致")
    return program
