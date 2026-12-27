"""奉献层数的手动确认适配。随机分配不从技能描述或规则文本猜测。"""

from collections.abc import Iterable

from app.battle_engine.schema import DedicationKind, DedicationSnapshot, Frozen

DEDICATION_EFFECT_IDS: dict[DedicationKind, str] = {
    "power": "effect_dedication_power",
    "hits": "effect_dedication_hits",
    "poison": "effect_dedication_poison",
    "energy": "effect_dedication_energy",
    "lifesteal": "effect_dedication_lifesteal",
}
DEDICATION_KIND_BY_EFFECT_ID = {value: key for key, value in DEDICATION_EFFECT_IDS.items()}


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


def snapshot_from_effects(
    effects: Iterable[object], *, owner_side: str
) -> DedicationSnapshot | None:
    """从当前有效的队伍侧状态读取奉献快照。

    没有任何奉献状态时返回 ``None``，表示尚未确认，而不是确认没有奉献。
    这样可以避免把局外未知结果误当成零层数。调用方应只传入有效状态实例。
    """
    values: dict[DedicationKind, int] = {}
    for item in effects:
        effect_id = getattr(item, "effect_id", None)
        if effect_id not in DEDICATION_KIND_BY_EFFECT_ID:
            continue
        if getattr(item, "owner_scope", None) != "side":
            continue
        if getattr(item, "owner_side", None) != owner_side:
            continue
        kind = DEDICATION_KIND_BY_EFFECT_ID[effect_id]
        values[kind] = min(99, int(getattr(item, "layers", 0)))
    if not values:
        return None
    return DedicationSnapshot.model_validate(
        {"counts": [{"kind": kind, "layers": layers} for kind, layers in values.items()]}
    )
