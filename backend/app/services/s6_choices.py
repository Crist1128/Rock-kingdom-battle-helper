"""S6 随机结果与主动选择。只发布本机可执行的结果，重放使用保存的实际变更。"""

from collections import Counter
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.dedication import DEDICATION_EFFECT_IDS
from app.battle_engine.s6_catalog import reviewed
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import EffectDefinition, SkillDefinition
from app.schemas.rule_preview import SkillChoicesOut
from app.utils.json import dumps_json

RANDOM = {
    "power": ("威力 +10", "effect_skill_power_up_layered"),
    "hits": ("连击 +1", "effect_hit_count_up_layered"),
    "energy": ("能耗 −1", "effect_energy_cost_down_layered"),
}
NAMES = ("薄纱环", "测不准原理", "超声波", "群飞", "迁飞扩散", "焚尽")


def marks(db: Session) -> dict[str, tuple[str, bool]]:
    return {
        row.effect_id: (row.effect_name, row.polarity == "positive")
        for row in db.scalars(
            select(EffectDefinition)
            .where(
                EffectDefinition.deleted_at.is_(None),
                EffectDefinition.owner_scope == "side",
                EffectDefinition.category == "mark",
                EffectDefinition.polarity.in_(
                    ("positive", "negative"),
                ),
            )
            .order_by(EffectDefinition.effect_id)
        )
    }


def options(db: Session, skill: SkillDefinition) -> SkillChoicesOut | None:
    name = reviewed(skill)
    if name in ("群飞", "迁飞扩散", "焚尽"):
        choices = []
    elif name == "测不准原理":
        choices = [
            dict(id=f"random_{i}", options=[dict(id=k, label=v[0]) for k, v in RANDOM.items()])
            for i in range(1, 4)
        ]
    elif name == "薄纱环":
        pool = marks(db)
        if not pool:
            return None
        choices = [
            dict(
                id="mark",
                options=[
                    dict(id=k, label=("我方 · " if own else "敌方 · ") + label)
                    for k, (label, own) in pool.items()
                ],
            )
        ]
    elif name == "超声波":
        choices = [
            dict(
                id="ultrasound",
                options=[
                    dict(id="discount", label="本次能耗 −1"),
                    dict(id="permanent", label="应对防御成功时改为永久威力 +20"),
                ],
            )
        ]
    else:
        return None
    return SkillChoicesOut(
        status="available",
        skill_id=skill.skill_id,
        season="S6",
        version="nrc.20261231",
        fingerprint=sha256(dumps_json([skill.skill_id, choices]).encode()).hexdigest(),
        choices=choices,
    )


def selection(data: dict, key: str) -> str | None:
    return next(
        (
            item.get("option_id")
            for item in data.get("choices") or []
            if isinstance(item, dict) and item.get("choice_id") == key
        ),
        None,
    )


def allocations(data: dict) -> dict[str, int]:
    result = {}
    for key in DEDICATION_EFFECT_IDS:
        value = selection(data, "redistribute_" + key)
        if value is not None:
            if not isinstance(value, str) or not value.isdecimal() or not 0 <= int(value) <= 99:
                raise ValueError("奉献分配每项须为 0 至 99 的整数")
            result[key] = int(value)
    return result


def random_result(db: Session, name: str, data: dict) -> dict:
    if name == "薄纱环":
        key = selection(data, "mark")
        pool = marks(db)
        if key in pool:
            return dict(result=[(key, 1, pool[key][1])])
    elif name == "测不准原理":
        rolls = [selection(data, f"random_{i}") for i in range(1, 4)]
        if all(key in RANDOM for key in rolls):
            return dict(result=[(RANDOM[key][1], n, True) for key, n in Counter(rolls).items()])
    return {}


def redistribute(executor, event: BattleEvent, counts: dict, *, replace: bool) -> list[dict]:
    """群飞在同一事务内校验总层数再移除旧分配。迁飞扩散仅追加三层。"""
    rows = list(
        executor.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == event.battle_id,
                BattleEffectInstance.owner_side == event.actor_side,
                BattleEffectInstance.owner_scope == "side",
                BattleEffectInstance.is_active.is_(True),
                BattleEffectInstance.deleted_at.is_(None),
                BattleEffectInstance.effect_id.in_(DEDICATION_EFFECT_IDS.values()),
            )
        )
    )
    expected = sum(r.layers for r in rows) if replace else 3
    if not counts:
        return [
            dict(
                status="unknown" if expected else "skipped",
                reason="待确认奉献分配",
                expected_layers=expected,
            )
        ]
    if sum(counts.values()) != expected:
        raise ValueError(f"本次奉献分配总数应为 {expected} 层")
    ops = []
    if replace:
        ops.extend(
            dict(op_type="remove_effect", target="actor_side", effect_id=r.effect_id) for r in rows
        )
    for key, amount in counts.items():
        if not amount:
            continue
        effect_id = DEDICATION_EFFECT_IDS[key]
        definition = executor.db.get(EffectDefinition, effect_id)
        if not definition or definition.deleted_at or definition.owner_scope != "side":
            raise ValueError("奉献状态定义缺失，保留原分配")
        if definition.max_layers and amount > definition.max_layers:
            raise ValueError("单项奉献层数超出上限，请核对分配")
        ops.append(
            dict(op_type="apply_effect", target="actor_side", effect_id=effect_id, layers=amount)
        )
    return executor.execute_operations_for_event(event, ops)
