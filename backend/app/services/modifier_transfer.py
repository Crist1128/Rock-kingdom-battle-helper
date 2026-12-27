"""普通增减益与阵营印记的操作。先冻结双方可操作实例，再按原事件写入变化。"""

from typing import TYPE_CHECKING

from sqlalchemy import select

from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition
from app.services.buff_service import ordinary_modifier, protected_buff
from app.services.entry_service import current_ability
from app.services.return_service import active_states
from app.utils.json import loads_json

if TYPE_CHECKING:
    from app.services.effect_operation_executor import EffectOperationExecutor

MIRROR = "入场时，复制敌方的增益。在场时，若敌方获得增益自己也会获得。"
SWAP = "与敌方交换增益和减益。"
CAKE = "驱散自己的减益，自己的增益翻倍。"
REVERSE = "敌方的属性增益变为对应的属性减益。"
WING = "造成物伤，驱散敌方所有印记，应对状态：改为偷取印记。"
STEAL = "造成魔伤，偷取敌方1层印记。"
CLEAN = "造成魔伤，驱散敌方5层增益。"
DISSOLVE = "减伤90%，应对攻击：驱散敌方1种增益。"
EGG = "减伤60%，应对攻击：驱散敌方所有增益。"
HANDLED = {SWAP, CAKE, REVERSE, WING, STEAL, CLEAN, DISSOLVE, EGG}


def _rows(
    executor: "EffectOperationExecutor", state: BattleElfState, *,
    marks: bool = False, all_negative: bool = False,
):
    """默认取普通增减益，可选精灵负面异常或阵营印记，三种范围不混用。"""
    inst = BattleEffectInstance
    rows = executor.db.execute(
        select(inst, EffectDefinition)
        .join(EffectDefinition, inst.effect_id == EffectDefinition.effect_id)
        .where(
            inst.battle_id == state.battle_id, inst.is_active.is_(True), inst.layers > 0,
            inst.owner_side == state.side, inst.deleted_at.is_(None),
            inst.owner_scope == ("side" if marks else "elf"),
            EffectDefinition.deleted_at.is_(None),
        ).order_by(inst.created_at, inst.instance_id)
    )
    return [
        (row, definition, row.layers) for row, definition in rows
        if (definition.category == "mark" if marks else
            row.owner_elf_id == state.elf_id and (
                definition.polarity == "negative" and not protected_buff(definition)
                if all_negative else ordinary_modifier(definition)
            ))
    ]


def _grant(source: BattleEffectInstance, side: str, count: int, *, mirror: bool = False):
    return dict(
        op_type="apply_effect", effect_id=source.effect_id, target=side, layers=count,
        remaining_turns=source.remaining_turns, remaining_uses=source.remaining_uses,
        mirror_copy=mirror,
    )


def copy_on_entry(
    executor: "EffectOperationExecutor", event: BattleEvent, actor: BattleElfState,
) -> list[dict]:
    states = active_states(executor.db, executor.db.get(Battle, event.battle_id))
    other = states.get("enemy" if actor.side == "self" else "self")
    if not other:
        return []
    return executor.execute_operations_for_event(event, [
        _grant(row, actor.side, count, mirror=True)
        for row, definition, count in _rows(executor, other)
        if definition.polarity == "positive"
    ])


def mirror_gain(
    executor: "EffectOperationExecutor", event: BattleEvent, row: BattleEffectInstance,
    definition: EffectDefinition, before: int | None,
) -> dict | None:
    """只复制实际新增量。复制派生的增益不再次触发衡量。"""
    delta = row.layers - (before or 0)
    if delta <= 0 or definition.polarity != "positive" or not ordinary_modifier(definition):
        return None
    states = active_states(executor.db, executor.db.get(Battle, event.battle_id))
    holder = states.get(row.owner_side)
    other = states.get("enemy" if row.owner_side == "self" else "self")
    if not holder or holder.elf_id != row.owner_elf_id or not other:
        return None
    if current_ability(executor.db, other).get("description") != MIRROR:
        return None
    context = BattleEvent(
        event_id=event.event_id, battle_id=event.battle_id, turn_number=event.turn_number,
        event_type=event.event_type, actor_side=other.side, actor_elf_id=other.elf_id,
    )
    op = _grant(row, other.side, delta, mirror=True)
    result = executor.execute_operations_for_event(context, [op])[0]
    return dict(result, ability="衡量", copied_from=row.instance_id)


def transfer_skill(
    executor: "EffectOperationExecutor", event: BattleEvent, text: str,
) -> list[dict]:
    """已核实技能整条替代旧操作。不能确定的多选或应对不提前删除任何状态。"""
    facts = loads_json(event.payload_json, {}) or {}
    battle = executor.db.get(Battle, event.battle_id)
    states = active_states(executor.db, battle)
    actor = states.get(event.actor_side)
    other = states.get("enemy" if event.actor_side == "self" else "self")
    if (
        not actor or actor.elf_id != event.actor_elf_id or not event.skill_confirmed
        or battle.turn_number != event.turn_number or event.is_voided
        or facts.get("skill_completion") in ("unknown", "interrupted")
        or facts.get("hit_result") in ("missed", "blocked", "unknown")
    ):
        return [dict(status="skipped", reason="unconfirmed_modifier_action")]
    run = executor.execute_operations_for_event
    if text == CAKE:
        return run(event, [
            dict(op_type="clear_effects", target="actor_side", polarity="negative"),
            dict(op_type="multiply_layers_by_polarity", target="actor_side",
                 polarity="positive", multiplier=2),
        ])
    if not other or (event.target_side == other.side and event.target_elf_id
                     and event.target_elf_id != other.elf_id):
        return [dict(status="unknown", reason="missing_modifier_target")]
    if text in (EGG, DISSOLVE):
        return run(event, [dict(
            op_type="clear_effects", target="enemy_side", polarity="positive",
            condition="response_attack_success", require_single_kind=text == DISSOLVE,
        )])
    marks = text in (WING, STEAL)
    sources = _rows(executor, other, marks=marks)
    incoming = []
    removed = []
    if text == SWAP:
        # 先移空双方，再同时授予，防止同名层合并后被第二次移走。
        for side, rows in ((other.side, _rows(executor, actor)), (actor.side, sources)):
            for row, _, layers in rows:
                removed.append((row, layers))
                incoming.append(_grant(row, side, layers))
    elif text == REVERSE:
        for row, definition, layers in sources:
            if definition.category != "stat_modifier" or definition.polarity != "positive":
                continue
            key = row.effect_id.replace("_up_layered", "_down_layered")
            target = executor.db.get(EffectDefinition, key)
            if not target or target.deleted_at or target.polarity != "negative":
                return [dict(status="unknown", reason="missing_negative_pair", effect_id=key)]
            removed.append((row, layers))
            incoming.append(dict(op_type="apply_effect", target=other.side,
                                 effect_id=key, layers=layers))
    else:
        if text == CLEAN:
            sources = [r for r in sources if r[1].polarity == "positive"]
        if text in (STEAL, CLEAN):
            limit = 1 if marks else 5
            if len(sources) > 1 and sum(r[2] for r in sources) > limit:
                return [dict(status="unknown", reason="confirm_removed_layers",
                             candidates=[r[0].instance_id for r in sources], limit=limit)]
        else:
            response = executor._condition_result(event, "response_status_success")
            if response == "unknown" and sources:
                return [dict(status="unknown", reason="confirm_wing_response")]
        for row, _, layers in sources:
            count = min(layers, limit) if text in (STEAL, CLEAN) else layers
            removed.append((row, count))
            if text == STEAL or (text == WING and response == "matched"):
                incoming.append(_grant(row, actor.side, count))
    if not removed:
        return [dict(status="skipped", reason="no_matching_effects")]
    clear = dict(op_type="clear_effect_layers", target="field", selected_effect_instance_layers=[
        dict(instance_id=row.instance_id, layers=count) for row, count in removed
    ])
    return run(event, [clear, *incoming])
