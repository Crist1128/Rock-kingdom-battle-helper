"""整招完成时执行组操作，旧技能 JSON 在两个入口均跳过，避免重复结算。"""

from typing import TYPE_CHECKING

from app.battle_engine.mark_rules import GroupSkill, group_skill
from app.models.battle import Battle
from app.models.event import BattleEvent
from app.models.static import EffectDefinition
from app.services.modifier_transfer import _rows
from app.services.return_service import active_states

if TYPE_CHECKING:
    from app.services.effect_operation_executor import EffectOperationExecutor


def complete(
    executor: "EffectOperationExecutor", event: BattleEvent, text: str, facts: dict,
    *, kind: GroupSkill | None = None,
) -> list[dict]:
    """先冻结操作集合。转换奖励只计实际移除层数，不能使用请求移除量。"""
    kind = kind or group_skill(text)
    if not kind:
        return []
    battle = executor.db.get(Battle, event.battle_id)
    if (
        not battle or battle.turn_number != event.turn_number or event.is_voided
        or not event.skill_confirmed
        or facts.get("skill_completion") in ("unknown", "interrupted")
        or facts.get("hit_result") in ("missed", "blocked", "unknown")
    ):
        return [dict(status="skipped", reason="unconfirmed_group_action")]
    states = active_states(executor.db, battle)
    actor = states.get(event.actor_side)
    other = states.get("enemy" if event.actor_side == "self" else "self")
    if (
        not actor or actor.elf_id != event.actor_elf_id or not other
        or event.target_side not in (None, other.side)
        or (event.target_elf_id and event.target_elf_id != other.elf_id)
    ):
        return [dict(status="unknown", reason="missing_group_target")]

    run = executor.execute_operations_for_event
    if kind == "blood":
        from app.services.buff_service import ensure_buff_definitions
        from app.services.survival_service import SURVIVAL

        flag = (facts.get("condition_flags") or {}).get("response_attack_success")
        if flag is None:
            flag = facts.get("response_attack_success")
        if flag is None:
            return [dict(status="unknown", reason="confirm_attack_response")]
        if flag is not True:
            return [dict(status="skipped", reason="attack_response_failed")]
        ensure_buff_definitions(executor.db, [dict(effect_id=SURVIVAL)])
        return run(event, [dict(op_type="apply_effect", effect_id=SURVIVAL,
                                layers=1, target="actor_side", remaining_turns=1)])
    if kind == "combustion":
        # 即时灼烧与回合末共用同一结算入口，翻倍后才读取层数。
        from app.services.turn_settlement_service import TurnSettlementService

        results = run(event, [dict(
            op_type="multiply_layers", target=other.side,
            effect_id="effect_burn", multiplier=2,
        )])
        if results and results[0].get("status") == "executed":
            results.append(TurnSettlementService(executor.db).settle_immediate_status(
                battle, event, other, "effect_burn",
            ))
        return results
    marks = kind in ("add_marks", "burn_marks")
    sources = _rows(executor, other, marks=marks, all_negative=kind == "double_negative")
    if marks:
        sources += _rows(executor, actor, marks=True)
    if kind == "add_marks":
        return run(event, [
            dict(op_type="apply_effect", effect_id=row.effect_id, target=row.owner_side, layers=1)
            for row, _, _ in sources
        ])
    if kind == "starfall_response":
        key = "effect_starfall_mark"
        definition = executor.db.get(EffectDefinition, key)
        if not definition or definition.deleted_at or definition.owner_scope != "side":
            return [dict(status="unknown", reason="missing_effect_definition", effect_id=key)]
        results = run(event, [dict(
            op_type="apply_effect", target=other.side, effect_id=key, layers=3,
        )])
        # 新增失败时，不扩大原有印记。应对未确认只挂起翻倍分支。
        if results[0]["status"] != "executed":
            return results
        flag = (facts.get("condition_flags") or {}).get("response_defense_success")
        if flag is None:
            flag = facts.get("response_defense_success")
        if flag is None:
            results.append(dict(status="unknown", reason="confirm_defense_response"))
        elif flag is True:
            results.extend(run(event, [dict(
                op_type="multiply_layers", target=other.side, effect_id=key, multiplier=2,
            )]))
        return results
    if kind == "double_negative":
        return run(event, [
            dict(op_type="multiply_layers", effect_id=row.effect_id,
                 target=other.side, multiplier=2)
            for row, definition, _ in sources if definition.polarity == "negative"
        ])
    if kind == "poison_buffs":
        sources = [source for source in sources if source[1].polarity == "positive"]
    if not sources:
        return [dict(status="skipped", reason="no_matching_effects")]
    key = "effect_burn" if kind == "burn_marks" else "effect_poison"
    definition = executor.db.get(EffectDefinition, key)
    if not definition or definition.deleted_at or definition.owner_scope != "elf":
        return [dict(status="unknown", reason="missing_effect_definition", effect_id=key)]
    results = run(event, [dict(
        op_type="clear_effect_layers", target="field",
        selected_effect_instance_layers=[
            dict(instance_id=row.instance_id, layers=count) for row, _, count in sources
        ],
    )])
    removed = sum(row["cleared_layers"] for row in results[0].get("changed_effects", []))
    if removed:
        if kind == "poison_buffs":
            from app.services.ailment_service import opponent_immune

            immune = opponent_immune(executor.db, event, facts, key)
            if immune is not False:
                results.append(dict(
                    status="skipped" if immune else "unknown",
                    reason="属性免疫" if immune else "目标中毒免疫未知",
                    effect_id=key, operation="apply_effect", removed_layers=removed,
                ))
                return results
        reward = run(event, [dict(
            op_type="apply_effect", target=other.side, effect_id=key,
            layers=removed * (5 if kind == "burn_marks" else 1),
        )])
        results.extend(dict(row, removed_layers=removed) for row in reward)
    return results
