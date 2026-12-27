"""按实际取得的顺序重建速度修正，同一状态的多次叠层也可与其他加成穿插。"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, EffectChangeEvent


def ordered_speed_steps(
    db: Session, sources: list[tuple[BattleEffectInstance, str, Decimal, bool]],
) -> tuple[list[dict], list[str]]:
    """仅百分比与其它操作共存时需读取变更顺序。只使用当前存活实例的有效变化。"""
    if not sources:
        return [], []
    changes = {}
    needs_order = any(percent for _, _, _, percent in sources)
    if needs_order:
        rows = db.scalars(
            select(EffectChangeEvent)
            .join(BattleEvent, BattleEvent.event_id == EffectChangeEvent.battle_event_id)
            .where(
                EffectChangeEvent.effect_instance_id.in_([s[0].instance_id for s in sources]),
                BattleEvent.battle_id == sources[0][0].battle_id,
                BattleEvent.is_voided.is_(False), BattleEvent.deleted_at.is_(None),
            ).order_by(EffectChangeEvent.created_at, EffectChangeEvent.event_id)
        )
        for change in rows:
            changes.setdefault(change.effect_instance_id, []).append(change)
    steps = []
    unknown = []
    for effect, name, unit, percent in sources:
        history = changes.get(effect.instance_id, [])
        parts = []
        for change in history:
            delta = (change.layers_after or 0) - (change.layers_before or 0)
            if delta > 0:
                parts.append([change.created_at, delta])
            while delta < 0 and parts:
                removed = min(-delta, parts[-1][1])
                parts[-1][1] -= removed
                delta += removed
                if not parts[-1][1]:
                    parts.pop()
        if sum(count for _, count in parts) != effect.layers:
            if needs_order and len(sources) > 1:
                unknown.append("speed_history_incomplete:" + effect.effect_id)
            parts = [(effect.created_at, effect.layers)]
        for stamp, count in parts:
            steps.append(dict(
                stamp=stamp.replace(tzinfo=None), effect_id=effect.effect_id,
                effect_name=name, layers=count, unit=unit, percent=percent,
            ))
    return sorted(steps, key=lambda item: item["stamp"]), unknown


def apply_speed_steps(base: int, steps: list[dict]) -> tuple[int, list[dict]]:
    """每次百分比获得都按当时的速度计算并舍去小数。每套性格单独重算。"""
    speed = base
    items = []
    for step in steps:
        before = speed
        if step["percent"]:
            for _ in range(step["layers"]):
                speed = int(speed * (1 + step["unit"]))
        else:
            speed += int(step["unit"] * step["layers"])
        items.append(dict(
            effect_id=step["effect_id"], effect_name=step["effect_name"],
            layers=step["layers"], value=speed - before,
        ))
    return speed - base, items
