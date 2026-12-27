"""技能集合附加效果的只读事实解析回归。"""

from app.battle_engine.skill_set_effects import REFRACTION_EFFECTS, refraction_effects


def test_refraction_resolves_each_documented_element_once() -> None:
    slots = [
        {"skill_id": "refraction", "skill_name": "折射", "element_type": "光", "slot_index": 0},
        {"skill_id": "fire_a", "skill_name": "火招一", "element_type": "火系", "slot_index": 1},
        {"skill_id": "fire_b", "skill_name": "火招二", "element_type": "fire", "slot_index": 2},
        {"skill_id": "grass", "skill_name": "草招", "element_type": "草", "slot_index": 3},
    ]

    result = refraction_effects(slots, refraction_skill_id="refraction")

    assert result is not None
    assert [row["element_type"] for row in result] == ["grass", "fire"]
    fire = next(row for row in result if row["element_type"] == "fire")
    assert fire["effect"] == "灼烧 4 层"
    assert [source["skill_id"] for source in fire["sources"]] == ["fire_a", "fire_b"]
    assert all(
        row["resolution_status"] == "preview_only_duration_and_timing_unconfirmed"
        for row in result
    )


def test_refraction_requires_one_skill_identity_and_complete_elements() -> None:
    assert refraction_effects([], refraction_skill_id="refraction") is None
    assert refraction_effects(
        [
            {"skill_id": "refraction", "element_type": "光"},
            {"skill_id": "unknown", "element_type": None},
        ],
        refraction_skill_id="refraction",
    ) is None
    assert refraction_effects(
        [
            {"skill_id": "refraction", "element_type": "光"},
            {"skill_id": "fire", "element_type": "火"},
        ],
        refraction_skill_id="refraction",
    ) == [{
        "element_type": "fire",
        "target": "opponent",
        "effect": "灼烧 4 层",
        "sources": [{"skill_id": "fire", "skill_name": None, "slot_index": None}],
        "resolution_status": "preview_only_duration_and_timing_unconfirmed",
    }]


def test_refraction_documented_effect_table_has_all_bwiki_elements() -> None:
    assert set(REFRACTION_EFFECTS) == {
        "normal", "grass", "fire", "water", "light", "earth", "ice", "dragon",
        "electric", "poison", "bug", "fighting", "wing", "cute", "ghost", "dark",
        "mechanical", "illusion",
    }
