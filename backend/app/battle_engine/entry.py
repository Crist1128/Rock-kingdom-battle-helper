"""入场类特性以完整语句提取，规则包和当前工作台共用。"""

import re


def entry_attack_bonus(description: str | None) -> tuple[str, int] | None:
    match = re.fullmatch(r"入场首回合，获得(物攻|魔攻)\+(\d+)%。", str(description or "").strip())
    if match:
        return ("physical_attack" if match[1] == "物攻" else "magic_attack", int(match[2]))
    return None
