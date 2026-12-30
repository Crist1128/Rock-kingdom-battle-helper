"""实际等级与特性。面板和公式使用同一个等级，不在结算时二次增加初始等级。"""

from decimal import Decimal

DRAGON = "恶龙的奢望"
WISH = "圣龙的心愿"
GUARD = "圣龙的守护"


def initial_level(ability: dict) -> int:
    return 99 if ability.get("name") == DRAGON else 60


def vulnerability(ability: dict, level: int) -> Decimal:
    if level < 80:
        if ability.get("name") == DRAGON:
            return Decimal("1.4")
        if ability.get("name") in {WISH, GUARD}:
            return Decimal("1.3")
    return Decimal(1)


def guard_bonus(side: str, elf_id: str, peak: int) -> dict:
    """物攻专属的特性贡献，不写入可清除的普通增益。"""
    return dict(
        role="attacker", side=side, elf_id=elf_id, source=GUARD,
        stat="physical_attack", status="resolved", percent=max(0, peak - 60) * 5,
        facts={"peak_level": peak},
    )
