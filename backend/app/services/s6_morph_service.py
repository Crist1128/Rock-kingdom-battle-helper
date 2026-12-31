"""按技能槽记录临时换招。换位或换下不恢复，实际使用临时技能才恢复。"""

from sqlalchemy import select

from app.battle_engine.s6_catalog import reviewed
from app.core.element_aliases import element_type_matches
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.services.s6_choices import selection
from app.utils.json import dumps_json, loads_json

BEAM = "rocom_skill_836d73f741"


def reports(event):
    data = loads_json(event.payload_json, {})
    if not isinstance(data, dict) or event.event_type not in (
        "skill_use",
        "damage",
        "combo_damage",
    ):
        return []
    return [
        row
        for key in ("effect_operation_results", "post_damage_effect_operation_results")
        for row in data.get(key) or []
        if isinstance(row, dict)
        and row.get("operation") == "temporary_skill"
        and row.get("status") == "executed"
    ]


def active(db, slot):
    for event in db.scalars(
        select(BattleEvent)
        .where(
            BattleEvent.battle_id == slot.battle_id,
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
            BattleEvent.event_type.in_(("skill_use", "damage", "combo_damage")),
            BattleEvent.payload_json.contains("temporary_skill"),
        )
        .order_by(BattleEvent.created_at.desc())
    ):
        for row in reversed(reports(event)):
            if row["slot_id"] == slot.slot_id:
                if row["phase"] == "replace" and row["after"]["skill_id"] == slot.skill_id:
                    return row
                return None
    return None


def save(slot):
    return {
        key: getattr(slot, key)
        for key in (
            "skill_id",
            "current_power",
            "current_energy_cost",
            "cooldown_remaining",
            "active_effect_instance_ids_json",
            "manual_override",
        )
    }


def replay(slot, actor, row, reverse=False):
    if (
        not actor
        or not slot
        or slot.deleted_at
        or (slot.side, slot.elf_id) != (row["side"], row["elf_id"])
    ):
        return
    before, after = (row["after"], row["before"]) if reverse else (row["before"], row["after"])
    if slot.skill_id != before["skill_id"]:
        return
    for key in save(slot):
        setattr(slot, key, after[key])
    for key in ("skill_ids_json", "confirmed_skill_ids_json"):
        values = loads_json(getattr(actor, key), []) or []
        if before["skill_id"] in values:
            setattr(
                actor,
                key,
                dumps_json([after["skill_id"] if v == before["skill_id"] else v for v in values]),
            )


def record(slot, actor, after, phase):
    row = dict(
        operation="temporary_skill",
        status="executed",
        phase=phase,
        side=slot.side,
        elf_id=slot.elf_id,
        slot_id=slot.slot_id,
        before=save(slot),
        after=after,
    )
    replay(slot, actor, row)
    return [row]


def replace(service, event, actor, original_id, new_id, fire=False):
    db = service.db
    original = db.get(SkillDefinition, original_id) if original_id else None
    new = db.get(SkillDefinition, new_id) if new_id else None
    if (
        not new
        or new.deleted_at
        or not original
        or original.deleted_at
        or new_id == original_id
        or new.battle_category not in ("physical", "magic")
        or new_id.startswith("core_")
        or (fire and not element_type_matches("fire", new.element_type))
        or (
            not fire
            and (
                original.battle_category not in ("physical", "magic")
                or new.skill_name != "透射"
                or original_id.startswith("core_")
            )
        )
    ):
        return [dict(status="unknown", reason="请确认原技能和实际换出的攻击技能")]
    slots = list(
        db.scalars(
            select(BattleSkillSlot).where(
                BattleSkillSlot.battle_id == event.battle_id,
                BattleSkillSlot.side == actor.side,
                BattleSkillSlot.elf_id == actor.elf_id,
                BattleSkillSlot.deleted_at.is_(None),
                BattleSkillSlot.skill_id.in_([original_id, new_id]),
            )
        )
    )
    if len(slots) > 1 or (slots and slots[0].skill_id != original_id):
        return [dict(status="unknown", reason="存在同名技能，需确认实际替换槽位")]
    source = BattleEvent(
        battle_id=event.battle_id,
        actor_side=actor.side,
        actor_elf_id=actor.elf_id,
        skill_confirmed=True,
    )
    slot, _ = service._ensure_runtime_skill_slot(source, original)
    if not slot or active(db, slot):
        return [dict(status="unknown", reason="该槽已临时替换或无法定位")]
    return record(
        slot,
        actor,
        dict(
            skill_id=new_id,
            current_power=None,
            current_energy_cost=None,
            cooldown_remaining=None,
            active_effect_instance_ids_json="[]",
            manual_override=False,
        ),
        "replace",
    )


def open_responded_slot(db, event, defense_id):
    """玻璃珠先指定原招时，在同一事务中按换招前的槽位结算该次受击。"""
    if not defense_id or not event.skill_id or not event.skill_confirmed:
        return None
    defense = db.get(BattleEvent, defense_id)
    if (
        not defense
        or defense.is_voided
        or defense.deleted_at
        or defense.battle_id != event.battle_id
        or defense.turn_number != event.turn_number
        or (defense.actor_side, defense.actor_elf_id) != (event.target_side, event.target_elf_id)
    ):
        return None
    for row in reports(defense):
        if (
            row["phase"] != "replace"
            or row["after"]["skill_id"] != BEAM
            or row["before"]["skill_id"] != event.skill_id
            or (row["side"], row["elf_id"]) != (event.actor_side, event.actor_elf_id)
        ):
            continue
        slot = db.get(BattleSkillSlot, row["slot_id"])
        if (
            not slot
            or slot.deleted_at
            or slot.battle_id != event.battle_id
            or active(db, slot) != row
        ):
            continue
        actor = db.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.elf_id == event.actor_elf_id,
                BattleElfState.deleted_at.is_(None),
            )
        )
        if actor:
            replay(slot, actor, row, reverse=True)
            db.flush()
            return slot, actor, row
    return None


def close_responded_slot(opened):
    """有永久成长时另外冻结恢复值，不改写先前的防御事件。"""
    slot, actor, row = opened
    if slot.skill_id != row["before"]["skill_id"]:
        return []
    if save(slot) != row["before"]:
        return record(slot, actor, row["after"], "replace")
    replay(slot, actor, row)
    return []


def complete(service, event, actor, skill, runtime, payload):
    slot_id = runtime.get("slot_id")
    slot = service.db.get(BattleSkillSlot, slot_id) if slot_id else None
    if not slot or slot.skill_id != skill.skill_id:
        return []
    if row := active(service.db, slot):
        return record(slot, actor, row["before"], "restore")
    if reviewed(skill) == "焚尽":
        return replace(
            service, event, actor, skill.skill_id, selection(payload, "morph_fire"), True
        )
    if reviewed(skill) == "玻璃珠" and (payload.get("condition_flags") or {}).get(
        "response_attack_success"
    ):
        target = service.db.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side != actor.side,
                BattleElfState.is_active_elf.is_(True),
                BattleElfState.deleted_at.is_(None),
            )
        )
        if target:
            return replace(service, event, target, payload.get("responded_skill_id"), BEAM)
    return []
