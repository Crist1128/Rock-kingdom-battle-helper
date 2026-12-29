"""返场计划按行动时的精灵、技能、特性及应对结果冻结，回合末只消费有效事件。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import element_type_matches
from app.core.enums import BattleEventType, EventSource
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.services.entry_service import current_ability, precedes, valid_return_sources
from app.utils.json import loads_json

FORCE_RETURN = "造成魔伤，应对状态：回合结束时使敌方精灵返场。"
OVERLOAD = "回合结束自己返场，下回合所选技能使用次数+1。"
REBOOT = "本回合和下个回合的结束时，自己返场。"
FOCUS = "减伤80%，应对攻击：自己回合结束返场。"
STEP = (
    "自己回合结束时返场，携带的攻击技能下回合获得1个已触发过的迸发效果，"
    "应对防御：改为获得所有触发过的迸发效果。"
)
ENCORE = "使用光系技能后，回合结束时自己返场。"


def active_states(db: Session, battle: Battle) -> dict[str, BattleElfState]:
    return {
        row.side: row
        for row in db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle.battle_id,
                BattleElfState.is_active_elf.is_(True),
                BattleElfState.is_defeated.is_(False),
                BattleElfState.deleted_at.is_(None),
            )
        )
        if row.elf_id
        == (battle.self_active_elf_id if row.side == "self" else battle.enemy_active_elf_id)
        and row.current_hp_percent != 0
    }


def successful(event: BattleEvent, payload: dict, runtime: dict) -> bool:
    """沿用手动使用事件的默认完成语义，明确未知、中断或尚未完成的段不结算。"""
    charge = runtime.get("charge") or {}
    return (
        event.skill_confirmed
        and not event.is_voided
        and not event.deleted_at
        and payload.get("skill_completion") in (None, "completed")
        and payload.get("charge_release_outcome") not in ("interrupted", "defeated")
        and charge.get("phase") not in (
            "charge_started", "blocked_different_skill_charged", "charge_source_unknown",
        )
        and (not payload.get("hit_index") or payload["hit_index"] == payload.get("hit_count"))
    )


def plan_return(db: Session, event: BattleEvent, skill: SkillDefinition, payload: dict) -> dict:
    battle = db.get(Battle, event.battle_id)
    if not battle or battle.turn_number != event.turn_number:
        return {}
    states = active_states(db, battle)
    actor = states.get(event.actor_side)
    if not actor or actor.elf_id != event.actor_elf_id:
        return {}
    text = (skill.raw_description or "").strip()
    flags = payload.get("condition_flags") or {}
    target = actor
    extra = {}
    reason = skill.skill_name
    if text == REBOOT:
        extra["repeat"] = True
    elif text == OVERLOAD:
        extra["next_use_count"] = 1
    elif text == STEP:
        extra["inherit"] = "all" if flags.get("response_defense_success") else "manual"
    elif text == FOCUS and flags.get("response_attack_success"):
        pass
    elif text == FORCE_RETURN and flags.get("response_status_success"):
        target = states.get("enemy" if actor.side == "self" else "self")
        if not target or (event.target_elf_id and event.target_elf_id != target.elf_id):
            return {}
    elif (
        element_type_matches("light", skill.element_type)
        and current_ability(db, actor).get("description") == ENCORE
    ):
        reason = "安可"
    else:
        return {}
    return dict(side=target.side, elf_id=target.elf_id, reason=reason, **extra)


def end_turn_policy(db: Session, battle: Battle) -> dict:
    """回合末开始前冻结在场特性，统一约束状态、技能、特性和返场。"""
    sources = []
    poison_extra = 0
    for side, state in active_states(db, battle).items():
        text = (current_ability(db, state).get("description") or "").strip()
        if text == "在场时，双方回合结束时的效果不会触发。":
            sources.append(dict(side=side, elf_id=state.elf_id, ability="陨落"))
        elif text == "在场时，双方回合结束时的效果会额外触发1次。":
            sources.append(dict(side=side, elf_id=state.elf_id, ability="双向光速"))
        elif text == "在场时，双方回合结束时的中毒效果会额外触发1次。":
            poison_extra += 1
            sources.append(dict(side=side, elf_id=state.elf_id, ability="复方汤剂"))
    modifiers = {"双向光速": 1, "陨落": -1}
    base = 1 + sum(modifiers.get(row["ability"], 0) for row in sources)
    return dict(sources=sources, suppressed=base <= 0, count=max(0, base),
                poison_count=max(0, base + poison_extra), returns_first=True)


def due_returns(
    db: Session, battle: Battle, *, suppressed: bool,
) -> tuple[dict[str, list[dict]], list[dict]]:
    """重启的第二次返场必须能追溯到第一次成功的自动返场。中途换宠即作废。"""
    turn = battle.turn_number
    states = active_states(db, battle)
    rows = list(
        db.scalars(
            select(BattleEvent)
            .where(
                BattleEvent.battle_id == battle.battle_id,
                BattleEvent.turn_number.between(turn - 1, turn),
                BattleEvent.event_type.in_(
                    [
                        BattleEventType.SKILL_USE,
                        BattleEventType.SWITCH_ELF,
                        BattleEventType.DAMAGE,
                        BattleEventType.COMBO_DAMAGE,
                    ]
                ),
                BattleEvent.is_voided.is_(False),
                BattleEvent.deleted_at.is_(None),
            )
            .order_by(BattleEvent.turn_number, BattleEvent.created_at)
        )
    )
    switches = [
        e
        for e in rows
        if e.event_type == BattleEventType.SWITCH_ELF and valid_return_sources(db, e)
    ]
    due: dict[str, list[dict]] = {}
    report = []
    for event in rows:
        if event.event_type == BattleEventType.SWITCH_ELF or not event.skill_confirmed:
            continue
        data = loads_json(event.payload_json, {})
        plan = data.get("return_plan") if isinstance(data, dict) else None
        if not isinstance(plan, dict) or plan.get("side") not in ("self", "enemy"):
            continue
        if not plan.get("elf_id") or not plan.get("reason"):
            continue
        side = plan["side"]
        source = event
        if event.turn_number < turn:
            if not plan.get("repeat"):
                continue
            first = next(
                (
                    s
                    for s in switches
                    if s.turn_number == turn
                    and s.actor_side == side
                    and event.event_id in loads_json(s.payload_json, {}).get("return_sources", [])
                ),
                None,
            )
            if not first:
                continue
            source = first
        state = states.get(side)
        invalid = any(
            s.target_side == side
            and precedes(source, s.turn_number, s.action_order, s.created_at)
            and not (
                source is not event
                and loads_json(s.payload_json, {}).get("turn_end_event_id")
                == loads_json(source.payload_json, {}).get("turn_end_event_id")
            )
            for s in switches
        )
        if suppressed or not state or state.elf_id != plan["elf_id"] or invalid:
            report.append(
                dict(
                    source_event_id=event.event_id,
                    status="skipped",
                    reason="陨落" if suppressed else "已换下、返场或力竭",
                )
            )
            continue
        due.setdefault(side, []).append(dict(plan, source_event_id=event.event_id))
    return due, report


def _valid(db: Session, event_id: str, battle_id: str) -> bool:
    row = db.get(BattleEvent, event_id) if event_id else None
    return bool(row and row.battle_id == battle_id and not row.is_voided and not row.deleted_at)


def step_attacks(db: Session, actor: BattleElfState) -> list[str]:
    """踏雷只授予四槽内的攻击。敌方可用已经确认但尚未落槽的技能补空位。"""
    slots = list(db.scalars(select(BattleSkillSlot).where(
        BattleSkillSlot.battle_id == actor.battle_id, BattleSkillSlot.side == actor.side,
        BattleSkillSlot.elf_id == actor.elf_id, BattleSkillSlot.deleted_at.is_(None),
    ).order_by(BattleSkillSlot.slot_index)))
    carried = [s.skill_id for s in slots if 0 <= s.slot_index < 4
               and s.skill_id != DEFAULT_COMMON_SKILL_ID]
    if actor.side == "enemy":
        known = loads_json(actor.confirmed_skill_ids_json, []) or []
        # 手动改过威力的推荐槽可能仍位于 100 之后。只有后续确认为已知技能才纳入。
        carried.extend(
            key for key in known if key not in carried and key != DEFAULT_COMMON_SKILL_ID
        )
    if not carried:
        return []
    skills = db.scalars(select(SkillDefinition).where(
        SkillDefinition.skill_id.in_(carried[:4]), SkillDefinition.deleted_at.is_(None),
    ))
    attacks = {s.skill_id for s in skills if s.battle_category in {"physical", "magic"}}
    return [key for key in carried[:4] if key in attacks]


def return_bonuses(db: Session, battle: Battle, before: BattleEvent | None = None) -> dict:
    """只看本回合最近一批返场。继承结果随技能 ID 保存，传动后仍跟着原技能。"""
    if before and before.turn_number != battle.turn_number:
        return {}
    rows = db.scalars(
        select(BattleEvent)
        .where(
            BattleEvent.battle_id == battle.battle_id,
            BattleEvent.turn_number == battle.turn_number,
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
        )
        .order_by(BattleEvent.created_at)
    )
    result = {}
    for row in rows:
        if before and (
            row.event_id == before.event_id
            or not precedes(row, before.turn_number, before.action_order, before.created_at)
        ):
            continue
        side = row.actor_side
        if row.event_type == BattleEventType.SWITCH_ELF:
            data = loads_json(row.payload_json, {})
            if (
                row.source != EventSource.SYSTEM_CALCULATED
                or not isinstance(data, dict)
                or not data.get("turn_end_event_id")
            ):
                result.pop(side, None)
                continue
            if not valid_return_sources(db, row):
                continue
            bonus = data.get("return_bonus") or {}
            current = result.setdefault(
                side,
                {
                    "elf_id": row.actor_elf_id,
                    "next_use_count": 0,
                    "inherit": None,
                    "effects": [],
                    "choices": {},
                },
            )
            current["next_use_count"] += bonus.get("next_use_count", 0)
            if bonus.get("inherit"):
                current.update(
                    entry_id=row.event_id,
                    inherit=bonus["inherit"],
                    choices={},
                    choice_event_ids={},
                    eligible_skill_ids=bonus.get("eligible_skill_ids"),
                    effects=[e for e in bonus["effects"] if _valid_burst(db, e, battle.battle_id)],
                )
            continue
        current = result.get(side)
        if not current or row.actor_elf_id != current["elf_id"]:
            continue
        data = loads_json(row.payload_json, {})
        if not isinstance(data, dict):
            continue
        if (
            row.event_type == BattleEventType.EFFECT_TRIGGER
            and data.get("trigger_type") == "step_choice"
            and current.get("inherit") == "manual"
            and data.get("entry_id") == current.get("entry_id")
            and (
                data.get("effect_key") is None
                or any(e["effect_key"] == data["effect_key"] for e in current["effects"])
            )
        ):
            current["choices"][row.skill_id] = data.get("effect_key")
            current["choice_event_ids"][row.skill_id] = row.event_id
        elif (
            row.skill_confirmed
            and row.event_type
            in (BattleEventType.SKILL_USE, BattleEventType.DAMAGE, BattleEventType.COMBO_DAMAGE)
            and (data.get("skill_runtime") or {}).get("return_use_count")
        ):
            current["next_use_count"] = 0
    if not result:
        return {}
    active = active_states(db, battle)
    for side, bonus in result.items():
        actor = active.get(side)
        if actor and bonus["inherit"] and actor.elf_id == bonus["elf_id"]:
            attacks = step_attacks(db, actor)
            frozen = bonus.get("eligible_skill_ids")
            # 己方技能已知，换位不转移加成。敌方允许在返场后补录实际携带技能。
            bonus["eligible_skill_ids"] = [
                key for key in attacks if frozen is None or key in frozen
            ]
    return {
        side: bonus
        for side, bonus in result.items()
        if side in active and active[side].elf_id == bonus["elf_id"]
    }


def _valid_burst(db: Session, effect: dict, battle_id: str) -> bool:
    key = effect.get("source_event_id")
    if not _valid(db, key, battle_id):
        return False
    source = loads_json(db.get(BattleEvent, key).payload_json, {}).get("source_event_id")
    return not source or _valid(db, source, battle_id)


def step_inheritance(bonus: dict, skill: SkillDefinition) -> dict:
    """保存本次踏雷的确认来源，未知时绝不随机选取或影响其他技能。"""
    if not bonus.get("inherit") or skill.skill_id not in bonus.get("eligible_skill_ids", ()):
        return {}
    selected = bonus.get("choices", {}).get(skill.skill_id)
    keys = [
        item["effect_key"]
        for item in bonus.get("effects", [])
        if bonus.get("inherit") == "all" or selected == item["effect_key"]
    ]
    return {
        "mode": bonus["inherit"], "entry_id": bonus["entry_id"],
        "choice_event_id": bonus["choice_event_ids"].get(skill.skill_id),
        "pending": bool(bonus["effects"]) and not keys,
        "effect_keys": keys,
    }
