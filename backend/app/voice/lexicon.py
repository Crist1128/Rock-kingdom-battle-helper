"""语音 ASR 常见领域词归一表。

该表是可审阅的确定性规则，优先于大模型，避免把 DeepSeek 生成的自由文本直接当作实体 ID。
"""

ALIASES: dict[str, str] = {
    "火狗": "音速犬",
    "翼王": "圣羽翼王",
    "剩余一网": "圣羽翼王",
    "圣羽一王": "圣羽翼王",
    "法攻": "魔攻",
    "魔法攻击": "魔攻",
    "物理攻击": "物攻",
    "物理防御": "物防",
    "魔法防御": "魔防",
    "加物理攻击": "加物攻",
    "加魔法攻击": "加魔攻",
    "加速度": "加速度",
}

STAT_ALIASES = {
    "物攻": "physical_attack",
    "魔攻": "magic_attack",
    "物防": "physical_defense",
    "魔防": "magic_defense",
    "速度": "speed",
    "生命": "hp",
    "血量": "hp",
}


def normalize_aliases(text: str) -> str:
    """按最长优先替换口语别名。"""
    result = text.strip()
    placeholders: dict[str, str] = {}
    for index, (source, target) in enumerate(
        sorted(ALIASES.items(), key=lambda item: len(item[0]), reverse=True)
    ):
        token = f"__VOICE_ALIAS_{index}__"
        if source in result:
            result = result.replace(source, token)
            placeholders[token] = target
    for token, target in placeholders.items():
        result = result.replace(token, target)
    return result
