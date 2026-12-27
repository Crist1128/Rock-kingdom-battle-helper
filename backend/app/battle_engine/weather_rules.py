"""天气招式以当前赛季完整原文为准，持续次数不取旧状态的通用默认值。"""

import re

from app.battle_engine.conditions import MissingFact

WEATHER_ELEMENTS = {
    "weather_thunder": "electric",
    "weather_dream": "light",
    "weather_rain": "water",
    "weather_blizzard": "ice",
}


def weather_element(weather: tuple[str, ...] | None) -> str:
    """无天气为光，多天气冲突和未定义天气均保留未知。"""
    if weather is None:
        raise MissingFact("天气未确认，无法确定技能系别")
    if not weather:
        return "light"
    if len(weather) != 1 or weather[0] not in WEATHER_ELEMENTS:
        raise MissingFact("当前天气系别未定义或存在冲突")
    return WEATHER_ELEMENTS[weather[0]]

THUNDER = "weather_thunder"
DREAM = "weather_dream"
INDUCTION = "effect_induction"
ELECTRIFY = "造成物伤，敌方获得1层引电。"
WEATHER_TRAITS = {
    "天气为雷鸣时，使用电系技能后敌方获得引电。": (
        THUNDER,
        "after_use",
        "electric",
        INDUCTION,
        1,
    ),
    "天气为霞光梦境时，回合结束时敌方获得3层寄生。": (
        DREAM,
        "turn_end",
        None,
        "effect_leech_seed",
        3,
    ),
}

WEATHER_IDS = {
    "雷鸣": THUNDER,
    "霞光梦境": DREAM,
    "雨天": "weather_rain",
    "沙暴": "weather_sandstorm",
    "暴风雪": "weather_blizzard",
}


def weather_skill(description: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"将天气改为([^，]+)，持续([1-9]\d*)回合。", description)
    if match and match[1] in WEATHER_IDS:
        return WEATHER_IDS[match[1]], int(match[2])
    return None


def bundled_effects() -> list[dict]:
    """旧包缺少的状态。候选只读引用与对局按需补齐共用定义。"""
    weather = dict(
        category="weather",
        owner_scope="field",
        target_scope="field",
        attach_target_type="field",
        polarity="neutral",
        display_group="weather",
        max_layers=1,
        clear_by_weather_replace=True,
        duration_type="turns",
        default_duration_turns=8,
        stack_rule="replace",
        conflict_group="weather",
        conflict_policy="replace_old",
        data_version="s5_weather_v1",
    )
    return [
        dict(
            **weather,
            effect_id=THUNDER,
            effect_name="雷鸣",
            display_priority=303,
            formula_hooks_json=["end_turn_apply_effect"],
            resource_modifier_json=dict(
                settlement_type="end_turn",
                operation="apply_effect",
                effect_id=INDUCTION,
                target="both_active_elves",
                layers=1,
            ),
            developer_notes="每次回合末双方场上各获得 1 层引电，电系免疫。",
        ),
        dict(
            **weather,
            effect_id=DREAM,
            effect_name="霞光梦境",
            display_priority=304,
            developer_notes="同优先级慢速先手，切换与技能优先级不变。",
        ),
        dict(
            effect_id=INDUCTION,
            effect_name="引电",
            category="abnormal",
            polarity="negative",
            display_group="abnormal",
            owner_scope="elf",
            target_scope="single_elf",
            attach_target_type="elf",
            clear_by_abnormal_cleanse=True,
            clear_on_switch=True,
            display_priority=107,
            stack_rule="add_layers",
            data_version="s5_weather_v1",
            resource_modifier_json=dict(
                settlement_type="on_apply",
                damage_kind="status",
                threshold=2,
                element_type="electric",
                percent_per_layer=0.25,
                uses_type_effectiveness=True,
                after_settlement={"layer_change": "clear"},
            ),
            developer_notes="满 2 层立即造成一次最大生命 25% 的电系伤害，清空引电。",
        ),
    ]
