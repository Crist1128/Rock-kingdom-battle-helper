"""ASR 文本的轻量确定性预处理。"""

import re

from app.voice.lexicon import normalize_aliases

_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def chinese_number(value: str) -> int | None:
    """解析常见的十、百中文数字，覆盖技能威力和层数表达。"""
    if value.isdigit():
        return int(value)
    if value in _DIGITS:
        return _DIGITS[value]
    if "百" in value:
        left, _, right = value.partition("百")
        if right and len(right) == 1:
            return (_DIGITS.get(left, 1) * 100) + (_DIGITS[right] * 10)
        return (_DIGITS.get(left, 1) * 100) + (_DIGITS.get(right, 0) if right else 0)
    if "十" in value:
        left, _, right = value.partition("十")
        return (_DIGITS.get(left, 1) * 10) + (_DIGITS.get(right, 0) if right else 0)
    return None


def normalize_transcript(text: str) -> str:
    """去除口语停顿，归一专有名词和中文数字。"""
    result = normalize_aliases(text)
    result = re.sub(r"[，,。！？；;、\s]+", "", result)
    result = re.sub(
        r"(威力|力量|层数|加持|增益|等级)([零一二两三四五六七八九十百\d]+)",
        lambda match: f"{match.group(1)}{chinese_number(match.group(2)) or match.group(2)}",
        result,
    )
    return result
