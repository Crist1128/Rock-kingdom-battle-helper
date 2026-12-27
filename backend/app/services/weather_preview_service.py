"""对原系统的历史快照进行只读适配，禁止用当前对局或当前图鉴补历史。"""

import json

from app.battle_engine.weather import ActiveTarget, WeatherInput
from app.models.effect import BattleEffectSnapshot


def weather_input(
    snapshot: BattleEffectSnapshot,
    *,
    weather_id: str,
    frozen_rule: dict,
    friendly: ActiveTarget,
    enemy: ActiveTarget,
) -> WeatherInput | None:
    """只接受当时记录的双方天气规则和上场对象。被其他天气替换或到期后不再触发。"""
    if (
        snapshot.self_active_elf_id != friendly.elf_id
        or snapshot.enemy_active_elf_id != enemy.elf_id
    ):
        raise ValueError("上场目标与事件快照不符")
    if (
        frozen_rule.get("settlement_type") != "end_turn"
        or frozen_rule.get("operation") != "apply_effect"
        or frozen_rule.get("target") != "both_active_elves"
    ):
        raise ValueError("不支持的天气结算类型")
    effects = json.loads(snapshot.full_snapshot_json or "null")
    if not isinstance(effects, list) or not all(isinstance(e, dict) for e in effects):
        raise ValueError("缺少完整状态快照")
    field = [
        e
        for e in effects
        if e.get("owner_scope") == "field" and e.get("category") == "weather" and e.get("is_active")
    ]
    if len(field) > 1:
        raise ValueError("快照存在天气冲突")
    if not field or field[0].get("effect_id") != weather_id:
        return None
    source = field[0]
    if source.get("battle_id") != snapshot.battle_id:
        raise ValueError("天气实例所属战斗不符")
    if source.get("remaining_turns") == 0:
        return None
    return WeatherInput(
        battle_id=snapshot.battle_id,
        snapshot_id=snapshot.snapshot_id,
        instance_id=source.get("instance_id"),
        turn=snapshot.turn_number,
        remaining=source.get("remaining_turns"),
        weather_id=weather_id,
        original_id=frozen_rule.get("effect_id"),
        layers=frozen_rule.get("layers"),
        friendly=friendly,
        enemy=enemy,
    )
