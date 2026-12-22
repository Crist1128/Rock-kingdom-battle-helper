from app.data_pipeline.rocom.mediawiki_batch_source import _template_fields


def test_template_fields_extracts_chinese_keys_and_trims_values() -> None:
    fields = _template_fields("{{精灵\n|游戏编号 = 3004\n|速度= 92 \n|说明 = a=b\n}}")

    assert fields == {"游戏编号": "3004", "速度": "92", "说明": "a=b"}
