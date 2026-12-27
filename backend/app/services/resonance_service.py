"""共鸣选择冻结在对局。普通愿力只借用出招通道，首领特性与当前形态分离。"""

from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.trait_growth import leader_wish
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.modifier_resolver import ModifierResolver
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import ELEMENT_ALIASES
from app.core.enums import BattleEventType
from app.core.evolution import EVOLUTION_SOURCE
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.estimate import EnemyPanelEstimate
from app.models.event import BattleEvent
from app.models.static import (
    EffectDefinition,
    ElfDefinition,
    ElfEvolutionChain,
    ElfEvolutionStage,
    SkillDefinition,
)
from app.schemas.battle import RuntimeFormChangeInput
from app.schemas.resonance import ResonanceInput
from app.services.entry_service import current_ability
from app.services.return_service import active_states
from app.utils.json import dumps_json, loads_json

if TYPE_CHECKING:
    from app.services.battle_service import BattleService

LIMITS = {"wish": 2, "leader": 1, "heal": 1}
PHOTO = "effect_photosynthesis"
TEAM = "core_wish_team_"
SLOT = "core_wish_slot_"


def wish_id(element: str | None, prefix: str = TEAM) -> str | None:
    return prefix + ELEMENT_ALIASES[element] if element in ELEMENT_ALIASES else None


def ensure_wish(db: Session, element: str, prefix: str = TEAM) -> str:
    """只创建已确认血脉或已触发首槽对应的内部招式，静态定义不存精灵的动态攻类。"""
    key = wish_id(element, prefix)
    if not key:
        raise ValueError("愿力冲击需要明确的系别血脉")
    if not db.get(SkillDefinition, key):
        db.add(
            SkillDefinition(
                skill_id=key,
                skill_name=element + "系愿力冲击",
                element_type=element,
                skill_category="physical",
                base_power=80,
                base_energy_cost=2,
                data_source="core_resonance",
                raw_description="按当前双攻较高项攻击，同值物攻。应对状态时倍率为 2.5。",
                damage_rule_json=dumps_json(
                    {
                        "response_rule": {
                            "target": "status",
                            "condition": "response_status_success",
                            "success_multiplier": "2.5",
                        }
                    }
                ),
            )
        )
        db.flush()
    return key


def wish_category(
    service: "BattleService",
    actor: BattleElfState,
    effects: list[dict],
    panel=None,
) -> str:
    """只比较攻击方的两项有效攻击，不把目标防御、克制倍数混入选类。"""
    if panel is None:
        estimate = (
            service.db.scalar(
                select(EnemyPanelEstimate).where(
                    EnemyPanelEstimate.battle_id == actor.battle_id,
                    EnemyPanelEstimate.elf_id == actor.elf_id,
                    EnemyPanelEstimate.deleted_at.is_(None),
                )
            )
            if actor.side == "enemy"
            else None
        )
        panel, _ = service._effective_panel_stats_for_state(actor, estimate)
    if panel is None:
        raise ValueError("请先补全当前精灵的攻击面板")
    from app.battle_engine.entry import entry_attack_bonus
    from app.services.entry_service import entry_timing

    timing = entry_timing(service.db, actor, service.require_battle(actor.battle_id).turn_number)
    boost = (
        entry_attack_bonus(timing.ability.get("description"))
        if (timing and timing.entry.within())
        else None
    )
    values = {}
    for kind in ("physical", "magic"):
        stat = kind + "_attack"
        ctx = DamageFormulaContext(
            battle_id=actor.battle_id,
            attacker_elf_id=actor.elf_id,
            attacker_side=actor.side,
            skill_category=kind,
            snapshot_payload=[
                e
                for e in effects
                if e.get("owner_side") == actor.side
                and e.get("owner_elf_id") in (None, actor.elf_id)
            ],
            entry_attack_percent=boost[1] if boost and boost[0] == stat else 0,
        )
        from app.services.passive_stat_service import capture

        contribution = capture(
            service.db, service.require_battle(actor.battle_id), actor, effects, role="attacker",
        )
        ctx.rule_resolution_details["conditional_trait_stats"] = (
            [contribution] if contribution else []
        )
        ModifierResolver(service.db).resolve_formula_modifiers(ctx, {})
        values[kind] = getattr(panel, stat) * ctx.stat_stage_multiplier
    return "magic" if values["magic"] > values["physical"] else "physical"


def replace_first(db: Session, actor: BattleElfState, event: BattleEvent) -> dict | None:
    """只在确认首领化的同一事务中执行，先归档旧槽，再写形态事件快照。"""
    element = leader_wish(current_ability(db, actor).get("description") or "")
    if not element:
        return None
    key = ensure_wish(db, element, SLOT)
    slots = list(db.scalars(select(BattleSkillSlot).where(
        BattleSkillSlot.battle_id == actor.battle_id,
        BattleSkillSlot.side == actor.side,
        BattleSkillSlot.elf_id == actor.elf_id,
        BattleSkillSlot.deleted_at.is_(None),
    )))
    if any(s.skill_id == key for s in slots):
        return dict(status="skipped", reason="已获得愿力冲击")
    slot = next((s for s in slots if s.slot_index == 0), None)
    previous = moved = None
    original_lists = {
        name: loads_json(getattr(actor, name), []) or []
        for name in ("skill_ids_json", "confirmed_skill_ids_json")
    }
    if slot and (slot.skill_id == DEFAULT_COMMON_SKILL_ID or actor.side == "enemy"):
        # 敌方按发现顺序补槽，不能以此认定第一条观测就是原首槽。
        moved = slot.slot_id
        slot.slot_index = max(s.slot_index for s in slots) + 1
        slot = None
    if not slot:
        slot = BattleSkillSlot(
            slot_id="battle_skill_slot_" + uuid4().hex,
            battle_id=actor.battle_id,
            side=actor.side,
            elf_id=actor.elf_id,
            slot_index=0,
            skill_id=key,
        )
        db.add(slot)
    else:
        previous = dict(
            skill_id=slot.skill_id,
            power=slot.current_power,
            cost=slot.current_energy_cost,
            cooldown=slot.cooldown_remaining,
            slot_id=slot.slot_id, manual_override=slot.manual_override,
            effects=loads_json(slot.active_effect_instance_ids_json, []),
        )
        from app.services.effect_operation_executor import EffectOperationExecutor

        for instance in db.scalars(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == actor.battle_id,
            BattleEffectInstance.owner_skill_slot_id == slot.slot_id,
            BattleEffectInstance.is_active.is_(True),
        )):
            instance.is_active = False
            instance.last_updated_turn = event.turn_number
            layers = instance.layers
            instance.layers = 0
            EffectOperationExecutor(db)._create_effect_change_event(
                battle_event=event, definition=db.get(EffectDefinition, instance.effect_id),
                instance=instance, change_type="clear", layers_before=layers,
                condition_branch=None, reason="leader_wish_replace",
            )
        # 槽位标识同时关联技能专属强化，换招给新标识，保留旧状态供追溯。
        slot.slot_id = "battle_skill_slot_" + uuid4().hex
        slot.skill_id = key
        slot.current_energy_cost = slot.current_power = slot.cooldown_remaining = None
        slot.active_effect_instance_ids_json = "[]"
        slot.manual_override = False
    for field, old in original_lists.items():
        replaced = previous["skill_id"] if previous else None
        setattr(actor, field, dumps_json([key, *(i for i in old if i not in (key, replaced))]))
    db.flush()
    return dict(
        status="executed",
        operation="replace_first",
        previous=previous,
        moved_slot_id=moved,
        original_lists=original_lists,
        skill_id=key,
        slot_id=slot.slot_id,
        effect_name=element + "系愿力冲击",
    )


def options(db: Session, actor: BattleElfState) -> list[dict]:
    """只接受当前数据源明确关联的第四阶段分支。"""
    rows = db.execute(
        select(ElfDefinition.elf_id, ElfDefinition.elf_name, ElfDefinition.forms_json)
        .join(ElfEvolutionStage, ElfDefinition.elf_id == ElfEvolutionStage.elf_id)
        .join(ElfEvolutionChain, ElfEvolutionStage.chain_id == ElfEvolutionChain.chain_id)
        .where(
            ElfEvolutionChain.source == EVOLUTION_SOURCE,
            ElfEvolutionChain.deleted_at.is_(None),
            ElfEvolutionStage.evolves_from_elf_id == actor.elf_id,
            ElfEvolutionStage.stage_index == 4,
            ElfDefinition.deleted_at.is_(None),
        )
        .distinct()
        .order_by(ElfDefinition.elf_id)
    )
    result = []
    for key, name, raw in rows:
        option = dict(elf_id=key, name=name)
        data = loads_json(raw, {})
        ability = data.get("ability") if isinstance(data, dict) else None
        if isinstance(ability, dict) and (element := leader_wish(str(ability.get("description")))):
            option["first_skill"] = element + "系愿力冲击"
        result.append(option)
    return result


def used(db: Session, battle: Battle, side: str, magic: str, *, exclude=None) -> int:
    """只认有效来源事件，普通愿力的补录、后续段和迪莫首槽不占队伍次数。"""
    stmt = select(BattleEvent).where(
        BattleEvent.battle_id == battle.battle_id,
        BattleEvent.actor_side == side,
        BattleEvent.deleted_at.is_(None),
        BattleEvent.is_voided.is_(False),
        BattleEvent.turn_number <= battle.turn_number,
        BattleEvent.event_id != exclude,
    )
    if magic == "wish":
        stmt = stmt.where(
            BattleEvent.skill_id.startswith(TEAM),
            BattleEvent.skill_confirmed.is_(True),
            BattleEvent.event_type.in_(("skill_use", "damage", "combo_damage")),
        )
        return sum(
            data.get("action_event_id") in (None, row.event_id)
            and isinstance(runtime := data.get("skill_runtime"), dict)
            and runtime.get("status") == "resolved"
            and runtime.get("skill_id") == row.skill_id
            for row in db.scalars(stmt)
            if isinstance(data := loads_json(row.payload_json, {}), dict)
        )
    if magic == "leader":
        return int(
            bool(
                db.scalar(
                    select(BattleElfState.state_id).where(
                        BattleElfState.battle_id == battle.battle_id,
                        BattleElfState.side == side,
                        BattleElfState.leader_form_id.is_not(None),
                    )
                )
            )
        )
    return sum(
        data.get("resonance_used") == "heal"
        for row in db.scalars(stmt.where(BattleEvent.event_type == "effect_trigger"))
        if isinstance(data := loads_json(row.payload_json, {}), dict)
    )


def describe(db: Session, battle: Battle, active: dict, effects: list) -> dict:
    result = {}
    for side in ("self", "enemy"):
        actor = active.get(side)
        magic = getattr(battle, side + "_resonance")
        left = max(0, LIMITS[magic] - used(db, battle, side, magic)) if magic else None
        item = dict(magic=magic, remaining=left)
        if actor:
            item["bloodline"] = actor.bloodline
            if magic == "leader" and left:
                item["forms"] = options(db, actor)
            if actor.leader_form_id:
                item["ability"] = current_ability(db, actor).get("name")
            if magic == "heal":
                item["ticks"] = sum(
                    e.layers
                    for e in effects
                    if e.owner_side == side
                    and e.owner_elf_id == actor.elf_id
                    and e.effect_id == PHOTO
                )
        result[side] = item
    return result


def check_action(db: Session, battle: Battle, event: BattleEvent) -> None:
    """普通愿力占本方一次行动。只检查独立出招，后续段和关联补录不会进入这里。"""
    if not event.skill_confirmed or getattr(battle, event.actor_side + "_resonance") != "wish":
        return
    is_wish = event.skill_id.startswith(TEAM)
    actions = select(BattleEvent).where(
        BattleEvent.battle_id == event.battle_id, BattleEvent.turn_number == event.turn_number,
        BattleEvent.actor_side == event.actor_side, BattleEvent.skill_confirmed.is_(True),
        BattleEvent.event_type.in_(("skill_use", "damage", "combo_damage")),
        BattleEvent.event_id != event.event_id, BattleEvent.deleted_at.is_(None),
        BattleEvent.is_voided.is_(False),
    )
    if not is_wish:
        actions = actions.where(BattleEvent.skill_id.startswith(TEAM))
    for row in db.scalars(actions):
        data = loads_json(row.payload_json, {})
        if not isinstance(data, dict) or data.get("action_event_id") not in (None, row.event_id):
            continue
        runtime = data.get("skill_runtime")
        if isinstance(runtime, dict) and runtime.get("status") == "resolved":
            raise ValueError("愿力冲击占用本回合行动，已有出招记录，请关联补录或纠正原事件")


def check_wish(db: Session, battle: Battle, event: BattleEvent) -> None:
    key = event.skill_id or ""
    if not key.startswith((TEAM, SLOT)):
        return
    actor = active_states(db, battle).get(event.actor_side)
    if (
        not actor
        or actor.elf_id != event.actor_elf_id
        or not event.skill_confirmed
        or event.turn_number != battle.turn_number
        or battle.phase != "battle"
    ):
        raise ValueError("愿力冲击只能由当前场上精灵确认使用")
    if key.startswith(SLOT):
        if not db.scalar(
            select(BattleSkillSlot.slot_id).where(
                BattleSkillSlot.battle_id == battle.battle_id,
                BattleSkillSlot.side == actor.side,
                BattleSkillSlot.elf_id == actor.elf_id,
                BattleSkillSlot.skill_id == key,
                BattleSkillSlot.deleted_at.is_(None),
            )
        ):
            raise ValueError("该精灵尚未获得首槽愿力冲击")
        return
    if getattr(battle, actor.side + "_resonance") != "wish" or wish_id(actor.bloodline) != key:
        raise ValueError("本队共鸣或当前血脉与愿力冲击不符")
    if used(db, battle, actor.side, "wish", exclude=event.event_id) >= LIMITS["wish"]:
        raise ValueError("本方愿力冲击两次已用完")


def heal(db: Session, event: BattleEvent, actor: BattleElfState) -> dict:
    """己方精确生命与敌方百分比观测各自保持原有精度。"""
    from app.services.effect_operation_executor import EffectOperationExecutor

    executor = EffectOperationExecutor(db)
    maximum = executor._max_hp(actor)
    if actor.current_hp_value is not None and maximum:
        return executor.execute_operations_for_event(
            event,
            [
                dict(
                    op_type="resource_change",
                    resource_type="hp",
                    change_type="heal",
                    value_type="value",
                    value=maximum * 15 // 100,
                    target="actor_side",
                )
            ],
        )[0]
    before = actor.current_hp_percent
    if before is None:
        raise ValueError("请先录入当前生命百分比")
    actor.current_hp_percent = min(100, before + 15)
    executor._add_resource_event_for_state(
        battle_event=event,
        state=actor,
        resource_type="hp",
        change_type="heal",
        value=0.15,
        value_type="percent",
        before_value=before,
        after_value=actor.current_hp_percent,
    )
    return dict(status="executed", percent_before=before, percent_after=actor.current_hp_percent)


def activate(service: "BattleService", battle_id: str, data: ResonanceInput):
    """补录选择不消耗次数。非行动魔法立刻生效，普通愿力只由技能事件扣次数。"""
    db = service.db
    battle = service.require_battle(battle_id)
    actor = active_states(db, battle).get(data.side)
    if (
        battle.phase != "battle"
        or battle.turn_number != data.turn_number
        or not actor
        or actor.elf_id != data.elf_id
    ):
        raise ValueError("当前回合或上场精灵已变化，请刷新")
    attr = data.side + "_resonance"
    if getattr(battle, attr) not in (None, data.magic):
        raise ValueError("本队已确定其他共鸣魔法")
    if used(db, battle, data.side, data.magic) >= LIMITS[data.magic]:
        raise ValueError("本队共鸣次数已用完")
    if actor.bloodline and data.bloodline and actor.bloodline != data.bloodline:
        raise ValueError("该精灵已经确认其他血脉")
    first_choice = getattr(battle, attr) is None
    actor.bloodline = data.bloodline or actor.bloodline
    setattr(battle, attr, data.magic)
    if data.magic == "wish":
        # 局内补录整队共鸣时，场下已经确认血脉的成员也需要对应的虚拟招式。
        lines = {actor.bloodline}
        if first_choice:
            lines.update(db.scalars(select(BattleElfState.bloodline).where(
                BattleElfState.battle_id == battle_id, BattleElfState.side == data.side,
                BattleElfState.deleted_at.is_(None),
            )))
        for line in lines:
            if line and wish_id(line):
                ensure_wish(db, line)
    if data.activate and data.magic == "leader":
        if actor.bloodline != "首领" or actor.runtime_form_elf_id:
            raise ValueError("仅原形态且已确认首领血脉的精灵可以首领化")
        if data.form_id not in {o["elf_id"] for o in options(db, actor)}:
            raise ValueError("请选择当前精灵对应的首领形态")
        actor.leader_form_id = data.form_id
        payload = service.apply_form(actor, RuntimeFormChangeInput(
            effective_elf_id=data.form_id, reason="leader_resonance",
        ))
        return service._record_panel_change(
            battle, actor, BattleEventType.RUNTIME_FORM_CHANGE, payload, "进化之力 · 首领化",
            leader_activation=True,
        )
    if data.activate and data.magic != "heal":
        raise ValueError("愿力冲击请作为攻击行动录入")
    info = dict(magic=data.magic, bloodline=actor.bloodline)
    event = BattleEvent(
        event_id="event_" + uuid4().hex,
        battle_id=battle_id,
        turn_number=battle.turn_number,
        actor_side=data.side,
        actor_elf_id=actor.elf_id,
        target_side=data.side,
        target_elf_id=actor.elf_id,
        event_type="effect_trigger",
        source="manual_input",
        payload_json=dumps_json(info),
        notes="光合治愈" if data.activate else "确认共鸣配置",
    )
    db.add(event)
    db.flush()
    if data.activate:
        from app.services.effect_operation_executor import EffectOperationExecutor

        if not db.get(EffectDefinition, PHOTO):
            db.add(
                EffectDefinition(
                    effect_id=PHOTO,
                    effect_name="光合治愈",
                    category="resource_modifier",
                    polarity="positive",
                    owner_scope="elf",
                    target_scope="single_elf",
                    attach_target_type="elf",
                    display_group="resource_modifier",
                    stack_rule="replace",
                    clear_on_switch=True,
                    max_layers=3,
                )
            )
            db.flush()
        info["resonance_used"] = "heal"
        info["heal"] = heal(db, event, actor)
        info["effect"] = EffectOperationExecutor(db).execute_operations_for_event(
            event,
            [
                dict(op_type="apply_effect", effect_id=PHOTO, target="actor_side", layers=3),
            ],
        )[0]
        if info["effect"]["status"] != "executed":
            raise ValueError("未能建立光合治愈状态")
    from app.services.snapshot_service import SnapshotService

    event.payload_json = dumps_json(info)
    event.snapshot_id = (
        SnapshotService(db)
        .create_effect_snapshot(
            battle_id,
            battle.turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        .snapshot_id
    )
    db.commit()
    return service.get_state(battle)


def tick(
    db: Session, battle: Battle, instance: BattleEffectInstance, actor: BattleElfState, turn: int
) -> dict:
    """回合末按状态顺序执行，每次只消耗一次，最多三次。"""
    from app.services.effect_operation_executor import EffectOperationExecutor
    from app.services.snapshot_service import SnapshotService

    event = BattleEvent(
        event_id="event_" + uuid4().hex,
        battle_id=battle.battle_id,
        turn_number=turn,
        actor_side=actor.side,
        actor_elf_id=actor.elf_id,
        target_side=actor.side,
        target_elf_id=actor.elf_id,
        event_type="heal",
        source="system_calculated",
        notes="光合治愈 · 回合末",
    )
    db.add(event)
    db.flush()
    result = heal(db, event, actor)
    before = instance.layers
    instance.layers -= 1
    instance.is_active = instance.layers > 0
    instance.last_updated_turn = turn
    EffectOperationExecutor(db)._create_effect_change_event(
        battle_event=event,
        definition=db.get(EffectDefinition, PHOTO),
        instance=instance,
        change_type="settlement_layer_change",
        layers_before=before,
        condition_branch=None,
        reason="photosynthesis_tick",
    )
    summary = dict(
        result,
        photosynthesis_source=instance.source_event_id,
        effect_id=PHOTO,
        effect_name="光合治愈",
        layers_before=before,
        layers_after=instance.layers,
        battle_event_id=event.event_id,
    )
    summary["status"] = "settled"
    event.payload_json = dumps_json(summary)
    event.snapshot_id = (
        SnapshotService(db)
        .create_effect_snapshot(
            battle.battle_id,
            turn,
            source_event_id=event.event_id,
            commit=False,
        )
        .snapshot_id
    )
    return summary
