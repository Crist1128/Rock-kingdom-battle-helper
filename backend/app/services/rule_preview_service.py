"""只读适配现有战斗查询。历史解释只接受已保存的输入，不根据当前库补全。"""

from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.burst_history import bind_recorded_inheritance
from app.battle_engine.compiler import Program
from app.battle_engine.dedication import snapshot_from_effects
from app.battle_engine.planner import Plan
from app.battle_engine.replay import PreviewRecord, record_preview
from app.battle_engine.schema import (
    ActionFacts,
    ActiveEffect,
    ChargeContext,
    ChoiceSelection,
    ResponseOutcome,
    Slot,
    Use,
)
from app.core.enums import BattleEventType, Side
from app.models.battle import Battle
from app.models.event import BattleEvent
from app.models.static import ElfDefinition, SkillDefinition
from app.services.battle_state_query_service import BattleStateQueryService
from app.services.entry_service import entry_timing
from app.services.rule_history_service import capture_effect_history
from app.utils.json import loads_json

_SKILL_COMPLETIONS = {"completed", "interrupted", "unknown"}


def capture_current_use(
    db: Session,
    *,
    battle_id: str,
    side: Side,
    action_id: str | None,
    used_slot: str | None,
    event: BattleEvent | None = None,
    confirmed: bool,
    use_index: int = 1,
    effect_history_complete: bool = False,
    response: ResponseOutcome | None = None,
    opponent_switched: bool | None = None,
    order: Literal["first", "last"] | None = None,
    previous_status: bool | None = None,
    previous_response: bool | None = None,
    debuff_layers: int | None = None,
    external_cost_delta: int | None = None,
    release_outcome: Literal["success", "interrupted", "defeated"] | None = None,
    charge_context: ChargeContext | None = None,
    skill_completion: Literal["completed", "interrupted", "unknown"] | None = None,
    target_poison_immunity: bool | None = None,
    hit_index: int | None = None,
    hit_count: int | None = None,
    hit_result: Literal["connected", "blocked", "missed", "unknown"] | None = None,
    hit_damage: int | None = None,
    damage_reduced: int | None = None,
    charge_received_attack: bool | None = None,
    charge_received_attack_power: int | None = None,
    received_skill_attack: bool | None = None,
    actor_energy_empty_after_use: bool | None = None,
    actor_energy_empty_at_turn_end: bool | None = None,
) -> Use:
    """仅采集本次使用前的数据。调用方须在原结算写入前调用，使用时不刷写会话。"""
    with db.no_autoflush:
        rows = BattleStateQueryService(db).load(battle_id)
        active = [e for e in rows.elves if e.is_active_elf and not e.is_defeated]
        actors = [e for e in active if e.side == side]
        opponents = [e for e in active if e.side != side]
        if len(actors) != 1 or len(opponents) > 1:
            raise ValueError("上场精灵不明确")
        actor = actors[0]
        battle = db.get(Battle, battle_id)
        if battle is None or battle.deleted_at is not None:
            raise ValueError("缺少有效对局")
        if event and (
            event.turn_number != battle.turn_number or event.actor_elf_id != actor.elf_id
        ):
            raise ValueError("非当前行动无法采集实时快照")
        timing = entry_timing(
            db,
            actor,
            battle.turn_number,
            order=event.action_order if event else None,
            created=event.created_at if event else None,
        )
        entry = timing.entry if timing else None
        entry_mana = {}
        history = None
        if used_slot is None:
            if not entry or not entry.entry_event_id or not entry.within():
                raise ValueError("缺少本回合有效入场事件")
            action_id = entry.entry_event_id
            from app.services.trait_service import team_history

            row = db.get(BattleEvent, action_id)
            if row:
                history = team_history(db, row, side)
            data = loads_json(row.payload_json, {}) if row else {}
            if isinstance(data, dict) and isinstance(data.get("entry_mana"), dict):
                entry_mana = data["entry_mana"]
            use_index = 1
        if action_id is None:
            raise ValueError("技能行动缺少编号")
        opponent = opponents[0] if opponents else None
        owned = [
            e
            for e in rows.effects
            if e.owner_scope == "elf" and e.owner_side == side and e.owner_elf_id == actor.elf_id
        ]
        ready = [e for e in owned if e.effect_id == "effect_charge_ready"]
        bypass = any(e.effect_id == "effect_next_charge_free" for e in owned)
        if ready and (len(ready) != 1 or not ready[0].source_skill_id or not ready[0].applied_turn):
            raise ValueError("蓄力来源或回合不明确，无法判断选招")
        charge = charge_context or ChargeContext(
            turn=battle.turn_number,
            ready_skill_id=ready[0].source_skill_id if ready else None,
            started_turn=ready[0].applied_turn if ready else None,
            bypass=bypass,
            outcome=release_outcome,
            received_attack=charge_received_attack,
            received_attack_power=charge_received_attack_power,
        )
        slots = sorted(
            (
                s
                for s in rows.skill_slots
                if s.side == side
                and s.elf_id == actor.elf_id
                and s.deleted_at is None
                and (0 <= s.slot_index <= 3 or s.slot_id == used_slot)
            ),
            key=lambda s: (s.slot_index, s.slot_id),
        )
        skills = {
            s.skill_id: s
            for s in db.scalars(
                select(SkillDefinition).where(
                    SkillDefinition.skill_id.in_([s.skill_id for s in slots]),
                    SkillDefinition.deleted_at.is_(None),
                )
            )
        }
        known = loads_json(actor.confirmed_skill_ids_json, [])
        if not isinstance(known, list):
            known = []
        captured = []
        element = None
        skill_name = None
        attack_skill = None
        rule_facts = None
        for slot in slots:
            skill = skills.get(slot.skill_id)
            if skill is None:
                raise ValueError(f"技能槽缺少有效技能定义 {slot.slot_id}")
            if slot.slot_id == used_slot:
                from app.services.charge_service import count_preparations, requirement

                branch = requirement(skill)
                if branch and branch.params.get("threshold"):
                    count = count_preparations(db, event or BattleEvent(
                        battle_id=battle_id, actor_side=side, actor_elf_id=actor.elf_id,
                        turn_number=battle.turn_number,
                    ))
                    rule_facts = dict(values=[dict(metric="battle_charge_count", value=count)])
                element = skill.element_type
                skill_name = skill.skill_name
                attack_skill = skill.battle_category in {"physical", "magic"}
            captured.append(
                Slot(
                    slot_id=slot.slot_id,
                    skill_id=slot.skill_id,
                    power=0
                    if skill.battle_category in ("defense", "status")
                    else slot.current_power
                    if slot.current_power is not None
                    else skill.base_power,
                    energy=slot.current_energy_cost
                    if slot.current_energy_cost is not None
                    else skill.base_energy_cost,
                    power_is_runtime=slot.current_power is not None,
                    energy_is_runtime=slot.current_energy_cost is not None,
                    confirmed=side == Side.SELF
                    or slot.skill_id in known
                    or (confirmed and slot.slot_id == used_slot),
                )
            )
        effects = sorted(rows.effects, key=lambda x: x.instance_id)
        form = db.get(ElfDefinition, actor.runtime_form_elf_id or actor.elf_id)
        types = loads_json(form.element_types_json, []) if form else []
        from app.services import formation_service, trait_service
        from app.services.battle_service import BattleService

        used = next((skills.get(s.skill_id) for s in slots if s.slot_id == used_slot), None)
        previous, incomplete = trait_service.previous_elements(db, battle)
        from app.services.passive_stat_service import entry_actions

        if event and used:
            from app.services.live_rule_service import match
            from app.services.situation_service import supplement_facts

            if (item := match(used)) and item[0] == "situation":
                condition = item[2].branches[0].params.get("condition")
                if condition:
                    kind = condition["kind"]
                    extra = supplement_facts(db, event, kind, actor, effects)
                    debuff_layers = extra.get("debuff_layers", debuff_layers)
                    opponent_switched = extra.get("opponent_switched", opponent_switched)
        conditions = ActionFacts(
            entry_actions=entry_actions(db, battle, actor, event),
            actor_skill_costs=BattleService(db)._confirmed_costs(battle, actor),
            defeated_allies=sum(
                e.side == side and e.is_defeated for e in rows.elves if e.deleted_at is None
            ),
            entry_skill_elements=formation_service.frozen_elements(db, actor, battle.turn_number),
            opponent_skill_elements=formation_service.elements(db, opponent),
            opponent_skill_costs=BattleService(db)._confirmed_costs(battle, opponent),
            previous_elements=None if incomplete else tuple(previous.values()),
            skill_category=used.battle_category if used else None,
            base_energy_cost=used.base_energy_cost if used else None,
            actor_cute_layers=sum(
                e.layers for e in owned if e.effect_id == "effect_cute_regression"
            ),
            actor_elements=tuple(types) if isinstance(types, list) and types else None,
            skill_name=skill_name,
            entry=entry,
            team_element_uses=history,
            actor_entry_mana=entry_mana.get(side),
            opponent_entry_mana=entry_mana.get("enemy" if side == "self" else "self"),
            attack_skill=attack_skill,
            burst_active=timing.burst_active if timing else None,
            actor_energy=actor.energy,
            actor_hp_percent=actor.current_hp_percent,
            opponent_hp_percent=opponent.current_hp_percent if opponent else None,
            opponent_switched=opponent_switched,
            order=order,
            previous_status=previous_status,
            previous_response=previous_response,
            debuff_layers=debuff_layers,
            external_cost_delta=external_cost_delta,
            received_skill_attack=received_skill_attack,
            actor_energy_empty_after_use=actor_energy_empty_after_use,
            actor_energy_empty_at_turn_end=actor_energy_empty_at_turn_end,
            opponent_form_id=(opponent.runtime_form_elf_id or opponent.elf_id)
            if opponent
            else None,
            weather=tuple(
                e.effect_id for e in effects if e.owner_scope == "field" and e.category == "weather"
            ),
            opponent_marks=tuple(
                ActiveEffect(effect_id=e.effect_id, layers=e.layers)
                for e in effects
                if e.owner_scope == "side"
                and e.category == "mark"
                and e.owner_side == opponent.side
            )
            if opponent
            else None,
            defeated_opponents=sum(
                e.side != side and e.is_defeated and not e.deleted_at for e in rows.elves
            ),
        )
        return Use(
            battle_id=battle_id,
            action_id=action_id,
            use_index=use_index,
            skill_completion=skill_completion,
            target_poison_immunity=target_poison_immunity,
            hit_index=hit_index,
            hit_count=hit_count,
            hit_result=hit_result,
            hit_damage=hit_damage,
            damage_reduced=damage_reduced,
            side=side,
            actor_id=actor.state_id,
            form_id=actor.leader_form_id or actor.runtime_form_elf_id or actor.elf_id,
            opponent_id=opponent.state_id if opponent else None,
            opponent_energy=opponent.energy if opponent else None,
            trigger="entry" if used_slot is None else "skill",
            charge=charge if used_slot is not None else None,
            rule_facts=rule_facts,
            response=response,
            conditions=conditions,
            slots=tuple(captured),
            used_slot=used_slot,
            used_slot_position=next((
                s.slot_index + 1 if side == Side.SELF and s.manual_override
                and 0 <= s.slot_index <= 3 else 0
                for s in slots if s.slot_id == used_slot
            ), None),
            confirmed=confirmed,
            element=element,
            dedications=snapshot_from_effects(effects, owner_side=side.value),
            history=capture_effect_history(
                db, actor, battle.turn_number, complete=effect_history_complete
            ),
            opponent_effects=tuple(
                ActiveEffect(effect_id=e.effect_id, layers=e.layers)
                for e in effects
                if e.owner_scope == "elf"
                and e.owner_side == opponent.side
                and e.owner_elf_id == opponent.elf_id
            )
            if opponent
            else None,
        )


def capture_current_entry(db: Session, *, battle_id: str, side: Side) -> Use:
    """入场提案用真实事件 ID 去重，首发两侧按各自持有者区分。"""
    return capture_current_use(
        db, battle_id=battle_id, side=side, action_id=None, used_slot=None, confirmed=True
    )


def freeze_skill_input(db: Session, event: BattleEvent, slot_id: str) -> dict:
    """扣能和状态变化前采集。资料缺失时保留原因，不能阻断手工记录。"""
    try:
        before = capture_current_use(
            db,
            battle_id=event.battle_id,
            side=Side(event.actor_side),
            action_id=event.event_id,
            used_slot=slot_id,
            confirmed=event.skill_confirmed,
            event=event,
        )
    except ValueError as exc:
        return {"unavailable": str(exc)}
    data = before.model_dump(mode="json", exclude_none=True)
    payload = loads_json(event.payload_json, {})
    raw_choices = payload.get("choices") if isinstance(payload, dict) else None
    if raw_choices is not None:
        try:
            data["choices"] = [ChoiceSelection.model_validate(item).model_dump(mode="json")
                              for item in raw_choices]
        except (TypeError, ValueError):
            return {"unavailable": "技能事件的 choices 无法冻结"}
    return data


def capture_event_use(db: Session, event: BattleEvent, program: Program | None = None) -> Use:
    """从已保存的技能事件构造只读规则预演输入。

    事件载荷是历史事实的唯一来源。缺少行动前冻结输入时明确拒绝完整预演，
    不借用当前技能槽、当前状态或最新静态数值解释历史。
    """
    if event.is_voided or event.deleted_at:
        raise ValueError("已作废或删除的技能事件不能参与预演")
    if event.event_type != BattleEventType.SKILL_USE.value:
        raise ValueError("只有 skill_use 事件可以构造技能预演输入")
    if event.actor_side not in {Side.SELF.value, Side.ENEMY.value} or not event.actor_elf_id:
        raise ValueError("技能事件缺少有效行动方或精灵")
    if not event.skill_id:
        raise ValueError("技能事件缺少技能 ID")
    payload = loads_json(event.payload_json, {})
    if not isinstance(payload, dict):
        payload = {}
    raw_choices = payload.get("choices")
    choices = None
    if raw_choices is not None:
        if not isinstance(raw_choices, list):
            raise ValueError("技能事件的 choices 必须是列表")
        try:
            choices = tuple(ChoiceSelection.model_validate(item) for item in raw_choices)
        except (TypeError, ValueError) as exc:
            raise ValueError("技能事件的 choices 格式无效") from exc
        if len({item.choice_id for item in choices}) != len(choices):
            raise ValueError("技能事件的 choices 不能重复同一选择分支")
    runtime = payload.get("skill_runtime")
    used_slot = runtime.get("slot_id") if isinstance(runtime, dict) else None
    runtime_charge = runtime.get("charge") if isinstance(runtime, dict) else None
    if not isinstance(used_slot, str) or not used_slot:
        frozen = runtime.get("rule_input") if isinstance(runtime, dict) else None
        used_slot = frozen.get("used_slot") if isinstance(frozen, dict) else None
    if not isinstance(used_slot, str) or not used_slot:
        raise ValueError("技能事件缺少已保存的运行时技能槽，不能使用当前技能槽补全")
    completion = payload.get("skill_completion")
    if completion not in _SKILL_COMPLETIONS:
        completion = None
    release_outcome = payload.get("charge_release_outcome")
    if release_outcome not in {"success", "interrupted", "defeated"}:
        release_outcome = None
    poison_immunity = payload.get("target_poison_immunity")
    if not isinstance(poison_immunity, bool):
        poison_immunity = None
    hit_count = payload.get("hit_count")
    if not isinstance(hit_count, int) or hit_count < 1:
        hit_count = None
    hit_index = payload.get("hit_index")
    if not isinstance(hit_index, int) or hit_index < 1:
        hit_index = None
    hit_result = payload.get("hit_result")
    if hit_result not in {"connected", "blocked", "missed", "unknown"}:
        hit_result = None
    hit_damage = payload.get("hit_damage")
    if not isinstance(hit_damage, int) or isinstance(hit_damage, bool) or hit_damage < 0:
        hit_damage = None
    damage_reduced = payload.get("damage_reduced")
    if (
        not isinstance(damage_reduced, int)
        or isinstance(damage_reduced, bool)
        or damage_reduced < 0
    ):
        damage_reduced = None
    if hit_index is not None and (hit_count is None or hit_index > hit_count):
        raise ValueError("技能事件的连击段事实不完整或超出总段数")
    if hit_result is not None and hit_index is None:
        raise ValueError("技能事件的命中结果缺少当前段")
    received_skill_attack = payload.get("received_skill_attack")
    if not isinstance(received_skill_attack, bool):
        received_skill_attack = None
    actor_energy_empty_after_use = payload.get("actor_energy_empty_after_use")
    if not isinstance(actor_energy_empty_after_use, bool):
        actor_energy_empty_after_use = None
    actor_energy_empty_at_turn_end = payload.get("actor_energy_empty_at_turn_end")
    if not isinstance(actor_energy_empty_at_turn_end, bool):
        actor_energy_empty_at_turn_end = None
    charge_received_attack = payload.get("charge_received_attack")
    if not isinstance(charge_received_attack, bool):
        charge_received_attack = None
    charge_received_attack_power = payload.get("charge_received_attack_power")
    if (
        not isinstance(charge_received_attack_power, int)
        or isinstance(charge_received_attack_power, bool)
        or charge_received_attack_power < 0
    ):
        charge_received_attack_power = None
    charge_context = None
    if isinstance(runtime_charge, dict):
        phase = runtime_charge.get("phase")
        charged_skill_id = runtime_charge.get("charged_skill_id")
        # 释放事件会在保存快照前移除蓄力准备状态。使用事件载荷中冻结的运行时结果，
        # 避免之后重放时从当前状态误判成普通使用。蓄力规则固定为次回合释放。
        if phase == "charge_released" and isinstance(charged_skill_id, str):
            charge_context = ChargeContext(
                turn=event.turn_number,
                ready_skill_id=charged_skill_id,
                started_turn=event.turn_number - 1,
                outcome=release_outcome,
                received_attack=charge_received_attack,
                received_attack_power=charge_received_attack_power,
            )
        elif phase in {"charge_started", "charge_bypassed"}:
            charge_context = ChargeContext(
                turn=event.turn_number,
                bypass=phase == "charge_bypassed",
                outcome=release_outcome,
                received_attack=charge_received_attack,
                received_attack_power=charge_received_attack_power,
            )
        if runtime_charge.get("context") and not runtime_charge.get("cancelled_skill_id"):
            charge_context = ChargeContext.model_validate(runtime_charge["context"])
    if completion == "completed" and hit_index is not None and hit_index != hit_count:
        raise ValueError("整招完成只能标记在最后一段")
    frozen = runtime.get("rule_input") if isinstance(runtime, dict) else None
    if isinstance(frozen, dict):
        if "unavailable" in frozen:
            raise ValueError("缺少行动前快照：" + str(frozen["unavailable"]))
        before = Use.model_validate(frozen)
        if (
            before.action_id != event.event_id
            or before.battle_id != event.battle_id
            or before.side != event.actor_side
            or before.used_slot != used_slot
            or not any(
                s.slot_id == used_slot and s.skill_id == event.skill_id for s in before.slots
            )
        ):
            raise ValueError("冻结输入与原技能事件不符")
        data = before.model_dump()
        data.update(
            skill_completion=completion,
            target_poison_immunity=poison_immunity,
            hit_index=hit_index,
            # 工作台整招预填总段数不代表逐段命中。逐段字段必须成对出现。
            hit_count=hit_count if hit_index is not None else None,
            hit_result=hit_result,
            hit_damage=hit_damage,
            damage_reduced=damage_reduced,
        )
        if charge_context:
            data["charge"] = charge_context
        elif data["charge"]:
            data["charge"].update(
                outcome=release_outcome,
                received_attack=charge_received_attack,
                received_attack_power=charge_received_attack_power,
            )
        if data["conditions"]:
            data["conditions"].update(
                received_skill_attack=received_skill_attack,
                actor_energy_empty_after_use=(
                    data["conditions"].get("actor_energy_empty_after_use")
                    if (runtime.get("live_rule") or {}).get("group") == "condition_followup"
                    else actor_energy_empty_after_use
                ),
                actor_energy_empty_at_turn_end=actor_energy_empty_at_turn_end,
            )
        if choices is not None:
            data["choices"] = choices
        use = Use.model_validate(data)
        inheritance = runtime.get("burst_inheritance")
        if program and isinstance(inheritance, dict):
            if (completion is None and payload.get("completed_use")
                    and ("thunder_effect_keys" in inheritance or "step" in inheritance
                         or payload.get("dedication_results"))):
                # 仅在正式事件已明确记下成功使用时补足继承的整招完成事实。
                use = use.model_copy(update={"skill_completion": "completed"})
            return bind_recorded_inheritance(program, use, inheritance)
        return use

    raise ValueError("旧事件缺少行动前冻结输入，无法完整预演；请保留原记录并补充人工事实")


def record_saved_skill_event_preview(
    db: Session,
    event: BattleEvent,
    program: Program,
    applied: frozenset[str] = frozenset(),
) -> tuple[Plan, PreviewRecord]:
    """把已保存的技能事件接入只读规则预演和可重放记录。

    事件事实先通过 ``capture_event_use`` 冻结，再交给规则计划器。该入口不写入
    事件、状态或资源，也不会用当前页面状态替换历史载荷中的整招事实。
    """
    if event.is_voided:
        raise ValueError("已作废的技能事件不能进入规则预演")
    use = capture_event_use(db, event, program)
    return record_preview(program, use, applied)
