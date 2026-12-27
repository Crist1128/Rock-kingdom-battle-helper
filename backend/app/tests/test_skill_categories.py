"""旧存储分类兼容只认明确标签，API 与战斗语义保持一致。"""

import pytest

from app.core.skill_categories import battle_skill_category
from app.models.static import SkillDefinition
from app.schemas.static import SkillDefinitionOut


@pytest.mark.parametrize("category,tags,expected", [
    ("status", '["defense"]', "defense"),
    ("status", '["防御"]', "defense"),
    ("defense", None, "defense"),
    ("status", '["recovery"]', "status"),
    ("status", '{"defense":true}', "status"),
    ("status", '"defense"', "status"),
    ("status", 'invalid', "status"),
    ("status", None, "status"),
    ("physical", '["defense"]', "physical"),
])
def test_only_explicit_defense_tags_are_compatible(category, tags, expected):
    assert battle_skill_category(category, tags) == expected
    skill = SkillDefinition(
        skill_id="test", skill_name="聚能", element_type="normal",
        skill_category=category, tags_json=tags, base_energy_cost=0, priority_modifier=0,
        raw_description="没有标签时不按名字或减伤文字推断类别。",
    )
    assert SkillDefinitionOut.model_validate(skill).skill_category == expected
    assert skill.skill_category == category


def test_plain_api_mapping_still_accepts_original_category_field():
    result = SkillDefinitionOut.model_validate(dict(
        skill_id="test", skill_name="测试", element_type="normal", skill_category="status",
        base_energy_cost=0, priority_modifier=0,
    ))
    assert result.model_dump()["skill_category"] == "status"
