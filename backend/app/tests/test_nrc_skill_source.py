from app.data_pipeline.rocom.nrc_skill_source import parse_nrc_skill_catalog


def test_parse_nrc_skill_catalog_keeps_s6_rows_and_dynamic_power_unknown() -> None:
    html = """
    <table>
      <tr class="nrc-skill-table-row" data-skill-catalog-id="skill_1"
          data-skill-catalog-season="S6">
        <td><img src="icon.png" /></td>
        <td><a href="/nrc/测试技能">测试技能</a></td>
        <td>火系</td><td>物攻</td><td>3</td><td>变化</td>
        <td>造成物伤，威力随机变化。</td>
      </tr>
    </table>
    """
    rows = parse_nrc_skill_catalog(html)
    assert rows == [
        {
            "name": "测试技能",
            "url": "https://wiki.biligame.com/nrc/测试技能",
            "category": "物攻",
            "backend_category": "physical",
            "attribute": "火",
            "skill_icon_url": "icon.png",
            "cost": 3,
            "power": None,
            "description": "造成物伤，威力随机变化。",
            "season": "S6",
            "source_format": "nrc_skill_catalog",
            "source_catalog_id": "skill_1",
        }
    ]


def test_parse_nrc_skill_catalog_rejects_unknown_category() -> None:
    html = '<table><tr class="nrc-skill-table-row"><td></td>' \
        '<td><a>测试</a></td><td>火系</td><td>未知</td><td>1</td><td>1</td><td>效果</td></tr></table>'
    try:
        parse_nrc_skill_catalog(html)
    except ValueError as exc:
        assert "技能类别未识别" in str(exc)
    else:
        raise AssertionError("未知技能类别未被拒绝")
