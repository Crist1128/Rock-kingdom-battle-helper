"""正式战斗蓄力事实。就绪和免蓄力沿用统一的精灵状态。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.compiler import Program
from app.battle_engine.schema import Branch, Definition
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.enums import BattleEventType
from app.models.battle import Battle, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, SkillDefinition
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import current_ability
from app.services.live_rule_service import groups, match, season_six
from app.services.return_service import active_states
from app.utils.json import loads_json


def fixed_hits(skill: SkillDefinition) -> int | None:
    item = match(skill)
    if item and item[0] == "charge":
        basis = item[2].provenance.basis
        if basis and basis.hits and basis.hits > 1:
            return basis.hits
    return None


def requirement(skill: SkillDefinition) -> Branch | None:
    item = match(skill)
    if item and item[0] == "charge":
        return next((b for b in item[2].branches if b.operation == "charge"), None)
    return None


def prepared_group(
    db: Session, event: BattleEvent, state: dict,
) -> tuple[str, Program, Definition] | None:
    """分组关停后仍让已付款的蓄力按原审核版本完成，拒绝跨精灵或跨版本套用。"""
    if not (source_id := state.get("preparation_event_id")):
        return None
    source = db.get(BattleEvent, source_id)
    if not source or source.event_type != BattleEventType.SKILL_USE:
        return None
    runtime = loads_json(source.payload_json, {}).get("skill_runtime") or {}
    frozen = runtime.get("live_rule") or {}
    if frozen.get("group") != "charge":
        return None
    item = groups(("charge",)).get(event.skill_id)
    if not item or frozen.get("fingerprint") != item[1].fingerprint:
        item = season_six(("charge",)).get(event.skill_id)
    if (source.is_voided or source.deleted_at or not source.skill_confirmed
            or source.battle_id != event.battle_id or source.actor_side != event.actor_side
            or source.actor_elf_id != event.actor_elf_id or source.skill_id != event.skill_id
            or source.turn_number != event.turn_number - 1
            or (runtime.get("charge") or {}).get("phase") != "charge_started"
            or not item or frozen.get("fingerprint") != item[1].fingerprint
            or frozen.get("version") != item[1].rules.version
            or frozen.get("skill_id") != event.skill_id):
        raise ValueError("蓄力准备记录或规则版本不匹配，请核对原出招")
    return item


def preview(
    db: Session, battle: Battle, skill: SkillDefinition, slot: dict, effects: list[dict],
    requires_charge: bool,
) -> dict:
    """只读显示下一次选招的准备、释放或免蓄力。未知受击威力不作为击杀依据。"""
    event = BattleEvent(battle_id=battle.battle_id, turn_number=battle.turn_number,
                        actor_side=slot["side"], actor_elf_id=slot["elf_id"])
    own = {e["effect_id"]: e for e in effects if e.get("is_active")
           and e.get("owner_side") == event.actor_side
           and e.get("owner_elf_id") == event.actor_elf_id}
    ready = own.get("effect_charge_ready")
    branch = requirement(skill)
    threshold = branch.params.get("threshold") if branch else None
    count = count_preparations(db, event) if threshold else None
    phase = "prepare"
    if ready:
        if (ready.get("source_skill_id") == skill.skill_id
                and ready.get("applied_turn") == event.turn_number - 1):
            phase = "release"
        elif (ready.get("source_skill_id") == skill.skill_id
              and ready.get("applied_turn") == event.turn_number):
            phase = "waiting"
        elif ready.get("applied_turn") != event.turn_number - 1 or not can_change(db, event, skill):
            phase = "locked"
        elif not requires_charge:
            phase = "cancel"
    if phase == "prepare" and ("effect_next_charge_free" in own
                               or threshold and count >= threshold):
        phase = "bypass"
    item = match(skill)
    reactive = item and any(b.operation == "charge_damage_power" for b in item[2].branches)
    return dict(phase=phase, count=count, threshold=threshold, hits=fixed_hits(skill),
                pending_power=bool(reactive and phase != "bypass"
                                   and slot.get("current_power") is None))


def count_preparations(db: Session, event: BattleEvent) -> int:
    """只计算该精灵实际成功进入准备的行动，排除已作废、重复分段和免蓄力。"""
    rows = db.scalars(select(BattleEvent.payload_json).where(
        BattleEvent.battle_id == event.battle_id, BattleEvent.actor_side == event.actor_side,
        BattleEvent.actor_elf_id == event.actor_elf_id, BattleEvent.is_voided.is_(False),
        BattleEvent.deleted_at.is_(None), BattleEvent.skill_confirmed.is_(True),
        BattleEvent.event_type == BattleEventType.SKILL_USE,
        BattleEvent.turn_number < event.turn_number,
    ))
    count = 0
    for row in rows:
        runtime = loads_json(row, {}).get("skill_runtime") or {}
        charge = runtime.get("charge") or {}
        if (not runtime.get("continuation") and charge.get("phase") == "charge_started"
                and any(item.get("status") == "executed"
                        and item.get("effect_id") == "effect_charge_ready"
                        for item in charge.get("state_operation_results", []))):
            count += 1
    return count


def can_change(db: Session, event: BattleEvent, skill: SkillDefinition) -> bool:
    if skill.skill_id == DEFAULT_COMMON_SKILL_ID or any(
        text in (skill.raw_description or "")
        for text in ("本技能可以在蓄力状态下使用", "本技能可在蓄力状态下使用")
    ):
        return True
    battle = db.get(Battle, event.battle_id)
    actor = active_states(db, battle).get(event.actor_side)
    if not actor or actor.elf_id != event.actor_elf_id:
        return False
    ability = current_ability(db, actor)
    if "可以使用任一携带技能" not in (ability.get("description") or ""):
        return False
    return bool(db.scalar(select(BattleSkillSlot.slot_id).where(
        BattleSkillSlot.battle_id == event.battle_id,
        BattleSkillSlot.side == event.actor_side, BattleSkillSlot.elf_id == actor.elf_id,
        BattleSkillSlot.skill_id == skill.skill_id, BattleSkillSlot.deleted_at.is_(None),
        ~BattleSkillSlot.slot_id.startswith("recommended_skill_slot:"),
        BattleSkillSlot.manual_override.is_(True) if event.actor_side == "self" else True,
        BattleSkillSlot.slot_index.between(0, 3),
    )))


def resolve(
    db: Session, event: BattleEvent, skill: SkillDefinition, requires: bool,
    ready: BattleEffectInstance | None, waiver: BattleEffectInstance | None,
) -> dict:
    """在扣能及新增效果之前确定阶段。改选取消原招，另选蓄力招时重新准备。"""
    result = {"phase": "not_required"}
    if not event.skill_confirmed:
        return result
    if ready:
        if ready.applied_turn != event.turn_number - 1:
            raise ValueError("蓄力只能在准备后的下一回合释放，请核对回合或修正就绪状态")
        if ready.source_skill_id != skill.skill_id:
            if not can_change(db, event, skill):
                raise ValueError("蓄力中只能释放原招、聚能、切换或使用明确允许改选的技能")
            result["cancelled_skill_id"] = ready.source_skill_id
            ready = None
    if waiver:
        result["bypass_effect_instance_id"] = waiver.instance_id
    if not requires and not ready:
        return result
    branch = requirement(skill)
    threshold = branch.params.get("threshold") if branch else None
    reached = False
    if threshold:
        count = count_preparations(db, event)
        result["facts"] = dict(values=[dict(metric="battle_charge_count", value=count)])
        reached = count >= threshold
    data = loads_json(event.payload_json, {})
    outcome = data.get("charge_release_outcome")
    if data.get("skill_completion") == "interrupted":
        outcome = "interrupted"
    if ready:
        result.update(phase="charge_released", charged_skill_id=ready.source_skill_id,
                      preparation_event_id=ready.source_event_id,
                      ready_effect_instance_id=ready.instance_id,
                      release_energy_cost_policy="no_second_cost")
    elif waiver or reached:
        result.update(phase="charge_bypassed", release_energy_cost_policy="consume_now",
                      history_bypass=bool(reached and not waiver))
    elif event.event_type != BattleEventType.SKILL_USE:
        return dict(phase="charge_source_unknown", reason="未记录准备或免蓄力来源")
    elif data.get("charge_release_outcome") is not None:
        raise ValueError("未记录准备或免蓄力来源，请先补录准备或直接录入实测伤害")
    else:
        result.update(phase="charge_started", selected_skill_id=skill.skill_id,
                      first_turn_energy_cost_policy="consume_now")
        outcome = None
    if (result["phase"] != "charge_started" and outcome is None
            and data.get("skill_completion") != "unknown"):
        outcome = "success"
    result["context"] = dict(
        turn=event.turn_number, started_turn=ready.applied_turn if ready else None,
        ready_skill_id=ready.source_skill_id if ready else None,
        bypass=bool(waiver), outcome=outcome,
        received_attack=data.get("charge_received_attack"),
        received_attack_power=data.get("charge_received_attack_power"),
    )
    return result


def apply(db: Session, event: BattleEvent, state: dict) -> None:
    """先消耗旧状态，避免再次使用架势时把刚获得的下一次免蓄力清掉。"""
    operations = []
    if state.get("ready_effect_instance_id") or state.get("cancelled_skill_id"):
        operations.append(dict(op_type="remove_effect", effect_id="effect_charge_ready"))
    if state.get("bypass_effect_instance_id"):
        operations.append(dict(op_type="remove_effect", effect_id="effect_next_charge_free"))
    if state["phase"] == "charge_started":
        operations.append(dict(op_type="apply_effect", effect_id="effect_charge_ready", layers=1))
    if operations:
        rows = EffectOperationExecutor(db).execute_operations_for_event(event, [
            dict(op, target="actor_side", condition="always", timing="on_skill_use")
            for op in operations
        ])
        if any(row.get("status") != "executed" for row in rows):
            raise ValueError("无法更新蓄力状态，请检查状态定义和当前精灵")
        state["state_operation_results"] = rows


def expire(db: Session, event: BattleEvent) -> list[str]:
    """真实回合末清理错过释放回合的就绪状态，不随额外回合末重复计算。"""
    ids = []
    for row in db.scalars(select(BattleEffectInstance).where(
        BattleEffectInstance.battle_id == event.battle_id,
        BattleEffectInstance.effect_id == "effect_charge_ready",
        BattleEffectInstance.applied_turn < event.turn_number,
        BattleEffectInstance.is_active.is_(True), BattleEffectInstance.deleted_at.is_(None),
    )):
        before = row.layers
        row.layers, row.is_active, row.remaining_turns = 0, False, 0
        row.last_updated_turn = event.turn_number
        EffectOperationExecutor(db)._create_effect_change_event(
            battle_event=event, definition=db.get(EffectDefinition, row.effect_id), instance=row,
            change_type="expire", layers_before=before, condition_branch=None,
            reason="charge_release_turn_ended",
        )
        ids.append(row.instance_id)
    return ids
