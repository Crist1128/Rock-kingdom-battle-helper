"""正式结算的特性入口。仅接受完整匹配的确定语句，复用统一状态和资源操作。"""

import re
from collections import Counter
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine import tactical
from app.battle_engine.conditions import MissingFact
from app.battle_engine.entry_history import entry_rewards, initial_resource
from app.battle_engine.mana import entry_gate
from app.battle_engine.schema import ElementUses
from app.battle_engine.trait_attack import AttackRule
from app.battle_engine.trait_growth import (
    STATUS_TYPES,
    after_cost_growth,
    effective_reward,
    inflicted_statuses,
    permanent_growth,
    poison_from_mark,
    turn_growth,
)
from app.battle_engine.weather_rules import WEATHER_TRAITS
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type, element_type_matches
from app.core.enums import BattleEventType
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.services import formation_service, modifier_transfer
from app.services.buff_service import ensure_buff_definitions
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import current_ability, precedes
from app.services.event_dependency_service import EventDependencies
from app.services.return_service import active_states
from app.utils.json import loads_json


def attack_bonus(
    rule: AttackRule, skill: SkillDefinition, actor: BattleElfState,
    target_id: str | None, effects: list[dict], cost: int | None, elements: list[str],
) -> dict:
    """只读取指定目标的精灵状态，星陨则按阵营读取。"""
    side = "enemy" if actor.side == "self" else "self"

    def count(key: str, owner: str, elf: str | None) -> int:
        return sum(
            item["layers"] for item in effects
            if item.get("effect_id") == key and item.get("owner_side") == owner
            and item.get("owner_scope") == ("elf" if elf else "side")
            and item.get("owner_elf_id") == elf
        )

    try:
        value = rule.evaluate(
            hp=actor.current_hp_percent, cost=cost, element=skill.element_type,
            name=skill.skill_name, elements=tuple(elements),
            cute=count("effect_cute_regression", actor.side, actor.elf_id),
            poison=count("effect_poison", side, target_id) if target_id else None,
            starfall=count("effect_starfall_mark", side, None),
            weather=tuple(i["effect_id"] for i in effects if i.get("owner_scope") == "field"),
        )
    except MissingFact as exc:
        return {"trait_unknown": [str(exc)]}
    return {rule.field: value}


def previous_element_bonus(
    db: Session, battle: Battle, text: str, skill: SkillDefinition,
) -> dict:
    """冷光源、热成像只认上一回合双方任一整招的成功使用记录。"""
    match = re.fullmatch(
        r"若上回合双方有精灵使用(.+?)系技能，本回合自己携带的(.+?)系技能威力\+(\d+)%。",
        text,
    )
    if (not match or battle.turn_number < 2 or skill.battle_category not in ("magic", "physical")
            or not element_type_matches(skill.element_type, match[2])):
        return {}
    result = previous_use(db, battle, match[1])
    if result.get("previous_use_event_id"):
        result["trait_power_percent"] = int(match[3])
    return result


def previous_use(db: Session, battle: Battle, required: str) -> dict:
    if battle.turn_number < 2:
        return {}
    elements, unknown = previous_elements(db, battle)
    for key, value in elements.items():
        if element_type_matches(value, required):
            return dict(previous_use_event_id=key)
    return {"trait_unknown": ["上回合有未确认的出招或系别"]} if unknown else {}


def previous_elements(db: Session, battle: Battle) -> tuple[dict[str, str], bool]:
    unknown = False
    elements = {}
    invalid = EventDependencies.load(db, battle.battle_id).invalid_ids()
    for row in db.scalars(select(BattleEvent).where(
        BattleEvent.battle_id == battle.battle_id,
        BattleEvent.turn_number == battle.turn_number - 1,
        BattleEvent.event_type.in_([
            BattleEventType.SKILL_USE, BattleEventType.DAMAGE, BattleEventType.COMBO_DAMAGE,
        ]), BattleEvent.is_voided.is_(False), BattleEvent.deleted_at.is_(None),
    )):
        if row.event_id in invalid:
            continue
        data = loads_json(row.payload_json, {}) or {}
        if data.get("formula_type") == "status" or data.get("skill_completion") == "interrupted":
            continue
        fact = data.get("completed_use")
        source = data.get("action_event_id")
        if source and source != row.event_id:
            root = db.get(BattleEvent, source)
            if (not root or root.is_voided or root.deleted_at or root.battle_id != battle.battle_id
                    or root.turn_number != row.turn_number or not fact):
                continue
        if not row.skill_confirmed or data.get("skill_completion") == "unknown":
            unknown = True
            continue
        if not isinstance(fact, dict):
            charge = (data.get("skill_runtime") or {}).get("charge") or {}
            if (charge.get("phase") not in ("charge_started", "blocked_different_skill_charged")
                    and not data.get("hit_index")):
                unknown = True
            continue
        if not fact.get("element"):
            unknown = True
        else:
            key = canonical_element_type(fact["element"])
            if key in ELEMENT_ALIASES.values():
                elements[row.event_id] = key
            else:
                unknown = True
    return elements, unknown


def power_multiplier(bonus: dict) -> Decimal:
    return Decimal(1) + Decimal(bonus.get("trait_power_percent", 0)) / 100


def skill_cost_modifier(
    own_ability: dict | None,
    opponent_ability: dict | None,
    skill: SkillDefinition,
    entry_types: tuple[str, ...] | None = None,
) -> dict:
    """求值明确描述的特性技能费用修正，供实战扣能和工作台预览共用。"""
    delta = 0
    items: list[dict] = []
    own_text = str((own_ability or {}).get("description") or "").strip()
    opponent_text = str((opponent_ability or {}).get("description") or "").strip()

    if skill.battle_category == "defense":
        match = re.fullmatch(r"携带的防御技能能耗([+-])(\d+)。", own_text)
        if match:
            value = int(match[2]) * (1 if match[1] == "+" else -1)
            delta += value
            items.append({
                "source": (own_ability or {}).get("name"),
                "scope": "own_defense_skill",
                "energy_cost_delta": value,
            })

    match = re.fullmatch(r"在场时，敌方全技能能耗([+-])(\d+)。", opponent_text)
    if match:
        value = int(match[2]) * (1 if match[1] == "+" else -1)
        delta += value
        items.append({
            "source": (opponent_ability or {}).get("name"),
            "scope": "opponent_all_skills",
            "energy_cost_delta": value,
        })

    extra = 0
    if own_text in tactical.CARRY and tactical.CARRY[own_text][2] == "energy":
        extra = tactical.loadout_bonus(own_text, skill.element_type, entry_types)
        if extra is None:
            items.append(dict(source=own_ability.get("name"), scope="entry_slots",
                              status="unknown", reason="入场四槽未确认", energy_cost_delta=0))
    elif own_text == "自己全技能能耗+2，可以学习全部攻击技能石。":
        extra = 2
    elif (own_text == "可以携带多个复写/借用/取念技能，非幻系技能能耗-2。"
          and skill.element_type and not element_type_matches(skill.element_type, "幻")):
        extra = -2
    if extra:
        delta += extra
        items.append(dict(source=own_ability.get("name"), scope="own_skill",
                          energy_cost_delta=extra))
    return {"energy_cost_delta": delta, "items": items}


def fixed_hit_count(abilities: list[dict]) -> dict:
    """求值在场过滤特性。固定值覆盖技能、奉献和迸发的连击修正。"""
    rules = {
        "在场时，所有精灵连击数固定为2。": ("无差别过滤", 2),
        "在场时，所有精灵连击数固定为1。": ("强制过滤", 1),
    }
    items = []
    for ability in abilities:
        description = str(ability.get("description") or "").strip()
        if match := rules.get(description):
            items.append({"source": ability.get("name") or match[0], "hit_count": match[1]})
    values = {item["hit_count"] for item in items}
    if not values:
        return {"status": "not_applicable", "hit_count": None, "items": []}
    # 同场时强制过滤优先，保留两条来源解释最终段数。
    return {"status": "resolved", "hit_count": 1 if 1 in values else 2, "items": items}


def _layers(effect: str, count: int, target: str = "actor_side") -> dict:
    return dict(op_type="apply_effect", effect_id=effect, layers=count, target=target)


def _heal(percent: int) -> dict:
    return dict(
        op_type="resource_change",
        target="actor_side",
        resource_type="hp",
        change_type="heal",
        value_type="percent",
        value=percent / 100,
    )


def trait_operations(
    phase: str,
    text: str,
    *,
    element: str | None = None,
    hits: int = 0,
    first_hit: bool = True,
    empty: bool = False,
    unit_cost: int | None = None,
    category: str | None = None,
    response: bool = False,
    defeated_opponent: bool = False,
) -> list[dict]:
    """受击次数只取实测伤害段。写明不含连击的特性按整招响应一次。"""

    def energy(value: int, target: str = "actor_side") -> dict:
        return dict(
            op_type="resource_change",
            target=target,
            resource_type="energy",
            change_type="gain" if value > 0 else "lose",
            value=abs(value),
        )

    if phase == "after_use":
        if response and category == "defense" and text == "自己防御应对成功时，敌方获得萌化。":
            return [_layers("effect_cute_regression", 1, "enemy_side")]
        if response and text == "应对成功后，下次攻击威力翻倍。":
            return [_layers("effect_trait_next_attack_power", 1)]
        mark = poison_from_mark(text)
        if mark and (not mark[0] or element_type_matches(element, mark[0])):
            return [dict(
                op_type="apply_effect", target="enemy_side", effect_id="effect_poison",
                layers_from="target_existing_effect_layers", source_effect_id="effect_poison_mark",
                layers_multiplier=mark[1],
            )]
        for required, maximum, name, count in inflicted_statuses(text):
            if required and (not element or not element_type_matches(element, required)):
                continue
            if maximum is not None and (unit_cost is None or unit_cost > maximum):
                continue
            return [_layers(STATUS_TYPES[name][0], count, "enemy_side")]
    if phase == "opponent_replaced":
        if m := re.fullmatch(r"敌方精灵离场后，更换入场的精灵获得(\d+)层中毒。", text):
            return [_layers("effect_poison", int(m[1]), "enemy_side")]
        if m := re.fullmatch(r"敌方精灵离场后，更换入场的精灵失去(\d+)能量。", text):
            return [energy(-int(m[1]), "enemy_side")]
    if phase == "after_use" and (bonus := after_cost_growth(text)):
        if unit_cost == bonus.cost and bonus.percent % 10 == 0:
            return [_layers("effect_trait_" + stat, bonus.percent // 10) for stat in bonus.stats]
    growth = permanent_growth(text)
    if phase == "confirmed_defeat":
        if not growth or growth.trigger != "opponent_defeated":
            return []
        phase = "after_use"
    if growth and phase == growth.phase and growth.percent % 10 == 0:
        if growth.matches(element, unit_cost, response, defeated_opponent):
            return [
                _layers("effect_trait_permanent_" + stat, growth.percent // 10)
                for stat in growth.stats
            ]
    if phase == "after_use" and response:
        if m := re.fullmatch(r"应对成功后，获得全技能威力永久\+(\d+)。", text):
            if int(m[1]) % 10 == 0:
                return [_layers("effect_trait_permanent_power", int(m[1]) // 10)]
    if phase in ("entry", "turn_end"):
        prefix = "入场时" if phase == "entry" else "回合结束时"
        if m := re.fullmatch(prefix + r"，?偷取敌方场上所有精灵(\d+)能量。", text):
            return [energy(-int(m[1]), "enemy_side"), energy(int(m[1]))]
    if phase == "exit" and (m := re.fullmatch(r"离场时回复(\d+)能量。", text)):
        return [energy(int(m[1]))]
    if (
        phase == "turn_end"
        and empty
        and (m := re.fullmatch(r"回合结束时，若自己的能量为0，则回复(\d+)能量。", text))
    ):
        return [energy(int(m[1]))]
    if (
        phase == "after_use"
        and element
        and (m := re.fullmatch(r"自己使用(.+?)系技能后，敌方失去(\d+)能量。", text))
        and element_type_matches(m[1], element)
    ):
        return [energy(-int(m[2]), "enemy_side")]
    if phase == "opponent_exit":
        if m := re.fullmatch(r"敌方精灵离场时，自己获得全技能能耗-(\d+)。", text):
            return [_layers("effect_trait_cost", int(m[1]))]
        if m := re.fullmatch(r"敌方精灵离场时，自己获得技能威力\+(\d+)。", text):
            if int(m[1]) % 10 == 0:
                return [_layers("effect_trait_power", int(m[1]) // 10)]
    if phase == "after_use":
        m = re.fullmatch(r"使用(.+?)系技能后，(.+)。", text)
        if m and element and element_type_matches(m[1], element):
            if n := re.fullmatch(r"全技能能耗-(\d+)", m[2]):
                return [_layers("effect_trait_cost", int(n[1]))]
            if n := re.fullmatch(r"获得双攻\+(\d+)%", m[2]):
                if int(n[1]) % 10 == 0:
                    return [_layers("effect_trait_dual_attack", int(n[1]) // 10)]
            if n := re.fullmatch(r"获得连击数\+(\d+)", m[2]):
                return [_layers("effect_trait_hits", int(n[1]))]
            if n := re.fullmatch(r"回复(\d+)%生命", m[2]):
                return [_heal(int(n[1]))]
    if phase == "received" and hits > 0:
        if m := re.fullmatch(r"每受到1次攻击伤害，敌方获得(\d+)层星陨印记。", text):
            return [_layers("effect_starfall_mark", int(m[1]), "enemy_side") for _ in range(hits)]
        if m := re.fullmatch(r"每受到1次技能攻击（不含连击），敌方获得(\d+)层棘刺印记。", text):
            return [_layers("effect_thorn_mark", int(m[1]), "enemy_side")] if first_hit else []
    if phase == "turn_end":
        if m := re.fullmatch(r"回合结束时，双方队伍中的所有精灵回复(\d+)能量。", text):
            return [dict(energy(int(m[1])), op_type="resource_change_multi_target",
                         target="both_living_teams", max_value=10)]
        if m := re.fullmatch(r"回合结束时，回复(\d+)能量。", text):
            return [energy(int(m[1]))]
        if m := re.fullmatch(r"回合结束时，敌方获得(\d+)层星陨印记。", text):
            return [_layers("effect_starfall_mark", int(m[1]), "enemy_side")]
        if m := re.fullmatch(r"回合结束时，回复(\d+)%生命。", text):
            return [_heal(int(m[1]))]
    return []


def _turn_growth(
    db: Session, event: BattleEvent, actor: BattleElfState, text: str,
) -> tuple[dict | None, list[str]]:
    """按本回合真实扣能或聚能完成记录发放。重复结算读取同一批证据。"""
    rule = turn_growth(text)
    if rule is None:
        return None, []
    invalid = EventDependencies.load(db, actor.battle_id).invalid_ids()
    scope = (
        BattleEvent.battle_id == actor.battle_id, BattleEvent.turn_number == event.turn_number,
        BattleEvent.is_voided.is_(False), BattleEvent.deleted_at.is_(None),
    )
    evidence: dict[str, int] = {}
    if rule.metric == "turn_energy_spent":
        for item in db.scalars(select(ResourceChangeEvent).join(
            BattleEvent, BattleEvent.event_id == ResourceChangeEvent.battle_event_id,
        ).where(
            *scope, ResourceChangeEvent.deleted_at.is_(None),
            ResourceChangeEvent.resource_type == "energy",
            ResourceChangeEvent.change_type == "consume",
            ResourceChangeEvent.target_side == actor.side,
            ResourceChangeEvent.target_elf_id == actor.elf_id,
        )):
            source = db.get(BattleEvent, item.battle_event_id)
            if (
                source is None
                or item.battle_event_id in invalid
                or not precedes(source, event.turn_number, event.action_order, event.created_at)
            ):
                continue
            if item.before_value is not None and item.after_value is not None:
                delta = int(item.before_value - item.after_value)
                if delta > 0:
                    evidence[item.event_id] = delta * rule.layers
    else:
        for row in db.scalars(select(BattleEvent).where(
            *scope, BattleEvent.event_type == BattleEventType.SKILL_USE,
            BattleEvent.actor_side == actor.side, BattleEvent.actor_elf_id == actor.elf_id,
            BattleEvent.skill_id == DEFAULT_COMMON_SKILL_ID, BattleEvent.skill_confirmed.is_(True),
        )):
            if row.event_id in invalid or not precedes(
                row, event.turn_number, event.action_order, event.created_at,
            ):
                continue
            data = loads_json(row.payload_json, {})
            count = (data.get("completed_use") or {}).get("count")
            root_id = data.get("action_event_id")
            if root_id and root_id != row.event_id:
                root = db.get(BattleEvent, root_id)
                if not root or root.is_voided or root.deleted_at:
                    continue
            if type(count) is int and count > 0:
                evidence[row.event_id] = count * rule.layers
    if not evidence:
        return None, []
    return _layers(rule.effect_id, sum(evidence.values())), list(evidence)


def trigger(
    db: Session,
    event: BattleEvent,
    state: BattleElfState,
    phase: str,
    *,
    entry_mana: dict[str, int] | None = None,
    element: str | None = None,
    hits: int = 0,
    first_hit: bool = True,
    unit_cost: int | None = None,
    category: str | None = None,
    response: bool = False,
    response_only: bool = False,
    defeated_opponent: bool = False,
) -> list[dict]:
    """状态变化归属真实触发事件。特性持有者可能与触发该事件的精灵不同。"""
    if state.is_defeated or state.current_hp_percent == 0:
        return []
    ability = current_ability(db, state)
    text = str(ability.get("description") or "").strip()
    if response_only and text not in (
        "自己防御应对成功时，敌方获得萌化。", "应对成功后，下次攻击威力翻倍。",
    ):
        return []
    actions = trait_operations(
        phase, text, element=element, hits=hits, first_hit=first_hit, empty=state.energy == 0,
        unit_cost=unit_cost, category=category, response=response,
        defeated_opponent=defeated_opponent,
    )
    if phase == "entry" and text in tactical.CATCH_LAYERS:
        actions.append(_layers("effect_freeze", tactical.CATCH_LAYERS[text], "enemy_side"))
    if phase == "after_use" and text in tactical.CARRY and tactical.CARRY[text][2] == "poison":
        count = tactical.loadout_bonus(
            text, element, formation_service.frozen_elements(db, state, event.turn_number),
        )
        if count is None:
            return [dict(status="unknown", ability=ability.get("name"), phase=phase,
                         reason="入场四槽未确认")]
        if count:
            actions.append(_layers("effect_poison", count, "enemy_side"))
    evidence = []
    if phase == "turn_end" and text == tactical.ETCH:
        other = "enemy" if state.side == "self" else "self"
        victim = active_states(db, db.get(Battle, event.battle_id)).get(other)
        if not victim:
            return []
        poison = db.scalar(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == event.battle_id,
            BattleEffectInstance.owner_side == other,
            BattleEffectInstance.owner_elf_id == victim.elf_id,
            BattleEffectInstance.is_active.is_(True),
            BattleEffectInstance.deleted_at.is_(None),
            BattleEffectInstance.effect_id == "effect_poison",
        ))
        if not poison or poison.layers < 2:
            return []
        for key, scope in (("effect_poison_mark","side"), ("effect_poison","elf")):
            definition = db.get(EffectDefinition, key)
            if not definition or definition.deleted_at or definition.owner_scope != scope:
                return [dict(status="unknown", ability="蚀刻",
                             reason="缺少有效状态定义",effect_id=key)]
        pairs = poison.layers // 2
        actions.extend([
            dict(op_type="clear_effect_layers", target="enemy_side",
                 selected_effect_instance_layers=[dict(instance_id=poison.instance_id,layers=pairs*2)]),
            _layers("effect_poison_mark", pairs, "enemy_side"),
        ])
    if phase == "turn_end":
        growth, evidence = _turn_growth(db, event, state, text)
        if growth:
            actions.append(growth)
    if weather_rule := WEATHER_TRAITS.get(text):
        weather, timing, required, status, count = weather_rule
        if (phase == timing and (not required or element_type_matches(element, required))
                and db.scalar(select(BattleEffectInstance.instance_id).where(
                    BattleEffectInstance.battle_id == event.battle_id,
                    BattleEffectInstance.effect_id == weather,
                    BattleEffectInstance.is_active.is_(True),
                    BattleEffectInstance.deleted_at.is_(None),
                ))):
            actions.append(_layers(status, count, "enemy_side"))
    if phase == "entry" and (steal := re.fullmatch(
        r"入场时获得(\d+)%吸血(?:，每过量回复5%生命转化为10%物攻)?。", text
    )):
        actions.append(_layers("effect_trait_lifesteal", int(steal[1])))
    if phase == "entry" and (gate := entry_gate(text, state.side)):
        side, required, stat, layers = gate
        if entry_mana and entry_mana.get(side) == required:
            actions.append(_layers("effect_trait_" + stat, layers))
    if phase == "entry" and (rewards := entry_rewards(text)):
        history = team_history(db, event, state.side)
        for reward in rewards:
            if not (value := reward.value(history)):
                continue
            if reward.field == "energy":
                actions.append(dict(
                    op_type="resource_change", target="actor_side", resource_type="energy",
                    change_type="gain", value=value,
                ))
            elif reward.field == "hp_percent":
                return [_history_hp(db, event, state, value, initial=False)]
            else:
                actions.append(_layers(reward.field, value))
    if not actions:
        return []
    other = "enemy" if state.side == "self" else "self"
    opponent = active_states(db, db.get(Battle, event.battle_id)).get(other)
    context = BattleEvent(
        event_id=event.event_id,
        battle_id=event.battle_id,
        turn_number=event.turn_number,
        event_type=event.event_type,
        actor_side=state.side,
        actor_elf_id=state.elf_id,
        target_side=other,
        target_elf_id=opponent.elf_id if opponent else None,
    )
    info = dict(phase=phase, ability=ability.get("name"), side=state.side, elf_id=state.elf_id)
    if evidence:
        info["source_event_ids"] = evidence
        if rule := turn_growth(text):
            info["turn_growth_rule"] = dict(metric=rule.metric, layers=rule.layers)
    if not opponent and any(op["target"] == "enemy_side" for op in actions):
        return [dict(info, status="skipped", reason="缺少在场对手")]
    if opponent and len(actions) == 1 and actions[0]["target"] == "enemy_side":
        effect = actions[0].get("effect_id")
        immune_type = dict(STATUS_TYPES.values()).get(effect)
        if immune_type:
            form = db.get(ElfDefinition, opponent.runtime_form_elf_id or opponent.elf_id)
            types = loads_json(form.element_types_json, []) if form else []
            if not types or not isinstance(types, list):
                return [dict(info, status="unknown", reason="缺少目标系别", effect_id=effect)]
            if any(element_type_matches(t, immune_type) for t in types):
                return [dict(info, status="skipped", reason="属性免疫", effect_id=effect)]
    if any(op.get("resource_type") == "hp" for op in actions) and (
        state.current_hp_value is None or not EffectOperationExecutor._max_hp(state)
    ):
        return [dict(info, status="unknown", reason="缺少精确生命值")]
    ensure_buff_definitions(db, actions)
    results = EffectOperationExecutor(db).execute_operations_for_event(context, actions)
    return [dict(info, **row) for row in results]


def super_effective(
    db: Session, event: BattleEvent, actor: BattleElfState, hits: int,
) -> list[dict]:
    """在实际克制伤害之后逐段授予受保护攻防和百分比速度，每段回能两点。"""
    ability = current_ability(db, actor)
    if actor.is_defeated or not effective_reward(ability.get("description") or ""):
        return []
    actions = [
        _layers("effect_trait_" + stat, 2)
        for stat in ("physical_attack", "magic_attack", "physical_defense", "magic_defense")
    ]
    actions.extend([
        _layers("effect_trait_speed_percent", 1),
        dict(op_type="resource_change", target="actor_side", resource_type="energy",
             change_type="gain", value=2),
    ])
    ensure_buff_definitions(db, actions)
    executor = EffectOperationExecutor(db)
    results = []
    for _ in range(hits):
        results.extend(executor.execute_operations_for_event(event, actions))
    summary = dict(ability=ability.get("name"), phase="super_effective", hits=hits)
    return [dict(row, **summary) for row in results]


def charge_started(
    db: Session, state: BattleElfState, slots: list[BattleSkillSlot],
) -> list[dict]:
    """洄游只在真实进入蓄力后生效。逐个已知技能降费，降到零后不积存额度。"""
    ability = current_ability(db, state)
    match = re.fullmatch(
        r"每次进入蓄力状态，获得全技能能耗永久-(\d+)。", (ability.get("description") or "").strip()
    )
    if not match:
        return []
    results = []
    for slot in slots:
        skill = db.get(SkillDefinition, slot.skill_id)
        if not skill or skill.deleted_at:
            continue
        before = slot.current_energy_cost
        if before is None:
            before = skill.base_energy_cost
        if before is None:
            continue
        slot.current_energy_cost = max(before - int(match[1]), 0)
        results.append(dict(
            phase="charge_started", ability=ability.get("name"), status="executed",
            skill_id=slot.skill_id, slot_id=slot.slot_id, field="current_energy_cost",
            before=before, after=slot.current_energy_cost,
        ))
    return results


def status_drain(
    db: Session, event: BattleEvent, battle: Battle, victim: BattleElfState,
    effect: str, damage: int | None,
) -> list[dict]:
    """耐活王与仁心由对手所受的异常伤害触发，与异常施加者无关。"""
    expected = {
        "effect_poison": "敌方受到中毒效果伤害时，自己回复等量生命。",
        "effect_burn": "敌方受到灼烧伤害时，自己回复等量生命。",
    }.get(effect)
    if not expected or damage == 0:
        return []
    other = "enemy" if victim.side == "self" else "self"
    actor = active_states(db, battle).get(other)
    if not actor or not victim.is_active_elf:
        return []
    ability = current_ability(db, actor)
    if ability.get("description") != expected:
        return []
    info = dict(phase="status_damage", ability=ability.get("name"), effect_id=effect,
                side=other, elf_id=actor.elf_id)
    if (damage is None or actor.current_hp_value is None
            or not EffectOperationExecutor._max_hp(actor)):
        return [dict(info, status="unknown", reason="缺少实测伤害或精确生命")]
    context = BattleEvent(
        event_id=event.event_id, battle_id=battle.battle_id, turn_number=event.turn_number,
        event_type=event.event_type, actor_side=other, actor_elf_id=actor.elf_id,
        target_side=victim.side, target_elf_id=victim.elf_id,
    )
    op = dict(op_type="resource_change", target="actor_side", resource_type="hp",
              change_type="heal", value=damage, value_type="value")
    return [dict(info, **row) for row in
            EffectOperationExecutor(db).execute_operations_for_event(context, [op])]


def drain(
    db: Session, event: BattleEvent, actor: BattleElfState, damage: int | None, hits: int,
    *, snapshot: list[dict], rain_drain: bool, skill_drain: int = 0, dedication_drain: int = 0,
) -> list[dict]:
    """按每段实际伤害向下取整，混合总伤害不反推单段。"""
    rate = sum(int(row["layers"]) for row in snapshot
               if row.get("effect_id") == "effect_trait_lifesteal"
               and row.get("owner_side") == actor.side and row.get("owner_elf_id") == actor.elf_id)
    rate += skill_drain + dedication_drain
    if rain_drain and any(row.get("effect_id") == "weather_rain" for row in snapshot):
        rate += 100
    if not rate or actor.is_defeated or actor.current_hp_percent == 0:
        return []
    if (damage is None or actor.current_hp_value is None
            or not EffectOperationExecutor._max_hp(actor)):
        return [dict(status="unknown", phase="drain", reason="缺少逐段伤害或精确生命")]
    heal = (damage * rate // 100) * hits
    if not heal:
        return []
    op = dict(
        op_type="resource_change", resource_type="hp", target="actor_side",
        change_type="heal", value=heal, value_type="value",
    )
    return [
        dict(row, phase="drain", hits=hits, percent=rate, dedication_percent=dedication_drain)
        for row in EffectOperationExecutor(db).execute_operations_for_event(event, [op])
    ]


def interrupt_bonus(
    db: Session, event: BattleEvent, actor: BattleElfState, payload: dict, results: list[dict],
) -> None:
    """只接受执行器确认的打断。缺少被打断技能时也可独立结算双攻。"""
    if not any(
        row.get("operation") == "interrupt_action" and row.get("status") == "executed"
        for row in results
    ):
        return
    text = current_ability(db, actor).get("description") or ""
    m = re.fullmatch(r"打断敌方时，自己获得双攻\+(\d+)%，被打断的技能进入(\d+)回合冷却。", text)
    if not m:
        return
    if int(m[1]) % 10 == 0:
        bonus = _layers("effect_dual_attack_up_layered", int(m[1]) // 10)
        changes = EffectOperationExecutor(db).execute_operations_for_event(event, [bonus])
        payload.setdefault("trait_results", []).extend(
            dict(row, phase="interrupt", ability="威慑") for row in changes
        )
    other = "enemy" if actor.side == "self" else "self"
    target = active_states(db, db.get(Battle, event.battle_id)).get(other)
    key = EffectOperationExecutor._responded_skill_id(event)
    skill = db.get(SkillDefinition, key) if key else None
    if not target or not skill or skill.deleted_at:
        payload.setdefault("trait_results", []).append(
            dict(status="unknown", ability="威慑", reason="被打断技能未确认，未设置冷却")
        )
        return
    payload["interrupt_cooldown"] = dict(
        side=other, elf_id=target.elf_id, skill_id=key, turns=int(m[2]),
        available_turn=event.turn_number + int(m[2]) + 1,
    )


def cooldowns(db: Session, battle: Battle) -> dict[tuple[str, str, str], int]:
    """同一招取尚未结束的最长限制。归属跟随精灵和技能，避免换槽串招。"""
    remaining = {}
    if not battle.turn_number:
        return remaining
    invalid = EventDependencies.load(db, battle.battle_id).invalid_ids()
    for row in db.scalars(select(BattleEvent).where(
        BattleEvent.battle_id == battle.battle_id, BattleEvent.is_voided.is_(False),
        BattleEvent.deleted_at.is_(None), BattleEvent.turn_number <= battle.turn_number,
        BattleEvent.event_type == BattleEventType.SKILL_USE,
        BattleEvent.payload_json.contains('"interrupt_cooldown"'),
    )):
        if row.event_id in invalid:
            continue
        info = loads_json(row.payload_json, {}).get("interrupt_cooldown")
        if info and info["available_turn"] > battle.turn_number:
            key = info["side"], info["elf_id"], info["skill_id"]
            turns = min(info["turns"], info["available_turn"] - battle.turn_number)
            remaining[key] = max(remaining.get(key, 0), turns)
    for row in db.scalars(select(BattleEvent).where(
        BattleEvent.battle_id == battle.battle_id,
        BattleEvent.turn_number.in_((battle.turn_number - 1, battle.turn_number)),
        BattleEvent.event_type.in_(("skill_use", "damage", "combo_damage")),
        BattleEvent.payload_json.contains('"schedule_field"'),
    )):
        if row.event_id in invalid or row.is_voided or row.deleted_at:
            continue
        data = loads_json(row.payload_json, {})
        for name in ("effect_operation_results", "post_damage_effect_operation_results"):
            for op in data.get(name) or []:
                if (isinstance(op, dict) and op.get("operation") == "schedule_field"
                        and op.get("status") == "executed" and op.get("side") and op.get("elf_id")):
                    remaining[(op["side"], op["elf_id"], "*defense")] = 1
    return remaining


def inheritance_source(
    db: Session, leaving: BattleElfState, opponent: BattleElfState | None,
) -> str | None:
    """双方同时具备强制继承条件时仍只移动一次。"""
    if current_ability(db, leaving).get("description") == (
        "离场后，自己的增益和减益会被更换入场的精灵继承。"
    ):
        return "洁癖"
    if opponent and current_ability(db, opponent).get("description") == (
        "敌方精灵离场后，其增益和减益会被更换入场的精灵继承。"
    ):
        return "孤傲"
    return None


def team_history(db: Session, event: BattleEvent, side: str) -> tuple[ElementUses, ...]:
    """入场前整队整招成功次数。额外使用另计，关联伤害和未完成的段没有完成记录。"""
    counts: Counter[str] = Counter()
    invalid = EventDependencies.load(db, event.battle_id).invalid_ids()
    for row in db.scalars(select(BattleEvent).where(
        BattleEvent.battle_id == event.battle_id, BattleEvent.actor_side == side,
        BattleEvent.turn_number <= event.turn_number, BattleEvent.skill_confirmed.is_(True),
        BattleEvent.event_type.in_([
            BattleEventType.SKILL_USE, BattleEventType.DAMAGE, BattleEventType.COMBO_DAMAGE,
        ]),
        BattleEvent.is_voided.is_(False), BattleEvent.deleted_at.is_(None),
    )):
        if row.event_id in invalid or not precedes(
            row, event.turn_number, event.action_order, event.created_at,
        ):
            continue
        payload = loads_json(row.payload_json, {})
        fact = payload.get("completed_use") if isinstance(payload, dict) else None
        if not isinstance(fact, dict):
            continue
        element = canonical_element_type(fact.get("element"))
        count = fact.get("count")
        if element not in ELEMENT_ALIASES.values() or type(count) is not int or count < 1:
            continue
        source = payload.get("action_event_id")
        if source and source != row.event_id:
            root = db.get(BattleEvent, source)
            if not root or root.is_voided or root.deleted_at or root.battle_id != event.battle_id:
                continue
        counts[element] += count
    return tuple(ElementUses(element=k, count=v) for k, v in sorted(counts.items()))


def _history_hp(
    db: Session, event: BattleEvent, state: BattleElfState, percent: int, *, initial: bool,
) -> dict:
    """精确生命按已有规则取整。只有百分比的敌方保留百分比，不猜最大生命。"""
    executor = EffectOperationExecutor(db)
    kind = "manual_set" if initial else "heal"
    if state.current_hp_value is not None and (maximum := executor._max_hp(state)):
        before = state.current_hp_value
        amount = maximum * percent // 100
        after = executor._apply_hp_resource_change(state, kind, amount, "value")
        unit = "value"
    else:
        before = state.current_hp_percent
        if not initial and before is None:
            return dict(phase="entry", status="unknown", reason="缺少当前生命百分比")
        after = percent if initial else min(100, before + percent)
        state.current_hp_percent = after
        unit, amount = "percent", percent / 100
    executor._add_resource_event_for_state(
        battle_event=event, state=state, resource_type="hp", change_type=kind,
        value=amount, value_type=unit, before_value=before, after_value=after,
    )
    return dict(
        phase="battle_start" if initial else "entry", side=state.side, elf_id=state.elf_id,
        ability=current_ability(db, state).get("name"), status="executed",
        resource_type="hp", value_type=unit, before_value=before, after_value=after,
    )


def initialize_resources(db: Session, event: BattleEvent) -> list[dict]:
    """双方含场下只在准备结束时初始化一次，入场不重复设置。"""
    results = []
    for state in db.scalars(select(BattleElfState).where(
        BattleElfState.battle_id == event.battle_id, BattleElfState.deleted_at.is_(None),
    )):
        ability = current_ability(db, state)
        resource = initial_resource(str(ability.get("description") or "").strip())
        if resource == "hp_percent":
            results.append(_history_hp(db, event, state, 10, initial=True))
        elif resource == "energy":
            before, state.energy = state.energy, 0
            EffectOperationExecutor(db)._add_resource_event_for_state(
                battle_event=event, state=state, resource_type="energy", change_type="manual_set",
                value=0, value_type="value", before_value=before, after_value=0,
            )
            results.append(dict(
                phase="battle_start", side=state.side, elf_id=state.elf_id,
                ability=ability.get("name"), status="executed", resource_type="energy",
                before_value=before, after_value=0,
            ))
    return results


def enter(
    db: Session, event: BattleEvent, state: BattleElfState, entry_mana: dict[str, int],
) -> list[dict]:
    """每次真实入场只调用一次。记录原技能和槽位，重放使用冻结的结果。"""
    if state.is_defeated or not state.is_active_elf:
        return []
    from app.services import trait_profile_service

    results = trigger(db, event, state, "entry", entry_mana=entry_mana)
    results.extend(trait_profile_service.enter(db, event, state))
    if current_ability(db, state).get("description") == modifier_transfer.MIRROR:
        results.extend(
            dict(row, phase="entry", ability="衡量")
            for row in modifier_transfer.copy_on_entry(EffectOperationExecutor(db), event, state)
        )
    known = loads_json(state.confirmed_skill_ids_json, [])
    if not isinstance(known, list):
        known = []
    for slot, skill in db.execute(
        select(BattleSkillSlot, SkillDefinition)
        .join(SkillDefinition, SkillDefinition.skill_id == BattleSkillSlot.skill_id)
        .where(
            BattleSkillSlot.battle_id == event.battle_id,
            BattleSkillSlot.side == state.side,
            BattleSkillSlot.elf_id == state.elf_id,
            SkillDefinition.deleted_at.is_(None),
            BattleSkillSlot.deleted_at.is_(None),
        )
    ):
        if slot.slot_id.startswith("recommended_skill_slot:") and skill.skill_id not in known:
            continue
        match = re.fullmatch(
            r"造成(?:魔伤|物伤)，每次入场，本技能威力永久\+(\d+)。", skill.raw_description or ""
        )
        if not match:
            continue
        before = slot.current_power if slot.current_power is not None else skill.base_power
        if before is None:
            continue
        slot.current_power = before + int(match[1])
        results.append(
            dict(
                status="executed",
                phase="entry",
                field="current_power",
                slot_id=slot.slot_id,
                skill_id=slot.skill_id,
                before=before,
                after=slot.current_power,
            )
        )
    return results
