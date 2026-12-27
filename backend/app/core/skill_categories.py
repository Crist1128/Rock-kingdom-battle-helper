"""统一战斗语义中的防御类别，兼容旧库 status 与显式防御标签。"""

import json


def battle_skill_category(category: str, tags_json: str | None = None) -> str:
    """仅兼容有明确防御标签的旧状态技能，不根据技能名或减伤文字猜分类。"""
    if category != "status" or not tags_json:
        return category
    try:
        tags = json.loads(tags_json)
    except (ValueError, TypeError):
        return category
    if isinstance(tags, list) and any(tag in ("defense", "防御") for tag in tags):
        return "defense"
    return category
