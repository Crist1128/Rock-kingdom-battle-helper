"""赛季规则候选的显式执行桥接。

第六阶段只提供 opt-in 的执行入口。规则规划器仍然是纯函数，真正的状态、资源
和事件写入统一交给 :class:`EffectOperationExecutor`。任何一个已提出但无法安全
映射的分支都会让本次执行 fail closed，避免旧 JSON 与候选规则各执行一半。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy.orm import Session

from app.battle_engine.burst_history import direct_burst
from app.battle_engine.compiler import CompiledBranch, Program
from app.battle_engine.dedication import DEDICATION_EFFECT_IDS
from app.battle_engine.planner import Decision
from app.battle_engine.replay import record_preview
from app.battle_engine.schema import Use
from app.models.event import BattleEvent
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.rule_preview_service import capture_event_use
from app.services.snapshot_service import SnapshotService
from app.utils.json import dumps_json, loads_json


class RuleOperationBlocked(ValueError):
    """执行器明确跳过操作，外层事务必须回滚。"""


@dataclass(frozen=True)
class RuleExecutionReport:
    """一次规则桥接的可序列化结果。"""

    status: str
    season: str
    version: str
    fingerprint: str
    event_id: str
    decisions: tuple[dict[str, Any], ...]
    operations: tuple[dict[str, Any], ...]
    applied_keys: tuple[str, ...]
    blockers: tuple[str, ...]
    dry_run: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "season": self.season,
            "version": self.version,
            "fingerprint": self.fingerprint,
            "event_id": self.event_id,
            "decisions": list(self.decisions),
            "operations": list(self.operations),
            "applied_keys": list(self.applied_keys),
            "blockers": list(self.blockers),
            "dry_run": self.dry_run,
        }


class RuleExecutionService:
    """把候选规则的安全子集接到既有事件执行器。"""

    _TARGETS = {
        "actor": "actor",
        "opponent": "opponent",
        "actor_side": "actor_side",
        "opponent_side": "opponent_side",
        "source_slot": "source_skill",
        "field": "field",
    }

    def __init__(self, db: Session) -> None:
        self.db = db

    def preview_saved_skill_event(
        self, event: BattleEvent, program: Program, applied: frozenset[str] = frozenset()
    ) -> RuleExecutionReport:
        """只规划已保存技能事件，不写任何状态或资源。"""

        use = capture_event_use(self.db, event, program)
        return self._prepare(event, program, use, applied=applied, dry_run=True)

    def execute_saved_skill_event(
        self, event: BattleEvent, program: Program, applied: frozenset[str] = frozenset()
    ) -> RuleExecutionReport:
        """显式执行已保存技能事件，并把结果挂回原事件 payload。

        调用方负责事务边界。方法只在所有提出的分支都能安全映射时写入，执行器
        产生的 EffectChangeEvent / ResourceChangeEvent 与原技能事件共用同一来源。
        """

        if event.is_voided:
            raise ValueError("已作废的技能事件不能执行赛季规则")
        payload = loads_json(event.payload_json, {})
        if not isinstance(payload, dict):
            payload = {}
        current = payload.get("rule_execution")
        if current and (not isinstance(current, dict)
                        or current.get("fingerprint") != program.fingerprint):
            raise ValueError("该行动已绑定其他执行版本，请先撤销原执行")
        if isinstance(current, dict) and current.get("fingerprint") == program.fingerprint:
            applied = frozenset({*applied, *(str(k) for k in current.get("applied_keys", []))})
        use = capture_event_use(self.db, event, program)
        report = self._prepare(event, program, use, applied=applied, dry_run=False)
        if report.status in {"blocked", "verified"}:
            return report
        if current and not report.operations:
            # 空重试不能覆盖首次执行凭据，否则重放将丢失永久成长和冷却。
            return replace(report, status="executed")
        applied_keys = tuple(
            sorted({
                *report.applied_keys,
                *(d["key"] for d in report.decisions if d.get("status") == "proposed"),
            })
        )
        results: list[dict[str, Any]] = []
        execution_results = EffectOperationExecutor(self.db).execute_operations_for_event(
            event, list(report.operations)
        )
        results.extend(execution_results)
        if len(execution_results) != len(report.operations):
            raise ValueError("规则操作执行器返回数量与计划不一致")
        failed = [
            item for item in execution_results
            if item.get("status") != "executed"
        ]
        if failed:
            reason = "; ".join(str(item.get("reason", "unknown")) for item in failed)
            raise RuleOperationBlocked(f"规则操作未执行，事务保持未提交：{reason}")
        payload = loads_json(event.payload_json, {})
        if not isinstance(payload, dict):
            payload = {}
        payload["rule_execution"] = {
            **report.as_dict(),
            "dry_run": False,
            "applied_keys": list(applied_keys),
            "results": [*(current or {}).get("results", []), *results],
        }
        event.payload_json = dumps_json(payload)
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            event.battle_id,
            event.turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        event.snapshot_id = snapshot.snapshot_id
        return RuleExecutionReport(
            status="executed",
            season=report.season,
            version=report.version,
            fingerprint=report.fingerprint,
            event_id=report.event_id,
            decisions=report.decisions,
            operations=tuple(results),
            applied_keys=applied_keys,
            blockers=(),
            dry_run=False,
        )

    def _prepare(
        self,
        event: BattleEvent,
        program: Program,
        use: Use,
        *,
        applied: frozenset[str],
        dry_run: bool,
    ) -> RuleExecutionReport:
        # 旧公共包的兼容技能没有 S5 规则定义。它们的逐段效果已经由
        # battle_service/damage_event_service 的兼容视图完成，规则执行桥只需
        # 明确报告“已核对”，不能把空计划显示为待执行。
        from app.services.live_rule_service import _MULTIHIT_COMPAT

        if (event.skill_id in {*_MULTIHIT_COMPAT, "rocom_skill_b4c8cd2b16"}
                and not any(item.id == event.skill_id for item in program.rules.definitions)):
            return RuleExecutionReport(
                status="verified",
                season=program.rules.season,
                version=program.rules.version,
                fingerprint=program.fingerprint,
                event_id=event.event_id,
                decisions=(), operations=(), applied_keys=tuple(sorted(applied)),
                blockers=(), dry_run=dry_run,
            )
        plan_result, _ = record_preview(program, use, applied)
        decisions = tuple(self._decision_dict(item) for item in plan_result.decisions)
        blockers = [
            f"{item.definition_id}/{item.branch}: {item.reason}"
            for item in plan_result.decisions
            if item.status in {"unknown", "conflict"}
        ]
        operations: list[dict[str, Any]] = []
        inherited: list[Decision] = []
        direct: list[CompiledBranch] = []
        payload = loads_json(event.payload_json, {}) or {}
        runtime = payload.get("skill_runtime") or {}
        live = runtime.get("live_rule") or {}
        if live.get("group") == "situation" and live.get("fixed_cost") is not None:
            expected = int(live["fixed_cost"])
            actual = runtime.get("unit_energy_cost")
            status = "verified" if actual == expected else "blocked"
            return RuleExecutionReport(
                status=status, season=program.rules.season, version=program.rules.version,
                fingerprint=program.fingerprint, event_id=event.event_id,
                decisions=(), operations=(), applied_keys=tuple(sorted(applied)),
                blockers=() if status == "verified" else ("固定费用与冻结结果不一致",),
                dry_run=dry_run,
            )
        if live.get("group") == "condition_followup" and "uses" in live:
            from app.services.live_rule_service import energy_payment_facts, followup_steps

            steps = live["uses"]
            slot = next((s for s in use.slots if s.slot_id == use.used_slot), None)
            if (not steps or len(steps) != runtime.get("effective_use_count")
                    or not slot or not use.conditions
                    or steps[0].get("current_attack") != live.get("current_attack")
                    or any(step.get("unknown") for step in steps)):
                blockers.append("逐次威力记录缺失或未确认")
            elif program.fingerprint == live.get("fingerprint"):
                definition = next(d for d in program.rules.definitions if d.id == event.skill_id)
                kind = definition.branches[0].params["condition"]["kind"]
                facts = use.conditions
                if kind == "actor_energy_empty_after_use":
                    frozen = energy_payment_facts(facts.actor_energy, facts.unit_energy_cost,
                                                  len(steps))
                else:
                    frozen = [{kind: getattr(facts, kind)} for _ in steps]
                actual = followup_steps(
                    program, use.model_copy(update={"slots": (slot,), "used_slot_position": 1}),
                    frozen,
                )
                if actual != steps:
                    blockers.append("逐次威力与冻结条件不一致")
        for decision in plan_result.proposed:
            branch = self._branch_for(program, decision)
            if (branch and branch.branch.operation == "charge_damage_power"
                    and decision.change and decision.change.value == (
                        runtime.get("live_rule") or {}
                    ).get("power")):
                continue
            if (live.get("group") in {
                "attack_choice", "attack_response", "condition_followup", "situation",
            } and branch
                    and branch.branch.operation == (
                        "conditional_modifier" if live["group"] in {
                            "condition_followup", "situation",
                        }
                        else "current_attack"
                    ) and decision.source_slot == use.used_slot):
                expected = (
                    dict(mode=decision.change.unit, value=decision.change.value)
                    if decision.change else None
                )
                # situation 的连击和能耗条件不生成威力变更，只需核对冻结条件。
                if live["group"] != "situation" and live.get("current_attack") != expected:
                    blockers.append("本次选择威力与原记录不一致")
                elif live["group"] == "situation" and live.get("field") == "power" \
                        and live.get("current_attack") != expected:
                    blockers.append("情境威力与原记录不一致")
                continue
            if branch and direct_burst(branch):
                direct.append(branch)
                continue
            if (branch and branch.branch.operation == "burst_inheritance") or (
                use.step_inheritance and decision.branch.startswith("step_inherit_")
                and branch is None
            ):
                inherited.append(decision)
                continue
            mapped = self._operations_for(program, decision, live_group=live.get("group"))
            if mapped is None:
                blockers.append(
                    f"{decision.definition_id}/{decision.branch}: 未接入执行映射"
                )
            else:
                operations.extend(mapped)
        if use.burst_history and not any(
            b.definition.kind == "skill" and b.definition.id == event.skill_id
            and b.branch.operation == "burst_inheritance" for b in program.branches
        ):
            blockers.append("规则包缺少本次出招的迸发继承分支")
        if inherited or direct or not applied:
            blockers.extend(self._compare_bursts(event, inherited, direct))
        recorded = payload.get("dedication_results") or []
        checked = False
        charge = runtime.get("charge") or {}
        if charge.get("state_operation_results"):
            for item in charge["state_operation_results"]:
                if item.get("status") != "executed":
                    blockers.append("原蓄力状态操作未成功，不能追加执行")
                    continue
                same = next((op for op in operations if op.get("op_type") == item.get("operation")
                             and op.get("effect_id") == item.get("effect_id")
                             and op.get("effect_id") in {
                                 "effect_charge_ready", "effect_next_charge_free",
                             }), None)
                if same:
                    operations.remove(same)
                    checked = True
                elif (item.get("effect_id") == "effect_next_charge_free"
                      and item.get("operation") == "remove_effect"
                      and charge.get("bypass_effect_instance_id")
                      and charge["phase"] != "charge_bypassed"):
                    checked = True
                else:
                    blockers.append("蓄力阶段与原执行记录不一致")
        if live and live.get("group") != "dedication":
            rows = payload.get("live_rule_results") or []
            count = (payload.get("completed_use") or {}).get("count", 0)
            if (live.get("unknown") or operations != live.get("operations")
                    or (live["group"] != "charge" and not count)
                    or (operations and not rows)
                    or len(rows) != count * len(operations)
                    or any(not self._confirmed_result(row, op)
                           for row, op in zip(rows, operations * count, strict=True))):
                blockers.append("正式规则组已接管，完成事实或操作与候选不符")
            operations.clear()
            checked = True
        elif live and not recorded:
            blockers.append("奉献组已接管，尚无整招完成记录")
        if recorded:
            # 队伍奉献和复合技能的即时收益已在整招完成时执行，不允许追加第二份。
            requests = [item.get("request") for item in recorded]
            count = (payload.get("completed_use") or {}).get("count", 1)
            def normalized(op: dict) -> dict:
                return dict(
                    op, condition=op.get("condition", "always"),
                    value_type=op.get("value_type", "value"),
                    target=EffectOperationExecutor._resolve_target_side(event, op.get("target")),
                )

            canonical = [normalized(op) for op in operations]
            actual = [normalized(op) for op in requests if isinstance(op, dict)]
            # 来自奉献的附加中毒由攻击副作用负责，非技能自身的 add_layers 分支。
            if (payload.get("skill_runtime") or {}).get("dedication_bonus"):
                actual = [op for op in actual if op.get("effect_id") != "effect_poison"]
            if any(row.get("status") != "executed" and row.get("reason") != "目标免疫中毒"
                   for row in recorded) or canonical * count != actual:
                blockers.append("奉献整招结算与候选分支不一致或缺少确认")
            operations.clear()
            checked = True
        existing = [
            *payload.get("effect_operation_results", []), *runtime.get("hook_results", []),
            *runtime.get("other_skill_use_listener_results", []),
            *runtime.get("response_success_listener_results", []),
        ]
        if operations and any(row.get("status") == "executed" for row in existing):
            blockers.append("该行动已有旧规则操作，禁止叠加执行候选分支")
        if operations and (payload.get("skill_completion") in {"interrupted", "unknown"}
                           or use.hit_index and use.hit_index != use.hit_count):
            blockers.append("整招尚未完成或已中断，不能追加技能效果")
        if plan_result.pending:
            blockers.extend(f"待确认：{item}" for item in plan_result.pending)
        status = "blocked" if blockers else ("planned" if dry_run else "ready")
        if not blockers and (inherited or direct or checked) and not operations:
            # 这些变化已随正式行动执行，核对通过也不能再扣能、加费或生成新快照。
            status = "verified"
        return RuleExecutionReport(
            status=status,
            season=program.rules.season,
            version=program.rules.version,
            fingerprint=program.fingerprint,
            event_id=event.event_id,
            decisions=decisions,
            operations=tuple(operations),
            applied_keys=tuple(sorted(applied)),
            blockers=tuple(dict.fromkeys(blockers)),
            dry_run=dry_run,
        )

    @staticmethod
    def _compare_bursts(
        event: BattleEvent, inherited: list[Decision], direct: list[CompiledBranch],
    ) -> list[str]:
        """对照出招时的继承增量，敌方加费另外核对成功执行的结果。"""
        runtime = loads_json(event.payload_json, {}).get("skill_runtime") or {}
        saved = runtime.get("burst_inheritance") or {}
        recorded = [
            (item.get("source_kind"), item.get("source_id"), item.get("field"), item.get("value"))
            for item in (runtime.get("burst_modifier") or {}).get("effects", [])
            if item.get("field") in {"power", "energy", "use_count", "opponent_energy_cost"}
        ]
        if not recorded and not inherited and not direct:
            return []
        if runtime.get("status") != "resolved" or (inherited and saved.get("status") != "resolved"):
            return ["缺少出招时已结算的迸发记录"]
        expected = dict(power_add=0, energy_cost_delta=0, use_count_delta=0)
        opponent = 0
        for branch in direct:
            source = branch.definition
            key = source.id if source.kind == "skill" else source.name
            field, value = direct_burst(branch)
            identity = (source.kind, key, field, value)
            if identity not in recorded:
                return [f"{key} 的直接迸发与出招记录不一致"]
            recorded.remove(identity)
            if field == "opponent_energy_cost":
                opponent += value
        if recorded:
            return ["出招记录中有未被规则包核对的直接迸发"]
        for decision in inherited:
            change = decision.change
            if decision.phase == "after_use":
                opponent += change.value
            else:
                field = {"power": "power_add", "energy": "energy_cost_delta",
                         "use_count": "use_count_delta"}[change.field]
                expected[field] += change.value
        reasons = [
            f"迸发继承 {field} 与出招记录不一致"
            for field, value in expected.items() if inherited and saved.get(field) != value
        ]
        if opponent and runtime.get("burst_opponent_cost") != opponent:
            reasons.append("继承的敌方加费缺少对应结算记录或数值不一致")
        return reasons

    @staticmethod
    def _decision_dict(decision: Decision) -> dict[str, Any]:
        change = decision.change
        return {
            "key": decision.key,
            "definition_id": decision.definition_id,
            "branch": decision.branch,
            "phase": decision.phase,
            "source_slot": decision.source_slot,
            "target": decision.target,
            "status": decision.status,
            "reason": decision.reason,
            "change": (
                {
                    "field": change.field,
                    "value": change.value,
                    "unit": change.unit,
                    "related_slots": change.related_slots,
                }
                if change
                else None
            ),
        }

    @staticmethod
    def _confirmed_result(row: dict, operation: dict) -> bool:
        """只有已确认的免疫或确实没有目标效果才算核实，未知不能补写。"""
        if row.get("status") == "executed":
            return True
        if row.get("status") != "skipped" or row.get("operation") != operation["op_type"]:
            return False
        if row.get("reason") == "cannot_force_leave_on_entry_turn":
            return operation["op_type"] == "self_leave_battlefield"
        if row.get("reason") in {"属性免疫", "电系免疫引电"}:
            return (operation["op_type"] == "apply_effect"
                    and row.get("effect_id") == operation.get("effect_id"))
        if row.get("reason") == "effect_instance_missing":
            return (operation["op_type"] in {"multiply_layers", "trigger_status_damage_now"}
                    and row.get("effect_id") == operation.get("effect_id"))
        return row.get("reason") == "no_matching_effects" and operation["op_type"] in {
            "clear_effects", "multiply_layers_by_polarity", "double_negative", "poison_buffs",
        }

    @classmethod
    def _branch_for(cls, program: Program, decision: Decision) -> CompiledBranch | None:
        return next(
            (
                item
                for item in program.branches
                if item.definition.id == decision.definition_id
                and item.branch.key == decision.branch
                and item.branch.phase == decision.phase
            ),
            None,
        )

    @classmethod
    def _operation_for(cls, program: Program, decision: Decision) -> dict[str, Any] | None:
        """把无歧义变化转换成统一执行器 operation。"""

        mapped = cls._operations_for(program, decision)
        return mapped[0] if mapped is not None and len(mapped) == 1 else None

    @classmethod
    def _operations_for(
        cls, program: Program, decision: Decision, *, live_group: str | None = None
    ) -> tuple[dict[str, Any], ...] | None:
        """映射为一项或一组同事务、可单独追踪的执行操作。"""

        change = decision.change
        branch = cls._branch_for(program, decision)
        if change is None or branch is None or decision.status != "proposed":
            return None
        target = cls._TARGETS.get(branch.branch.target)
        if target is None:
            return None

        def one(operation: dict[str, Any]) -> tuple[dict[str, Any], ...]:
            return (operation,)

        if (change.unit == "requested_layers" and change.value == 0
                and branch.branch.operation == "formation_modifier"):
            # 已确认没有印记时不创建实例，避免执行器把 0 回退为默认 1 层。
            return ()
        if (change.unit == "requested_gain" and not change.value
                and branch.branch.params.get("per_opponent_effect")):
            return ()
        if live_group == "cleanse":
            if change.unit == "request_dispel_all" and change.field in {"positive", "negative"}:
                return one(dict(op_type="clear_effects", target=target, polarity=change.field))
            if change.unit == "request_double" and change.field == "positive":
                return one(dict(op_type="multiply_layers_by_polarity", target=target,
                                polarity="positive", multiplier=change.value))
            if target == "opponent":
                if change.unit == "request_double" and change.field == "elf_negative":
                    return one(dict(op_type="double_negative", target=target))
                if change.unit == "request_to_poison" and change.field == "positive":
                    return one(dict(op_type="poison_buffs", target=target))
                if change.unit == "requested_layer_multiplier":
                    return one(dict(op_type="multiply_layers", target=target,
                                    effect_id=change.field, multiplier=change.value))
                if change.unit == "requested_full_status_settlement":
                    return one(dict(op_type="trigger_status_damage_now", target=target,
                                    effect_id=change.field))

        if change.unit == "weather_turn_ends" and branch.branch.operation == "change_weather":
            return one(dict(op_type="change_weather", effect_id=change.field, target="field",
                            layers=1, remaining_turns=change.value))
        if change.unit == "charge_started":
            return one({
                "op_type": "apply_effect",
                "effect_id": "effect_charge_ready",
                "target": target,
                "layers": 1,
                "condition": "always",
            })
        if change.unit == "charge_bypassed" and change.field == "charge_history_threshold":
            return ()
        if (change.unit in {"charge_cancelled", "charge_released", "charge_bypassed",
                            "interrupted", "defeated"}
                and change.field in {"effect_charge_ready", "effect_next_charge_free"}):
            return one({
                "op_type": "remove_effect",
                "effect_id": change.field,
                "target": target,
                "condition": "always",
            })
        if change.unit == "set_cooldown":
            return one({
                "op_type": "modify_skill_slots",
                "target": target,
                "slot_id": change.field,
                "cooldown_delta": change.value,
            })
        if change.unit in {"next_attack_add", "next_attack_multiply"}:
            return one({
                "op_type": "next_attack_power",
                "target": target,
                "mode": "add" if change.unit == "next_attack_add" else "multiply",
                "value": change.value,
            })
        if change.unit == "leave_battlefield" and change.field == "actor":
            return one({"op_type": "self_leave_battlefield", "target": target})

        if change.unit in {"requested_layers", "permanent_layers", "requested_mirror_layers"}:
            if change.field == "effect_stun":
                if (branch.branch.target == "actor" and branch.definition.provenance
                        and "自己下回合获得眩晕" in branch.definition.provenance.description):
                    return one(dict(op_type="schedule_stun", target="actor",
                                    effect_id=change.field, layers=change.value))
                # 其他眩晕的目标和打断时点尚未核定，不能提前施加。
                return None
            if not change.field.startswith("effect_"):
                return None
            return one({
                "op_type": "apply_effect",
                "effect_id": change.field,
                "target": target,
                "layers": change.value,
                "condition": "always",
            })

        if change.unit == "requested_dedication_layers" and change.field.startswith("dedication:"):
            # 奉献的随机分配由玩家或 OCR 先确认。规划器提出多类别时拆成多个
            # 同事务操作，每类分别生成状态变化事件，便于审计与回放。
            kinds = tuple(
                item for item in change.field.removeprefix("dedication:").split(",") if item
            )
            if not kinds or len(set(kinds)) != len(kinds) or any(
                kind not in DEDICATION_EFFECT_IDS for kind in kinds
            ):
                return None
            return tuple(
                {
                    "op_type": "apply_effect",
                    "effect_id": DEDICATION_EFFECT_IDS[kind],
                    "target": target,
                    "layers": change.value,
                    "condition": "always",
                }
                for kind in kinds
            )

        if (decision.source_slot and branch.branch.target == "source_slot"
                and branch.branch.operation in {"skill_growth", "permanent_discount", "slot_power"}
                and decision.growth):
            field, mode, amount = decision.growth
            if live_group == "growth" and field == "hits" and mode == "add":
                return one(dict(
                    op_type="apply_effect", target="source_skill",
                    effect_id="effect_skill_slot_hit_count_up_persistent", layers=amount,
                    slot_id=decision.source_slot, skill_id=decision.definition_id,
                ))
            if field in {"power", "energy"} and mode in {"add", "reduce"}:
                return one({
                    "op_type": "modify_skill_slots", "target": target,
                    "slot_id": decision.source_slot, "skill_id": decision.definition_id,
                    field + "_delta": amount if mode == "add" else -amount,
                })
        if (
            change.unit == "permanent_add"
            and change.field == "energy"
            and branch.branch.operation == "dedication_skill_growth"
            and decision.source_slot
        ):
            return one({
                "op_type": "modify_skill_slots",
                "target": target,
                "slot_id": decision.source_slot,
                "energy_delta": change.value,
                "condition": "always",
            })

        if change.unit in {
            "requested_gain", "requested_loss", "requested_energy_gain", "requested_energy_loss",
            "requested_gain_over_limit",
        } and change.field == "energy":
            gain = change.unit in {
                "requested_gain", "requested_energy_gain", "requested_gain_over_limit",
            }
            return one({
                "op_type": "resource_change",
                "target": target,
                "resource_type": "energy",
                "change_type": "gain" if gain else "consume",
                "value": change.value,
                "value_type": "value",
            })
        if change.unit in {"requested_max_hp_percent", "heal_percent"} and change.field == "hp":
            return one({
                "op_type": "resource_change",
                "target": target,
                "resource_type": "hp",
                "change_type": "heal",
                "value": change.value / 100,
                "value_type": "percent",
            })
        # 当前生命百分比不能交给按最大生命计算的 percent 执行器。
        if (
            change.unit in {"requested_heal_value", "requested_damage_value"}
            and change.field == "hp"
        ):
            return one({
                "op_type": "resource_change",
                "target": target,
                "resource_type": "hp",
                "change_type": "heal" if change.unit == "requested_heal_value" else "damage",
                "value": change.value,
                "value_type": "value",
            })
        return None
