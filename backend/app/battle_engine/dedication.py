"""奉献层数的手动确认适配。随机分配不从技能描述或规则文本猜测。"""

from collections.abc import Iterable, Mapping

from pydantic import Field

from app.battle_engine.schema import DedicationKind, DedicationSnapshot, Frozen

DEDICATION_EFFECT_IDS: dict[DedicationKind, str] = {
    "power": "effect_dedication_power",
    "hits": "effect_dedication_hits",
    "poison": "effect_dedication_poison",
    "energy": "effect_dedication_energy",
    "lifesteal": "effect_dedication_lifesteal",
}
DEDICATION_KIND_BY_EFFECT_ID = {value: key for key, value in DEDICATION_EFFECT_IDS.items()}

# 仅接管已核实的完成效果。随机奉献仍使用独立的局内确认事件。
WING_CHOICE = "选择：己方队伍获得1次奉献：连击+1或威力+20。"
REST = "自己回复2能量，己方队伍获得1次奉献：能耗-2。"
COCOON = "自己回复20%生命，己方队伍获得1次奉献：获得10%吸血。"
BIND = "敌方获得2层中毒，获得1次奉献：敌方获得2层中毒。"
FIXED_GAINS = {
    "造成物伤，己方队伍获得1次奉献：威力+20。": "power",
    "造成物伤，2连击。己方队伍获得1次奉献：获得连击数+1。": "hits",
    REST: "energy", COCOON: "lifesteal", BIND: "poison",
}


def completed_gains(text: str, choices: list[dict]) -> list[dict]:
    """确定性奉献统一走技能完成入口，避免假寐额外触发旧的一次性全队减费。"""
    kind = FIXED_GAINS.get(text)
    if text == WING_CHOICE:
        if choices == [{"choice_id": "choice_1", "option_id": "option_1"}]:
            kind = "hits"
        elif choices == [{"choice_id": "choice_1", "option_id": "option_2"}]:
            kind = "power"
        else:
            raise ValueError("振翅需要确认连击或威力奉献")
    if not kind:
        return []
    operations = []
    if text == REST:
        operations.append(dict(op_type="resource_change", resource_type="energy",
                               change_type="gain", target="actor_side", value=2))
    elif text == COCOON:
        operations.append(dict(op_type="resource_change", resource_type="hp", target="actor_side",
                               change_type="heal", value_type="percent", value=0.2))
    elif text == BIND:
        operations.append(dict(op_type="apply_effect", effect_id="effect_poison",
                               target="enemy_side", layers=2))
    operations.append(dict(op_type="apply_effect", effect_id=DEDICATION_EFFECT_IDS[kind],
                           target="actor_side", layers=1))
    return operations


def affected_by_dedication(description: str | None) -> bool:
    """产生奉献的技能不一定受益，按技能自身的受益词条识别。"""
    return "本技能会受奉献影响" in (description or "")


class DedicationBonus(Frozen):
    """已确认的队伍奉献修正。中毒、吸血不计入攻击伤害。"""

    power_add: int = Field(description="奉献提供的技能威力加值")
    hit_count_delta: int = Field(description="固定连击特性覆盖前的额外段数")
    energy_cost_delta: int = Field(description="奉献提供的单次能耗变化")
    poison_layers: int = Field(description="整招成功结束后预计施加的中毒层数")
    lifesteal_percent: int = Field(description="按每段实际伤害计算的吸血百分数")

    @classmethod
    def from_snapshot(cls, snapshot: DedicationSnapshot) -> "DedicationBonus":
        return cls(
            power_add=snapshot.layers("power") * 20,
            hit_count_delta=snapshot.layers("hits"),
            energy_cost_delta=-snapshot.layers("energy") * 2,
            poison_layers=snapshot.layers("poison") * 2,
            lifesteal_percent=snapshot.layers("lifesteal") * 10,
        )

    def skill_modifiers(self) -> dict[str, dict[str, int]]:
        """按来源拆开，供工作台和伤害事件记录各项修正。"""
        return {
            "power": {"power_add": self.power_add},
            "hits": {"hit_count_delta": self.hit_count_delta},
            "energy": {"energy_cost_delta": self.energy_cost_delta},
        }


class DedicationAllocation(Frozen):
    """一次随机奉献实际落到某个奉献种类的层数。"""

    kind: DedicationKind
    layers: int


class RandomDedicationInput(Frozen):
    """局内手动或 OCR 提交的随机奉献结果。"""

    expected_layers: int
    allocations: tuple[DedicationAllocation, ...] = ()
    source: str = "manual"
    confirmed: bool = False

    def validate_complete(self) -> None:
        if not self.confirmed:
            raise ValueError("随机奉献分配尚未确认")
        if not 1 <= self.expected_layers <= 99:
            raise ValueError("随机奉献层数必须在 1 至 99 之间")
        if not self.allocations:
            raise ValueError("随机奉献需要至少一项实际分配")
        if any(item.layers < 1 for item in self.allocations):
            raise ValueError("随机奉献分配层数必须为正数")
        if len({item.kind for item in self.allocations}) != len(self.allocations):
            raise ValueError("随机奉献分配不能重复同一类型")
        if sum(item.layers for item in self.allocations) != self.expected_layers:
            raise ValueError("随机奉献分配总层数与待确认层数不一致")


def merge_dedication(
    snapshot: DedicationSnapshot, allocations: tuple[DedicationAllocation, ...]
) -> DedicationSnapshot:
    """将已确认奉献合并进队伍快照，每类独立封顶 99 层。"""
    values = {item.kind: item.layers for item in snapshot.counts}
    for item in allocations:
        if item.layers < 1:
            raise ValueError("奉献增加层数必须为正数")
        values[item.kind] = min(99, values.get(item.kind, 0) + item.layers)
    return DedicationSnapshot.model_validate(
        {"counts": [{"kind": kind, "layers": layers} for kind, layers in values.items()]}
    )


def apply_random_dedication(
    snapshot: DedicationSnapshot, result: RandomDedicationInput
) -> DedicationSnapshot:
    """只接受玩家或 OCR 已确认的随机结果，未知结果不会静默分配。"""
    result.validate_complete()
    return merge_dedication(snapshot, result.allocations)


def dedication_counts(
    snapshot: DedicationSnapshot | None, result: RandomDedicationInput | None = None
) -> DedicationSnapshot | None:
    """读取可用于预演的快照。未确认的随机输入继续保持未知。"""
    if snapshot is None or result is None:
        return snapshot
    return apply_random_dedication(snapshot, result)


def _field(row: object, key: str) -> object:
    return row.get(key) if isinstance(row, Mapping) else getattr(row, key, None)


def snapshot_from_effects(
    effects: Iterable[object], *, owner_side: str
) -> DedicationSnapshot | None:
    """从当前有效的队伍侧状态读取奉献快照。

    没有任何奉献状态时返回 ``None``，表示尚未确认，而不是确认没有奉献。
    同时支持当前状态实例和事件保存的字典，回放不查询当前层数。
    """
    values: dict[DedicationKind, int] = {}
    for item in effects:
        effect_id = _field(item, "effect_id")
        if not isinstance(effect_id, str) or effect_id not in DEDICATION_KIND_BY_EFFECT_ID:
            continue
        if _field(item, "owner_scope") != "side" or _field(item, "owner_side") != owner_side:
            continue
        if _field(item, "is_active") in (False, 0) or _field(item, "deleted_at"):
            continue
        if _field(item, "remaining_uses") == 0:
            continue
        try:
            layers = int(str(_field(item, "layers") or 0))
        except ValueError:
            continue
        if layers <= 0:
            continue
        kind = DEDICATION_KIND_BY_EFFECT_ID[effect_id]
        values[kind] = min(99, layers)
    if not values:
        return None
    return DedicationSnapshot.model_validate(
        {"counts": [{"kind": kind, "layers": layers} for kind, layers in values.items()]}
    )
