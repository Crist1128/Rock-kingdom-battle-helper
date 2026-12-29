"""在临时数据库副本核对候选差异、基础字段试写和回滚，不激活机制。"""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.battle_engine.catalog import check_references, stage
from app.battle_engine.compiler import Program, compile_rules
from app.battle_engine.completed_skill import SUN_GROWTH
from app.battle_engine.lifecycle import STARWATCH
from app.battle_engine.mark_rules import group_skill
from app.battle_engine.passive_stats import passive_stat_rule
from app.battle_engine.planner import plan
from app.battle_engine.schema import Slot, Use
from app.battle_engine.threat import threat_rule
from app.core.enums import Side
from app.core.skill_categories import battle_skill_category
from app.services.buff_service import cute_power_reward
from app.services.data_packages.archive import encode
from app.services.data_packages.database import check, connect, snapshot

_BASE_FIELDS = {"power": "base_power", "energy": "base_energy_cost",
                "category": "skill_category", "element": "element_type"}
_LEGACY_FIELDS = ("damage_rule_json", "hit_rule_json", "effect_operations_json")


def _formal_scope(kind: str, text: str) -> str | None:
    """仅列本轮可追到正式入口的共用适配器，其余标为未核对。"""
    if kind == "skill" and group_skill(text):
        return "group_skill_service.complete"
    if kind == "skill" and text == SUN_GROWTH:
        return "battle_service._apply_executable_skill_runtime_hooks"
    if kind == "skill" and cute_power_reward(text):
        return "battle_service.finish_skill_triggers.apply_cute_growth"
    if kind == "trait" and passive_stat_rule(text):
        return "passive_stat_service.capture"
    if kind == "trait" and text == STARWATCH:
        return "turn_settlement_service._settle_starfall_damage"
    if kind == "trait" and text == "根据自己的血脉，入场时获得不同效果。":
        return "trait_profile_service.enter"
    if kind == "trait" and threat_rule(text):
        return "threat_service.confirm"
    return None


def _legacy_details(current: dict | None, candidate_operations: list[str]) -> dict:
    """整理旧结构化规则与新候选的复核线索，不据字段重叠推断可安全停用。"""
    if current is None:
        return dict(
            field_keys={}, effect_operation_types=[], future_hooks=[],
            effect_signatures=[], exact_operation_name_overlap=[],
        )

    parsed: dict[str, object] = {}
    field_keys: dict[str, list[str]] = {}
    for field in _LEGACY_FIELDS:
        raw = current.get(field)
        if not raw:
            continue
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            field_keys[field] = ["<invalid_json>"]
            continue
        if not value:
            continue
        parsed[field] = value
        if isinstance(value, dict):
            field_keys[field] = sorted(str(key) for key in value)
        elif isinstance(value, list):
            field_keys[field] = [f"<list_items:{len(value)}>"]
        else:
            field_keys[field] = [f"<{type(value).__name__}>"]

    operations = parsed.get("effect_operations_json")
    effect_operation_types = sorted({
        str(operation.get("operation") or operation.get("op_type") or operation.get("type"))
        for operation in operations
        if isinstance(operation, dict)
        and (operation.get("operation") or operation.get("op_type") or operation.get("type"))
    }) if isinstance(operations, list) else []
    effect_signatures = []
    if isinstance(operations, list):
        for operation in operations:
            if not isinstance(operation, dict):
                continue
            effect_signatures.append({
                key: operation[key]
                for key in (
                    "operation", "op_type", "type", "effect_id", "weather_id",
                    "resource_type", "value_from", "target", "condition", "timing",
                )
                if operation.get(key) is not None
            })

    damage_rule = parsed.get("damage_rule_json")
    review = damage_rule.get("manual_review") if isinstance(damage_rule, dict) else None
    hooks = review.get("future_hooks") if isinstance(review, dict) else None
    if not isinstance(hooks, list) and isinstance(damage_rule, dict):
        hooks = damage_rule.get("future_hooks")
    future_hooks = sorted({
        (str(hook.get("hook_type") or "<unknown>"), str(hook.get("status") or "unmarked"))
        for hook in hooks
        if isinstance(hook, dict)
    }) if isinstance(hooks, list) else []

    return dict(
        field_keys=field_keys,
        effect_operation_types=effect_operation_types,
        effect_signatures=effect_signatures,
        future_hooks=[dict(hook_type=kind, status=status) for kind, status in future_hooks],
        exact_operation_name_overlap=sorted(
            set(effect_operation_types) & set(candidate_operations)
        ),
    )


def _legacy_mapping(
    legacy_fields: list[str],
    effect_operations: list[str],
    future_hooks: list[dict],
    exact_overlap: list[str],
    formal_scope: str | None,
    semantic_overlap: bool = False,
) -> dict:
    """为每条定义给出唯一的旧字段处置类别。

    这是迁移审计的机器可读索引，不代表可以自动停用旧字段。需要实际事件
    对照的类别明确标为 review，防止把字段同名误判为机制等价。
    """
    if exact_overlap:
        status = "blocked_direct_overlap"
        reason = "旧效果操作名与候选分支相同，需以实际事件决定唯一执行路径"
    elif semantic_overlap:
        status = "blocked_semantic_overlap"
        reason = "旧操作与候选分支写入相同状态或资源对象，需以实际事件决定唯一执行路径"
    elif effect_operations:
        status = "semantic_effect_overlap_review"
        reason = "旧效果操作与候选分支可能表达同一效果，但名称不同"
    elif any(hook.get("status") == "executable" for hook in future_hooks):
        status = "executable_hook_overlap_review"
        reason = "旧 future hook 标记为 executable，需要核对正式消费者"
    elif future_hooks:
        status = "future_hook_inventory_only"
        reason = "future hook 仍作为历史审计资料保留，不自动执行"
    elif formal_scope:
        status = "shared_adapter_overlap_review"
        reason = "已有正式适配器，仍需验证旧字段是否重复产生副作用"
    elif legacy_fields:
        status = "legacy_formula_compatibility"
        reason = "保留基础公式和连击兼容读取，候选机制尚未证明可替代全部字段"
    else:
        status = "candidate_only"
        reason = "没有旧结构化字段"
    return dict(
        status=status,
        reason=reason,
        formal_scope=formal_scope,
        requires_event_vector=status.endswith("review") or status.startswith("blocked_"),
    )


def _event_vector_plan(
    kind: str,
    operations: list[str],
    legacy_signatures: list[dict],
    candidate_signatures: list[dict],
    mapping: dict,
) -> dict | None:
    """为需要运行时对照的定义生成统一事实模板。

    模板只描述需要冻结的输入，不伪造旧执行器或候选执行结果。这样所有重叠项
    都能进入同一批量校验队列，局内事实不足时仍保持 unknown。
    """
    if not mapping["requires_event_vector"]:
        return None
    phases = sorted({str(item.get("phase")) for item in candidate_signatures if item.get("phase")})
    facts = {"skill_completion": "required"} if kind == "skill" else {"trigger": "required"}
    if any(item.get("response") for item in legacy_signatures) or any(
        item.get("response") for item in candidate_signatures
    ) or any("response" in operation for operation in operations):
        facts["response"] = "required"
    if any(item.get("value_from") for item in legacy_signatures + candidate_signatures):
        facts["actual_resource_value"] = "required"
    if any(item in {"interrupt_action", "refund_interrupted_energy"} for item in operations):
        facts["opponent_action"] = "required"
    return {
        "status": "template_ready",
        "trigger": "skill_use" if kind == "skill" else "trait_event",
        "phases": phases,
        "required_facts": facts,
        "assertions": ["legacy_result", "candidate_result", "side_effects_once", "void_replay"],
        "result_policy": "unknown_when_required_fact_missing",
    }


_AUDIT_TRIGGERS = {
    "entry", "exit", "opponent_exit", "turn_end", "turn_start", "leader_activation",
    "battle_start", "reaction", "incoming_attack",
}
_SKILL_PHASES = {"on_use", "after_use", "after_hit", "charge", "selection"}


def _minimum_use(definition, phase: str) -> Use | None:
    """为单个候选阶段构造最小事实。

    这里只填结构上必需的事实。实际命中、应对、威胁、历史层数等信息不由
    审计猜测，交给规划器返回 unknown。独立执行器尚未暴露的阶段保留为
    unknown_fact，不能把“没有入口”误报成运行错误。
    """
    if phase not in _SKILL_PHASES and phase not in _AUDIT_TRIGGERS:
        return None
    is_skill = definition.kind == "skill"
    skill_id = definition.id if is_skill else "core_skill_focus_energy"
    basis = definition.provenance.basis if definition.provenance else None
    slots = tuple(
        Slot(
            slot_id=f"audit-slot-{index}",
            skill_id=skill_id if index == 0 and is_skill else "core_skill_focus_energy",
            power=(basis.power if index == 0 and is_skill and basis else None),
            energy=(basis.energy if index == 0 and is_skill and basis else None),
            confirmed=True,
        )
        for index in range(4)
    )
    values = dict(
        battle_id="rule-audit",
        action_id=f"audit-{definition.id}-{phase}",
        side=Side.SELF,
        actor_id="audit-actor",
        form_id=definition.elf_ids[0] if definition.elf_ids else "audit-form",
        opponent_id="audit-opponent",
        slots=slots,
        confirmed=True,
    )
    if phase in _SKILL_PHASES:
        values.update(
            trigger="skill",
            used_slot="audit-slot-0",
            skill_completion="completed",
        )
        if phase == "after_hit":
            values.update(hit_index=1, hit_count=1, hit_result="unknown")
    else:
        # Use 校验要求非技能事件不能带出招结果或当前使用槽。
        values["trigger"] = phase
    return Use(**values)


def _minimum_fact_audit(program: Program, definition) -> dict:
    """运行每个定义的最小事实规划审计并区分未知事实与运行错误。"""
    phases = sorted({branch.phase for branch in definition.branches})
    surfaces = []
    for phase in phases:
        use = _minimum_use(definition, phase)
        if use is None:
            surfaces.append({
                "phase": phase,
                "status": "unknown_fact",
                "reason": "该阶段没有可独立构造的 Use 事件入口",
            })
            continue
        try:
            result = plan(program, use)
        except Exception as exc:  # pragma: no cover - 全量包审计会记录具体错误
            surfaces.append({
                "phase": phase,
                "status": "runtime_error",
                "reason": f"{type(exc).__name__}: {str(exc).splitlines()[0]}",
            })
            continue
        decisions = tuple(item for item in result.decisions if item.definition_id == definition.id)
        reasons = sorted(
            {
                item.reason
                for item in decisions
                if item.status == "unknown" and item.reason
            }
        )
        if any(item.status == "unknown" for item in decisions) or not decisions:
            surfaces.append({
                "phase": phase,
                "status": "unknown_fact",
                "decision_count": len(decisions),
                "unknown_reasons": reasons,
            })
        else:
            surfaces.append({
                "phase": phase,
                "status": "planned",
                "decision_count": len(decisions),
                "decision_statuses": dict(Counter(item.status for item in decisions)),
            })
    if any(item["status"] == "runtime_error" for item in surfaces):
        status = "runtime_error"
    elif any(item["status"] == "unknown_fact" for item in surfaces):
        status = "unknown_fact"
    else:
        status = "planned"
    return {
        "status": status,
        "surfaces": surfaces,
        "planned_surfaces": sum(item["status"] == "planned" for item in surfaces),
        "unknown_fact_surfaces": sum(item["status"] == "unknown_fact" for item in surfaces),
        "runtime_error_surfaces": sum(item["status"] == "runtime_error" for item in surfaces),
    }


def _differences(db: sqlite3.Connection, program: Program) -> list[dict]:
    columns = {row["name"] for row in db.execute("PRAGMA table_info(skill_definition)")}
    tags = "tags_json" if "tags_json" in columns else "NULL AS tags_json"
    skills = {row["skill_id"]: dict(row) for row in db.execute(
        "SELECT skill_id,raw_description,base_power,base_energy_cost,skill_category,element_type,"
        f"damage_rule_json,hit_rule_json,effect_operations_json,{tags} FROM skill_definition"
    )}
    rows = []
    for definition in program.rules.definitions:
        provenance = definition.provenance
        text = provenance.description if provenance else ""
        current = skills.get(definition.id) if definition.kind == "skill" else None
        changes = []
        basis = provenance.basis if provenance else None
        if current and basis:
            for key, field in _BASE_FIELDS.items():
                value = getattr(basis, key)
                # 不用变化威力或未确认威力覆盖已保存的数值。
                if value is not None and value != current[field]:
                    compatible = field == "skill_category" and battle_skill_category(
                        current[field], current["tags_json"],
                    ) == value
                    changes.append(dict(field=field, before=current[field], after=value,
                                        classification="compatible_storage" if compatible
                                        else "requires_review"))
        legacy = [field for field in _LEGACY_FIELDS
                  if current and current[field] and json.loads(current[field])]
        scope = _formal_scope(definition.kind, text)
        candidate_operations = sorted({branch.operation for branch in definition.branches})
        legacy_details = _legacy_details(current, candidate_operations)
        candidate_signatures = []
        for branch in definition.branches:
            signature = {
                "operation": branch.operation,
                "target": branch.target,
                "phase": branch.phase,
            }
            for key in ("effect_id", "weather_id", "resource_type", "value_from", "field"):
                if branch.params.get(key) is not None:
                    signature[key] = branch.params[key]
            candidate_signatures.append(signature)
        legacy_effect_ids = {
            value for item in legacy_details["effect_signatures"]
            for key in ("effect_id", "weather_id")
            if (value := item.get(key)) is not None
        }
        candidate_effect_ids = {
            value for item in candidate_signatures
            for key in ("effect_id", "weather_id")
            if (value := item.get(key)) is not None
        }
        semantic_overlap = bool(legacy_effect_ids & candidate_effect_ids)
        rows.append(dict(
            kind=definition.kind, id=definition.id, name=definition.name,
            pending=list(definition.pending),
            operations=candidate_operations,
            formal_comparison_scope=scope,
            comparison_status="shared_adapter_found" if scope
            else "unassessed",
            # 共用描述匹配不等于逐条实测通过，也不意味着这些旧 JSON 均应删除。
            legacy_rule_fields=legacy, base_changes=changes,
            legacy_field_keys=legacy_details["field_keys"],
            legacy_effect_operation_types=legacy_details["effect_operation_types"],
            legacy_effect_signatures=legacy_details["effect_signatures"],
            candidate_effect_signatures=candidate_signatures,
            semantic_overlap_signals=sorted(legacy_effect_ids & candidate_effect_ids),
            legacy_future_hooks=legacy_details["future_hooks"],
            exact_operation_name_overlap=legacy_details["exact_operation_name_overlap"],
            legacy_mapping=_legacy_mapping(
                legacy, legacy_details["effect_operation_types"],
                legacy_details["future_hooks"], legacy_details["exact_operation_name_overlap"],
                scope, semantic_overlap,
            ),
            event_vector_plan=_event_vector_plan(
                definition.kind, candidate_operations,
                legacy_details["effect_signatures"], candidate_signatures,
                _legacy_mapping(
                    legacy, legacy_details["effect_operation_types"],
                    legacy_details["future_hooks"], legacy_details["exact_operation_name_overlap"],
                    scope, semantic_overlap,
                ),
            ),
            minimum_fact_audit=_minimum_fact_audit(program, definition),
            description_matches=(current["raw_description"] == text)
            if current and provenance else None,
        ))
    return rows


def trial(raw: bytes, database: Path, *, mechanisms: bool = False) -> dict:
    """副本中试写基础字段后回滚。可选执行对照始终使用隔离的合成对局。"""
    program = compile_rules(raw)
    with TemporaryDirectory(prefix="rock-rule-trial-") as directory:
        root = Path(directory)
        copied = root / "trial.db"
        snapshot(database, copied)
        with closing(connect(copied, "rw")) as db:
            errors = check_references(db, program)
            if errors:
                return dict(fingerprint=program.fingerprint, source_read_only=True,
                            dry_run=True, errors=errors)
            definitions = _differences(db, program)
            before = [tuple(row) for row in db.execute(
                "SELECT skill_id,base_power,base_energy_cost,skill_category,element_type "
                "FROM skill_definition ORDER BY skill_id"
            )]
            changes = 0
            db.execute("BEGIN")
            try:
                for item in definitions:
                    for change in item["base_changes"]:
                        # 字段只来自本模块的常量映射，不接受输入中的 SQL 标识符。
                        db.execute(f'UPDATE skill_definition SET "{change["field"]}"=? '
                                   'WHERE skill_id=?', (change["after"], item["id"]))
                        value = db.execute(
                            f'SELECT "{change["field"]}" FROM skill_definition WHERE skill_id=?',
                            (item["id"],),
                        ).fetchone()[0]
                        if value != change["after"]:
                            raise ValueError("副本基础字段试写结果不符")
                        changes += 1
                check(db)
            finally:
                db.rollback()
            after = [tuple(row) for row in db.execute(
                "SELECT skill_id,base_power,base_energy_cost,skill_category,element_type "
                "FROM skill_definition ORDER BY skill_id"
            )]
            if before != after:
                raise ValueError("副本回滚未恢复基础字段")
        staged = stage(raw, copied, root / "candidates", commit=True)
        repeated = stage(raw, copied, root / "candidates", commit=True)
        if staged["errors"] or repeated["errors"] or not repeated["already_staged"]:
            raise ValueError("副本候选封存或幂等检查失败")
        used = {(branch.operation, branch.revision) for definition in program.rules.definitions
                for branch in definition.branches}
        declared = {(item.id, item.revision) for item in program.rules.required_capabilities}
        gaps = []
        if used - declared:
            gaps.append("包内尚未完整声明能力依赖")
        if not program.rules.test_vectors:
            gaps.append("包内尚无验收向量")
        event_vector_required = sum(
            row["legacy_mapping"]["requires_event_vector"] for row in definitions
        )
        if event_vector_required:
            gaps.append(f"共 {event_vector_required} 条旧字段/候选关系，需结合事件对照清单分组放行")
        audit_runtime_errors = sum(
            row["minimum_fact_audit"]["runtime_error_surfaces"] for row in definitions
        )
        if audit_runtime_errors:
            gaps.append(f"最小事实规划审计发现 {audit_runtime_errors} 个运行错误，必须先修复")
        errors = []
        extra = {}
        if mechanisms:
            from app.services.rule_rehearsal_service import rehearse

            result = rehearse(copied, root / "candidates", program)
            extra["rehearsal"] = result
            risks = sum(bool(case.get("duplicate_risk")) for case in result["cases"])
            if risks:
                errors.append(f"已有正式写入时仍有 {risks} 项候选写入计划，需要核对重复风险")
            if failures := result["counts"].get("error"):
                errors.append(f"机制副本试运行发现 {failures} 项执行或回放异常")
            if failures := result["trait_counts"].get("error"):
                errors.append(f"特性持有者副本实跑发现 {failures} 项异常")
            if result["counts"].get("different") or result["counts"].get("blocked"):
                gaps.append("存在未验证或结果不同的技能分支，禁止整包覆盖")
        gaps.append("仍需逐组核对实际结算与候选提案，尚未完成整包接管验证")
        return dict(
            season=program.rules.season, version=program.rules.version,
            fingerprint=program.fingerprint, source_read_only=True, dry_run=True,
            scope="mechanisms" if mechanisms else "base_fields_and_candidate_staging",
            activated=False, errors=errors, definitions=definitions, **extra,
            summary=dict(
                definitions=len(definitions),
                description_differences=sum(
                    row["description_matches"] is False for row in definitions
                ),
                duplicate_risks=risks if mechanisms else None,
                comparison_status=dict(Counter(row["comparison_status"] for row in definitions)),
                with_legacy_rules=sum(bool(row["legacy_rule_fields"]) for row in definitions),
                with_legacy_effect_operations=sum(
                    bool(row["legacy_effect_operation_types"]) for row in definitions
                ),
                with_legacy_future_hooks=sum(
                    bool(row["legacy_future_hooks"]) for row in definitions
                ),
                legacy_and_candidate_both_present=sum(
                    bool(row["legacy_rule_fields"] and row["operations"]) for row in definitions
                ),
                legacy_mapping_status=dict(Counter(
                    row["legacy_mapping"]["status"] for row in definitions
                )),
                legacy_mapping_event_vector_required=sum(
                    row["legacy_mapping"]["requires_event_vector"] for row in definitions
                ),
                event_vector_templates_ready=sum(
                    row["event_vector_plan"] is not None for row in definitions
                ),
                minimum_fact_audit_status=dict(Counter(
                    row["minimum_fact_audit"]["status"] for row in definitions
                )),
                minimum_fact_audit_surfaces=dict(Counter(
                    surface["status"]
                    for row in definitions
                    for surface in row["minimum_fact_audit"]["surfaces"]
                )),
                minimum_fact_audit_unknown_reasons=dict(Counter(
                    reason
                    for row in definitions
                    for surface in row["minimum_fact_audit"]["surfaces"]
                    for reason in surface.get("unknown_reasons", ())
                )),
                minimum_fact_audit_runtime_errors=sum(
                    row["minimum_fact_audit"]["runtime_error_surfaces"]
                    for row in definitions
                ),
                exact_operation_name_overlap_definitions=sum(
                    bool(row["exact_operation_name_overlap"]) for row in definitions
                ),
                legacy_effect_operation_kinds=dict(Counter(
                    operation
                    for row in definitions
                    for operation in row["legacy_effect_operation_types"]
                )),
                legacy_future_hook_kinds=dict(Counter(
                    hook["hook_type"] for row in definitions for hook in row["legacy_future_hooks"]
                )),
                base_changed_definitions=sum(bool(row["base_changes"]) for row in definitions),
                base_field_trial_writes=changes, rollback_verified=True,
                base_changes_by_field=dict(Counter(
                    change["field"] for row in definitions for change in row["base_changes"]
                )),
                base_changes_by_classification=dict(Counter(
                    change["classification"]
                    for row in definitions for change in row["base_changes"]
                )),
                staging_idempotent=repeated["already_staged"],
                used_capabilities=len(used), declared_capabilities=len(declared),
                test_vectors=len(program.rules.test_vectors),
            ),
            activation_blockers=gaps,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--mechanisms", action="store_true", help="在副本对照技能执行、重放和作废")
    parser.add_argument("--output", type=Path, help="可选 JSON 报告路径，必须是新文件")
    args = parser.parse_args()
    try:
        if args.output and (args.output.suffix.lower() != ".json" or args.output.exists()):
            raise ValueError("报告须写入新的 .json 文件，不覆盖已有文件")
        report = trial(args.source.read_bytes(), args.database, mechanisms=args.mechanisms)
        if args.output:
            with args.output.open("xb") as handle:
                handle.write(encode(report))
        brief = {k: v for k, v in report.items() if k not in ("definitions", "rehearsal")}
        if "rehearsal" in report:
            brief["rehearsal_counts"] = report["rehearsal"]["counts"]
            brief["trait_counts"] = report["rehearsal"]["trait_counts"]
        print(json.dumps(brief, ensure_ascii=False, indent=2))
        return int(bool(report["errors"]))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"errors": [str(exc)]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
