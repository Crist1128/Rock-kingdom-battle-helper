from app.data_pipeline.nrc_pet_usage.scraper import clean_usage_payload, parse_natures


def test_parse_natures_reads_official_name_and_stat_directions() -> None:
    cards = "".join(
        f'<div class="nn-card"><span class="nn-card-title">性格{i}</span>'
        '<span class="nn-up">↑速度</span><span class="nn-down">↓物攻</span></div>'
        for i in range(30)
    )

    result = parse_natures(f'<div class="nrc-natures">{cards}</div>')

    assert len(result) == 30
    assert result[0] == {
        "nature_name": "性格0",
        "positive_stat_name": "速度",
        "negative_stat_name": "物攻",
    }


def test_clean_payload_keeps_source_completeness_counts() -> None:
    cleaned = clean_usage_payload(
        {
            "source": "test",
            "records": [{"record": {"name": "精灵甲"}, "error": "429"}],
            "stats": {"total": 12, "success": 3, "failed": 9},
        }
    )

    assert cleaned["stats"]["source_total"] == 12
    assert cleaned["stats"]["source_success"] == 3
    assert cleaned["stats"]["source_failed"] == 9
