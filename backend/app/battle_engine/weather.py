"""使用历史快照预演天气结算。替换先于原状态免疫，每个真实回合只扣一次时长。"""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from app.battle_engine.compiler import Program
from app.battle_engine.mechanisms import Change, ReplaceWeatherEffect
from app.battle_engine.schema import Frozen, Identifier, Key
from app.core.enums import Side
from app.services.data_packages.archive import digest, encode


class ActiveTarget(Frozen):
    elf_id: Identifier
    form_id: Identifier | None = None
    immune_to_original: bool | None = Field(default=None, strict=True)


class WeatherInput(Frozen):
    battle_id: Identifier
    snapshot_id: Identifier
    instance_id: Identifier
    turn: int = Field(strict=True, ge=0)
    remaining: int = Field(strict=True, gt=0)
    weather_id: Key
    original_id: Key
    layers: int = Field(strict=True, gt=0)
    friendly: ActiveTarget
    enemy: ActiveTarget


@dataclass(frozen=True)
class WeatherTarget:
    side: Side
    elf_id: str
    owner_scope: Literal["elf", "side", "unknown"]
    change: Change | None
    reason: str


@dataclass(frozen=True)
class WeatherPlan:
    key: str
    remaining: int
    targets: tuple[WeatherTarget, ...]
    duplicate: bool = False


def _target(
    program: Program,
    data: WeatherInput,
    side: Side,
    target: ActiveTarget,
    other: ActiveTarget,
) -> WeatherTarget:
    candidates = [
        item
        for item in program.branches
        if isinstance(item.mechanism, ReplaceWeatherEffect)
        and item.mechanism.weather_id == data.weather_id
        and item.mechanism.original_id == data.original_id
    ]
    if candidates and other.form_id is None:
        return WeatherTarget(side, target.elf_id, "unknown", None, "缺少对方当时的形态")
    replacements = [item for item in candidates if other.form_id in item.definition.elf_ids]
    if len(replacements) > 1:
        return WeatherTarget(side, target.elf_id, "unknown", None, "多条天气替换规则冲突")
    if replacements:
        rule = replacements[0]
        return WeatherTarget(
            side, target.elf_id, "side", rule.mechanism.propose(None, None), rule.definition.id
        )
    if target.immune_to_original is None:
        return WeatherTarget(side, target.elf_id, "unknown", None, "原状态免疫未知")
    if target.immune_to_original:
        return WeatherTarget(side, target.elf_id, "elf", None, "免疫原状态")
    return WeatherTarget(
        side,
        target.elf_id,
        "elf",
        Change(data.original_id, data.layers, "requested_layers"),
        data.weather_id,
    )


def plan_weather(
    program: Program,
    data: WeatherInput,
    applied: frozenset[str] = frozenset(),
    *,
    repeats: int = 1,
) -> WeatherPlan:
    """同一对局、天气实例和回合的重复请求不再触发，也不重复减少时长。"""
    if type(repeats) is not int or not 0 <= repeats <= 3:
        raise ValueError("天气触发次数需要在 0 至 3 之间")
    key = digest(encode([data.battle_id, data.instance_id, data.turn, "weather_turn_end"]))
    if key in applied:
        return WeatherPlan(key, data.remaining, (), duplicate=True)
    targets = (
        _target(program, data, Side.SELF, data.friendly, data.enemy),
        _target(program, data, Side.ENEMY, data.enemy, data.friendly),
    )
    return WeatherPlan(key, data.remaining - 1, targets * repeats)
