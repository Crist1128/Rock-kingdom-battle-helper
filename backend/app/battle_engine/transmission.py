"""技能槽传动的只读预演。

传动属于回合开始时的槽位排列变化，不能在技能伤害预演中偷偷修改
``Use.slots``。本模块只接受一个冻结快照并返回每一层的排列结果，调用方
确认后再把最终顺序作为新的事实传入后续行动。
"""

import re
from dataclasses import dataclass

from app.battle_engine.schema import TransmissionSlot, TransmissionSnapshot, Use

_SKILL_TRANSMISSION_PATTERN = re.compile(r"(?<!累计)(?<!额外)传动\s*(\d+)")
_ABILITY_TRANSMISSION_PATTERN = re.compile(r"([\d号和或、]+)位技能获得[^。；，]*?传动\s*(\d+)")


def skill_transmission_layers(description: str | None) -> int:
    """读取技能原文直接声明的传动层数，不把条件额外层数当成常驻层数。"""
    if not description:
        return 0
    return sum(int(match.group(1)) for match in _SKILL_TRANSMISSION_PATTERN.finditer(description))


def ability_transmission_layers(description: str | None, slot_index: int) -> int:
    """读取特性按当前槽位授予的传动层数。复杂条件保持不执行。"""
    if not description:
        return 0
    total = 0
    for match in _ABILITY_TRANSMISSION_PATTERN.finditer(description):
        positions = [int(value) - 1 for value in re.findall(r"(\d+)号", match.group(1))]
        if slot_index in positions:
            total += int(match.group(2))
    return total


# 位串按当前槽位 1、2、3、4 排列。值是本层结算后的原位置索引。
# 表格与 roco-showdown 传动指南的 16 种情况保持一致。
_PERMUTATIONS: dict[str, tuple[int, ...]] = {
    "0000": (0, 1, 2, 3),
    "0001": (3, 1, 2, 0),
    "0010": (0, 1, 3, 2),
    "0100": (0, 2, 1, 3),
    "1000": (1, 0, 2, 3),
    "0101": (3, 2, 1, 0),
    "1010": (1, 0, 3, 2),
    "0011": (3, 1, 0, 2),
    "0110": (0, 3, 1, 2),
    "1100": (2, 0, 1, 3),
    "1001": (3, 0, 2, 1),
    "0111": (3, 0, 1, 2),
    "1011": (3, 0, 1, 2),
    "1101": (3, 0, 1, 2),
    "1110": (3, 0, 1, 2),
    "1111": (3, 0, 1, 2),
}


@dataclass(frozen=True)
class TransmissionStep:
    """一层传动后的排列和剩余层数。"""

    layer: int
    mask: str
    before_slot_ids: tuple[str, ...]
    after_slot_ids: tuple[str, ...]
    remaining_layers: tuple[int, ...]


@dataclass(frozen=True)
class TransmissionResult:
    """传动预演结果，不包含任何数据库写入副作用。"""

    initial: TransmissionSnapshot
    final_slots: tuple[TransmissionSlot, ...]
    steps: tuple[TransmissionStep, ...]
    exhausted: bool


def _apply_permutation(slots: list[TransmissionSlot], mask: str) -> list[TransmissionSlot]:
    permutation = _PERMUTATIONS[mask]
    return [slots[index] for index in permutation]


def _apply_fixed_permutation(
    slots: list[TransmissionSlot], fixed_indexes: set[int], mask: str
) -> list[TransmissionSlot]:
    """保持主轴不动，并在其余三个槽位上循环执行同一掩码规则。"""

    movable_indexes = [index for index in range(len(slots)) if index not in fixed_indexes]
    active = [mask[index] == "1" for index in movable_indexes]
    if not any(active):
        return slots

    result = list(slots)
    if all(active):
        for position, index in enumerate(movable_indexes):
            previous = movable_indexes[(position - 1) % len(movable_indexes)]
            result[index] = slots[previous]
        return result

    for start, is_active in enumerate(active):
        previous = (start - 1) % len(active)
        if not is_active or active[previous]:
            continue
        end = start
        while active[(end + 1) % len(active)]:
            end = (end + 1) % len(active)
        destination = (end + 1) % len(active)
        result[movable_indexes[start]] = slots[movable_indexes[destination]]
        current = start
        while True:
            result[movable_indexes[(current + 1) % len(active)]] = slots[movable_indexes[current]]
            if current == end:
                break
            current = (current + 1) % len(active)
    return result


def preview_transmission(
    snapshot: TransmissionSnapshot, *, max_layers: int = 99
) -> TransmissionResult:
    """按指南逐层结算四个技能槽的传动。

    ``locked`` 槽位或主轴会保持原位置，其余三个槽位按模拟器公开的三槽
    循环规则独立结算。无主轴快照按指南的 16 种排列结算。
    """

    slots = list(snapshot.slots)
    locked_indexes = {index for index, slot in enumerate(slots) if slot.locked}
    if snapshot.main_axis_slot_id:
        locked_indexes.add(
            next(i for i, slot in enumerate(slots) if slot.slot_id == snapshot.main_axis_slot_id)
        )
    for index in locked_indexes:
        slots[index] = slots[index].model_copy(update={"layers": 0})

    steps: list[TransmissionStep] = []
    for layer in range(1, max_layers + 1):
        mask = "".join(
            "1" if slot.layers > 0 and index not in locked_indexes else "0"
            for index, slot in enumerate(slots)
        )
        if mask == "0000":
            return TransmissionResult(snapshot, tuple(slots), tuple(steps), True)
        before = tuple(slot.slot_id for slot in slots)
        slots = [
            slot.model_copy(update={"layers": max(0, slot.layers - 1)}) if bit == "1" else slot
            for slot, bit in zip(slots, mask, strict=True)
        ]
        slots = (
            _apply_fixed_permutation(slots, locked_indexes, mask)
            if locked_indexes
            else _apply_permutation(slots, mask)
        )
        steps.append(
            TransmissionStep(
                layer=layer,
                mask=mask,
                before_slot_ids=before,
                after_slot_ids=tuple(slot.slot_id for slot in slots),
                remaining_layers=tuple(slot.layers for slot in slots),
            )
        )
    return TransmissionResult(snapshot, tuple(slots), tuple(steps), False)


def apply_transmission_to_use(use: Use, result: TransmissionResult) -> Use:
    """将已确认的最终槽位顺序套回行动快照，保持技能槽 ID 和技能强化归属。

    这是纯函数辅助，不会修改传入对象。没有传动步骤时直接返回原快照。
    """

    if not result.steps:
        return use
    by_id = {slot.slot_id: slot for slot in use.slots}
    reordered = tuple(by_id[slot.slot_id] for slot in result.final_slots if slot.slot_id in by_id)
    if len(reordered) != len(use.slots):
        raise ValueError("传动结果与行动技能槽不一致")
    return use.model_copy(update={"slots": reordered})
