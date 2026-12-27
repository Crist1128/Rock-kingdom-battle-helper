"""按真实携带技能集合解析技能的附加效果。"""

from collections.abc import Iterable, Mapping

from app.core.element_aliases import canonical_element_type

REFRACTION_SKILL_NAME = "折射"

# BWIKI 折射技能图鉴中的“携带技能与附加效果”。这里只保存原文效果，
# 不推断生效次数、持续回合或离场规则。
REFRACTION_EFFECTS: dict[str, dict[str, str]] = {
    "normal": {"target": "self", "effect": "技能威力 +10"},
    "grass": {"target": "self", "effect": "回复生命 15%"},
    "fire": {"target": "opponent", "effect": "灼烧 4 层"},
    "water": {"target": "self", "effect": "所有技能能耗 −1"},
    "light": {"target": "self", "effect": "魔攻 +30%"},
    "earth": {"target": "opponent", "effect": "速度 −40（固定值）；连击次数 −2"},
    "ice": {"target": "opponent", "effect": "冻结 2 层"},
    "dragon": {"target": "opponent", "effect": "魔防 −40%"},
    "electric": {"target": "self", "effect": "速度 +20（固定值）"},
    "poison": {"target": "opponent", "effect": "中毒 2 层"},
    "bug": {"target": "opponent", "effect": "物防 −40%"},
    "fighting": {"target": "self", "effect": "物攻 +30%"},
    "wing": {"target": "self", "effect": "连击次数 +1"},
    "cute": {"target": "opponent", "effect": "双攻 −30%"},
    "ghost": {"target": "opponent", "effect": "能量 −2"},
    "dark": {"target": "self", "effect": "吸血 30%"},
    "mechanical": {"target": "self", "effect": "物防 +30%"},
    "illusion": {"target": "opponent", "effect": "星陨印记 1 层"},
}


def refraction_effects(
    slots: Iterable[Mapping[str, object]], *, refraction_skill_id: str,
) -> list[dict[str, object]] | None:
    """按除折射自身外的已确认技能系别，返回图鉴原文附加效果。

    缺少技能 ID 或系别时返回 ``None``，以免把不完整敌方配置当成已知事实。
    同一系别只列一条附加效果，并保留实际匹配到的来源槽与技能。
    """
    rows = list(slots)
    refraction_rows = [row for row in rows if row.get("skill_id") == refraction_skill_id]
    if len(refraction_rows) != 1:
        return None
    if any(not isinstance(row.get("skill_id"), str) for row in rows):
        return None

    sources: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        if row.get("skill_id") == refraction_skill_id:
            continue
        element = row.get("element_type")
        if not isinstance(element, str) or not element.strip():
            return None
        key = canonical_element_type(element)
        if key in REFRACTION_EFFECTS:
            sources.setdefault(key, []).append({
                "skill_id": row["skill_id"],
                "skill_name": row.get("skill_name"),
                "slot_index": row.get("slot_index"),
            })

    return [
        {
            "element_type": element,
            **REFRACTION_EFFECTS[element],
            "sources": sources[element],
            "resolution_status": "preview_only_duration_and_timing_unconfirmed",
        }
        for element in REFRACTION_EFFECTS
        if element in sources
    ]
