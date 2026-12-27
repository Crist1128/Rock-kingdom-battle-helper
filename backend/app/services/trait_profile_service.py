"""确定血脉的入场选择表正式适配。结果归属入场事件，重放不重新求值。"""

from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from sqlalchemy.orm import Session

from app.battle_engine.profile_operations import entry_operations
from app.battle_engine.profile_rules import TraitProfile, load_profiles
from app.battle_engine.trait_growth import STATUS_TYPES
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type, element_type_matches
from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.models.battle import Battle, BattleElfState
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, ElfDefinition
from app.services.buff_service import ensure_buff_definitions
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import current_ability, resolve_entry
from app.services.event_dependency_service import EventDependencies
from app.services.return_service import active_states
from app.utils.json import loads_json

FLOWER = "trait_skill_000121"
DESCRIPTION = "根据自己的血脉，入场时获得不同效果。"
TABLE = Path(__file__).parents[2] / "rules/seasons/S5/entry-profiles.1.json"


@lru_cache(maxsize=1)
def flower_profile() -> TraitProfile:
    """读取封存的声明表，不联网、不修改表，也不按当前资料重算历史。"""
    return load_profiles(TABLE.read_bytes(), "S5")[FLOWER]


def _case_key(bloodline: str | None) -> str | None:
    raw = str(bloodline or "").strip().removesuffix("血脉")
    return {"首领": "leader", "污染": "pollution", "奇异": "off_type"}.get(
        raw, canonical_element_type(raw),
    )


def _ensure_definitions(db: Session, actions: list[dict]) -> None:
    """旧包只补本次用到的缺失定义，既有定义与软删除记录保持原样。"""
    ensure_buff_definitions(db, actions)
    missing = {op["effect_id"] for op in actions
               if op.get("effect_id") and db.get(EffectDefinition, op["effect_id"]) is None}
    if missing:
        seed = Path(__file__).parents[1] / "seed"
        rows = {}
        for name in ("effect_definitions_p0.json",
                     "manual_skill_effect_definitions_all_20260612.json"):
            rows.update({r["effect_id"]: r for r in read_effect_rows(seed / name)
                         if r["effect_id"] in missing})
        if missing - rows.keys():
            raise ValueError("缺少选择表引用的状态定义")
        result = import_effect_definitions(db, list(rows.values()))
        if result["errors"]:
            raise ValueError("选择表状态定义不可用")
        db.flush()


def enter(db: Session, event: BattleEvent, state: BattleElfState) -> list[dict]:
    """只接入确定血脉的稀兽花宝。随机球和骰子等待局内确认入口。"""
    ability = current_ability(db, state)
    if str(ability.get("description") or "").strip() != DESCRIPTION:
        return []
    recorded = loads_json(event.payload_json, {}).get("trait_results", [])
    if any(r.get("profile_id") == FLOWER and r.get("side") == state.side
           and r.get("elf_id") == state.elf_id for r in recorded):
        return []
    profile = flower_profile()
    case = next((c for c in profile.cases if c.key == _case_key(state.bloodline)), None)
    info = dict(phase="entry", ability=profile.name, side=state.side, elf_id=state.elf_id,
                profile_id=profile.trait_id, profile_case=case.key if case else None,
                profile_source=profile.source,
                profile_digest=sha256(profile.model_dump_json().encode("utf8")).hexdigest(),
                profile_source_digest=profile.html_sha256,
                profile_bloodline=state.bloodline, entry_event_id=event.event_id)
    if case is None:
        return [dict(info, status="unknown", reason="血脉未确认或不在已审核选择表中")]
    info["profile_effects"] = [e.model_dump() for e in case.effects]
    try:
        actions = entry_operations(case)
    except ValueError as exc:
        return [dict(info, status="unknown", reason=str(exc))]
    if not actions:
        return [dict(info, status="resolved", reason="已确认该血脉无额外效果")]
    other = "enemy" if state.side == "self" else "self"
    opponent = active_states(db, db.get(Battle, event.battle_id)).get(other)
    if any(op["target"] == "enemy_side" for op in actions) and not opponent:
        return [dict(info, status="unknown", reason="入场时缺少在场对手")]
    # 同系异常免疫按入场时目标有效形态判断，组合中的其它效果仍独立执行。
    results = []
    accepted = []
    immunity = dict(STATUS_TYPES.values())
    for op in actions:
        immune_type = immunity.get(op.get("effect_id"))
        if immune_type and opponent and op["target"] == "enemy_side":
            form = db.get(ElfDefinition, opponent.runtime_form_elf_id or opponent.elf_id)
            types = loads_json(form.element_types_json, []) if form else []
            if (not isinstance(types, list) or not types or any(
                canonical_element_type(t) not in ELEMENT_ALIASES.values() for t in types
            )):
                results.append(dict(info, status="unknown", reason="目标系别未确认",
                                    effect_id=op["effect_id"]))
                continue
            if any(element_type_matches(t, immune_type) for t in types):
                results.append(dict(info, status="skipped", reason="属性免疫",
                                    effect_id=op["effect_id"]))
                continue
        accepted.append(op)
    _ensure_definitions(db, accepted)
    # 先确认全部所需定义可用，不能把被软删除的定义悄悄重新启用。
    if any((definition := db.get(EffectDefinition, op["effect_id"])) is None
           or definition.deleted_at for op in accepted if op.get("effect_id")):
        return [*results, dict(info, status="unknown", reason="选择表状态定义已停用")]
    context = BattleEvent(
        event_id=event.event_id, battle_id=event.battle_id, turn_number=event.turn_number,
        event_type=event.event_type, actor_side=state.side, actor_elf_id=state.elf_id,
        target_side=other, target_elf_id=opponent.elf_id if opponent else None,
    )
    executor = EffectOperationExecutor(db)
    for op in accepted:
        if op.get("resource_type") == "hp" and (
            state.current_hp_value is None or not executor._max_hp(state)
        ):
            results.append(dict(info, status="unknown", reason="缺少精确生命值"))
            continue
        if op.get("resource_type") == "hp":
            # 精确生命的资源记录保存绝对值，避免回放把 after_value 当成生命百分比。
            op = dict(op, value=int(executor._max_hp(state) * Decimal(str(op["value"]))),
                      value_type="value")
        if op.get("resource_type") == "energy" and opponent and opponent.energy is None:
            results.append(dict(info, status="unknown", reason="目标能量未知"))
            continue
        results.extend(dict(info, **row) for row in
                       executor.execute_operations_for_event(context, [op]))
    return results


def unknown_factors(
    db: Session, state: BattleElfState, turn: int, *, fields: set[str] | None = None,
) -> list[str]:
    """未记录确定入场结果时暂停相关预演，旧局不凭现在血脉补发历史收益。"""
    if str(current_ability(db, state).get("description") or "").strip() != DESCRIPTION:
        return []
    if not state.is_active_elf or state.is_defeated:
        return []
    entry = resolve_entry(db, state, turn)
    graph = EventDependencies.load(db, state.battle_id)
    source = graph.events.get(entry.entry_event_id) if entry else None
    if not source or source.event_id in graph.invalid_ids():
        return ["稀兽花宝缺少有效入场结果"]
    rows = loads_json(source.payload_json, {}).get("trait_results", [])
    own = [r for r in rows if r.get("profile_id") == FLOWER
           and r.get("side") == state.side and r.get("elf_id") == state.elf_id]
    if not own:
        return ["稀兽花宝尚未记录本次入场效果"]
    return list(dict.fromkeys(str(r.get("reason") or "入场效果未确认")
                             for r in own if r.get("status") == "unknown"
                             and (fields is None or "profile_effects" not in r
                                  or any(e["field"] in fields for e in r["profile_effects"]))))
