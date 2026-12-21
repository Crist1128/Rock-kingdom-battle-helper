"""新精灵列表头像采集与旧爬虫数据合并测试。"""

import pytest

from app.data_pipeline.rocom.cleaner import clean_from_raw_sprites, make_elf_id
from app.data_pipeline.rocom.nrc_avatar_source import (
    match_nrc_records,
    merge_nrc_avatars_into_sprites,
    normalize_avatar_identity,
    parse_nrc_avatar_list,
    parse_nrc_skills,
)


def _list_page() -> str:
    headers = [
        "编号",
        "头像",
        "精灵名称",
        "属性",
        "特性",
        "生命",
        "速度",
        "物攻",
        "魔攻",
        "物防",
        "魔防",
        "总种族值",
        "特性效果",
        "进化阶段",
        "形态",
    ]
    return f"""
    <table class="wikitable sortable npc-table">
      <tr>{"".join(f"<th>{header}</th>" for header in headers)}</tr>
      <tr>
        <td>001</td><td><img src="https://cdn.test/dimo.png" /></td><td>迪莫</td>
        <td><div aria-label="光系"></div></td><td>最好的伙伴</td>
        <td>120</td><td>92</td><td>80</td><td>80</td><td>105</td><td>105</td><td>582</td>
        <td>克制后获得增益</td><td>一阶</td><td>主形态</td>
      </tr>
    </table>
    """


def test_parse_nrc_avatar_list_reads_core_fields_and_validates_total() -> None:
    records = parse_nrc_avatar_list(_list_page())

    assert len(records) == 1
    assert records[0]["name"] == "迪莫"
    assert records[0]["avatar_url"] == "https://cdn.test/dimo.png"
    assert records[0]["element_types"] == ["光"]
    assert records[0]["stats"] == {
        "hp": 120,
        "spd": 92,
        "atk": 80,
        "sp_atk": 80,
        "def": 105,
        "sp_def": 105,
        "total": 582,
    }
    assert records[0]["ability_name"] == "最好的伙伴"


def test_parse_nrc_avatar_list_rejects_mismatched_total() -> None:
    page = _list_page().replace("<td>582</td>", "<td>581</td>")

    try:
        parse_nrc_avatar_list(page)
    except ValueError as exc:
        assert "种族值不一致" in str(exc)
    else:
        raise AssertionError("种族值不一致时应阻止导入")


def test_identity_normalization_handles_old_parentheses_and_new_spacing() -> None:
    assert normalize_avatar_identity("冬羽雀（夏天的样子）") == normalize_avatar_identity(
        "冬羽雀 夏天的样子"
    )


def test_merge_updates_old_identity_and_adds_new_nrc_entry() -> None:
    sprites = [
        {
            "no": 1,
            "name": "迪莫",
            "form": None,
            "sprite_image": "images/sprites/dimo.png",
            "stats": {"hp": 1},
            "attributes": ["普通"],
            "ability": {"name": "旧特性"},
            "skills": [{"name": "猛烈撞击"}],
        }
    ]
    records = [
        {
            "number": 1,
            "name": "迪莫",
            "avatar_path": "001_dimo.png",
            "avatar_url": "https://cdn.test/dimo.png",
            "identity_key": "nrc:001:dimo",
            "element_types": ["光"],
            "stats": {"hp": 120, "total": 120},
            "ability_name": "最好的伙伴",
            "ability_description": "获得增益",
            "stage": "一阶",
            "form": "主形态",
        },
        {
            "number": 2,
            "name": "喵喵 本来的样子",
            "avatar_path": "002_miaomiao.png",
            "avatar_url": "https://cdn.test/miaomiao.png",
            "identity_key": "nrc:002:miaomiao",
            "element_types": ["草"],
            "stats": {"hp": 65, "total": 65},
            "ability_name": "氧循环",
            "ability_description": "回复生命",
            "stage": "一阶",
            "form": "本来的样子",
        },
    ]

    summary = merge_nrc_avatars_into_sprites(sprites, records)

    assert summary == {
        "matched_existing": 1,
        "added_from_nrc_list": 1,
        "ambiguous": [],
        "unmatched_old_records": 0,
        "total_sprites": 2,
    }
    assert sprites[0]["sprite_image"] == "images/nrc_avatars/001_dimo.png"
    assert sprites[0]["skills"] == [{"name": "猛烈撞击"}]
    assert sprites[1]["sprite_image"] == "images/nrc_avatars/002_miaomiao.png"


def test_page_identity_keeps_default_and_variant_distinct() -> None:
    """详情链接优先于列表中附加的形态说明，不依赖排列顺序。"""
    page = _list_page().replace("<td>迪莫</td>", '<td><a href="/nrc/迪莫">迪莫</a> 本来的样子</td>')
    record = parse_nrc_avatar_list(page)[0]
    variant = {**record, "page": "迪莫（其他）", "name": "迪莫 其他"}
    sprite = {"no": 1, "name": "迪莫"}
    assert match_nrc_records([sprite], [variant, record]) == ([record], [variant])
    with pytest.raises(ValueError, match="无法唯一匹配"):
        match_nrc_records([sprite], [variant])
    with pytest.raises(ValueError, match="重复"):
        match_nrc_records([sprite], [record, record])
    with pytest.raises(ValueError, match="无法唯一匹配"):
        match_nrc_records([sprite, sprite], [record])


def test_nrc_merge_preserves_id_and_outputs_served_avatar() -> None:
    """展示名去重不能改变旧主键，清洗产物可直接用于离线导入。"""
    sprite = {"no": 1, "name": "迪莫（形态）", "form": "形态", "url": "old"}
    old_id = make_elf_id(sprite)
    record = parse_nrc_avatar_list(_list_page())[0]
    record.update(page="迪莫（形态）", avatar_path="dimo.png")
    merge_nrc_avatars_into_sprites([sprite], [record])
    elf = clean_from_raw_sprites([sprite]).elves[0]
    assert elf["elf_id"] == old_id
    assert elf["elf_name"] == "迪莫（形态）"
    assert elf["avatar"] == "/api/v1/assets/rocom/raw/images/nrc_avatars/dimo.png"
    assert elf["base_hp_talent"] == 120


def test_nrc_skill_card_ignores_placeholders() -> None:
    """状态技能不能写入负威力，缺少技能卡时停止导入。"""
    skills = parse_nrc_skills("""
    <div class="sd-p-skill-card" data-name="盛开" data-type="草系"
    data-power="-1" data-category="状态" data-level="999" data-energy="0"
    data-source="machine"><div class="sd-p-skill-description">回复。</div></div>
    """)
    assert skills[0]["power"] is None
    assert skills[0]["cost"] == 0
    assert skills[0]["attribute"] == "草"
    assert skills[0]["level"] is None
    with pytest.raises(ValueError, match="技能卡"):
        parse_nrc_skills("<html></html>")


def test_empty_rocom_pool_uses_nrc_without_changing_existing_pools() -> None:
    """仅在旧站没有技能时才用 NRC 技能卡补齐。"""
    record = parse_nrc_avatar_list(_list_page())[0]
    record.update(avatar_path="dimo.png", skills=[{"name": "闪光"}])
    sprite = {"no": 1, "name": "迪莫", "skills": []}
    merge_nrc_avatars_into_sprites([sprite], [record])
    assert sprite["skills"] == [{"name": "闪光"}]
    sprite["skills"] = [{"name": "光刃"}]
    merge_nrc_avatars_into_sprites([sprite], [record])
    assert sprite["skills"] == [{"name": "光刃"}]


def test_default_form_does_not_steal_explicit_variant() -> None:
    """默认加油蟹与单海葵形态正好对应两张头像。"""
    sprites = [{"no": 361, "name": "加油蟹"}, {"no": 361, "name": "加油蟹（单只海葵的样子）"}]
    single = {"number": 361, "page": "加油蟹（单只海葵的样子）"}
    double = {"number": 361, "page": "加油蟹（两只海葵的样子）"}
    assert match_nrc_records(sprites, [single, double]) == ([double, single], [])
    with pytest.raises(ValueError, match="无法唯一匹配"):
        match_nrc_records(sprites[:1], [single])
