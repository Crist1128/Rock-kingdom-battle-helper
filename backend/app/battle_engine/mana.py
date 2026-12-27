"""队伍魔力规则。击败方看直接伤害，力竭方看伤害归属，二者独立。"""

import re
from dataclasses import dataclass

MAX_MANA = 4
EXTRA_LOSS = "被敌方精灵击败时，自己额外损失1点魔力。"
RANSOM = "击败敌方精灵时，敌方额外损失1点魔力。" + EXTRA_LOSS


@dataclass(frozen=True)
class ManaLoss:
    base: int = 1
    victim_modifier: int = 0
    attacker_modifier: int = 0

    @property
    def amount(self) -> int:
        return self.base + self.victim_modifier + self.attacker_modifier


def defeat_loss(
    victim: str,
    attacker: str = "",
    *,
    hostile: bool = False,
    direct: bool = False,
) -> ManaLoss:
    """御驾亲征固定扣四点。诈死与双方的额外损失可相加抵消。"""
    if victim.endswith("力竭时扣除4魔力。"):
        return ManaLoss(base=MAX_MANA)
    return ManaLoss(
        victim_modifier=(
            -1
            if victim == "自己力竭时，少损失1点魔力。"
            else int(hostile and victim.endswith(EXTRA_LOSS))
        ),
        attacker_modifier=int(hostile and direct and attacker == RANSOM),
    )


def entry_gate(text: str, side: str) -> tuple[str, int, str, int] | None:
    """只在入场时检查一次，返回被检查队伍、魔力要求、受保护的属性与层数。"""
    match = re.fullmatch(r"入场时，若(自己|敌方)魔力值为(\d+)，自己获得(双攻|双防)\+(\d+)%。", text)
    if not match or int(match[4]) % 10:
        return None
    if match[1] == "敌方":
        side = "enemy" if side == "self" else "self"
    stat = "dual_attack" if match[3] == "双攻" else "dual_defense"
    return side, int(match[2]), stat, int(match[4]) // 10
