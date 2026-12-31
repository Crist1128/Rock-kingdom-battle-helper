"""只依赖本次出招前状态的单一条件。试算与实录共用同一个规则规划器。"""

from sqlalchemy.orm import Session

from app.battle_engine.compiler import Program
from app.battle_engine.planner import plan
from app.battle_engine.schema import Definition, Slot, Use
from app.calculation.attack_damage import apply_current_attack
from app.calculation.formula_context import DamageFormulaContext
from app.calculation.switch_events import opponent_switched
from app.models.battle import BattleElfState
from app.models.event import BattleEvent
from app.models.static import EffectDefinition
from app.services.buff_service import protected_buff

Item = tuple[str, Program, Definition]


def supplement_facts(db: Session, event: BattleEvent, kind: str, actor: BattleElfState | None,
                effects: list) -> dict:
    if kind == "opponent_switched":
        return dict(opponent_switched=opponent_switched(db, event))
    if kind != "debuff" or not actor:
        return {}
    # 和落井下毒的精灵负面范围一致，阵营印记、特性与其它精灵不计数。
    total = 0
    for row in effects:
        if (row.owner_scope != "elf" or row.owner_side != actor.side
                or row.owner_elf_id != actor.elf_id or row.deleted_at or not row.is_active):
            continue
        definition = db.get(EffectDefinition, row.effect_id)
        if not definition or definition.deleted_at:
            return dict(debuff_layers=None)
        if definition.polarity == "negative" and not protected_buff(definition):
            total += row.layers
    return dict(debuff_layers=total)


def prepare(db: Session, event: BattleEvent, item: Item, elves: list, effects: list,
            *, target: BattleElfState | None = None) -> dict:
    """从已有批量结果取事实。历史重放不走此入口，直接校验原 rule_input。"""
    actor = next((e for e in elves if not e.deleted_at and e.side == event.actor_side
                  and e.elf_id == event.actor_elf_id), None)
    if target is None:
        target = next((e for e in elves if not e.deleted_at and e.side != event.actor_side
                       and e.is_active_elf and not e.is_defeated), None)
    params = item[2].branches[0].params
    if item[2].branches[0].operation == "current_cost":
        return evaluate(item, {})
    kind = params["condition"]["kind"]
    supplement = supplement_facts(db, event, kind, actor, effects)
    active = [r for r in effects if r.is_active and not r.deleted_at]
    facts = dict(
        actor_hp_percent=actor.current_hp_percent if actor else None,
        opponent_hp_percent=target.current_hp_percent if target else None,
        defeated_opponents=sum(1 for e in elves if e.side != event.actor_side
                               and not e.deleted_at and e.is_defeated),
        weather=[r.effect_id for r in active if r.owner_scope == "field"
                 and r.category == "weather"],
        opponent_marks=[dict(effect_id=r.effect_id, layers=r.layers) for r in active
                        if r.owner_scope == "side" and r.category == "mark"
                        and r.owner_side == target.side] if target else None,
        **supplement,
    )
    return evaluate(item, dict(
        conditions=facts,
        opponent_id=target.elf_id if target else None,
        opponent_energy=target.energy if target else None,
        opponent_effects=[dict(effect_id=r.effect_id, layers=r.layers) for r in active
                          if r.owner_scope == "elf" and r.owner_side == target.side
                          and r.owner_elf_id == target.elf_id] if target else None,
    ))


def evaluate(item: Item, frozen: dict) -> dict:
    """单分支只修改本次费用、段数或威力，永远不生成永久槽位操作。"""
    group, program, definition = item
    branch = definition.branches[0]
    if branch.operation == "current_cost":
        value = int(branch.params["cost"])
        return dict(
            group=group, version=program.rules.version, fingerprint=program.fingerprint,
            skill_id=definition.id, choices=[], operations=[], field="energy",
            label=definition.name, modifier=dict(mode="current_set", value=value),
            current_attack=None, fixed_cost=value, unknown=[],
        )
    field = branch.params["field"]
    slot = Slot(slot_id="current", skill_id=definition.id, confirmed=True)
    use = Use(
        battle_id="current", action_id="current", side="self", actor_id="actor",
        form_id="actor", used_slot=slot.slot_id, slots=(slot,), confirmed=True,
        skill_completion="completed", conditions=frozen.get("conditions"),
        opponent_id=frozen.get("opponent_id"), opponent_energy=frozen.get("opponent_energy"),
        opponent_effects=frozen.get("opponent_effects"),
    )
    decision, = plan(program, use).decisions
    change = decision.change
    modifier = dict(mode=change.unit, value=change.value) if change else None
    return dict(group=group, version=program.rules.version, fingerprint=program.fingerprint,
                skill_id=definition.id, choices=[], operations=[], field=field,
                label=definition.name, modifier=modifier,
                current_attack=modifier if field == "power" else None,
                fixed_cost=None,
                unknown=[decision.reason] if decision.status in {"unknown", "conflict"} else [])


def cost_modifier(current: dict) -> dict:
    if current.get("fixed_cost") is not None:
        value = int(current["fixed_cost"])
        return dict(
            energy_cost_delta=0, fixed_cost=value,
            items=[dict(source=current["label"], fixed_cost=value, status="resolved")],
        )
    change = current["modifier"]
    delta = -change["value"] if change else 0
    items = []
    if change or current["unknown"]:
        items.append(dict(source=current["label"], energy_cost_delta=delta,
                          status="unknown" if current["unknown"] else "resolved"))
    return dict(energy_cost_delta=delta, items=items)


def hits(base: int, current: dict) -> int:
    change = current["modifier"]
    if not change or current["field"] != "hits":
        return base
    if change["mode"] == "current_multiply":
        return base * change["value"]
    return base + change["value"]


def apply_power(context: DamageFormulaContext, current: dict) -> None:
    if change := current.get("current_attack"):
        apply_current_attack(context, change)
        context.rule_resolution_details["followup_source"] = current["label"]
