"""精确匹配常见属性增减与应对分支，无法完整解释时不生成半条操作。"""

import re

STAT_NAMES = {
    "物攻": "physical_attack",
    "物防": "physical_defense",
    "魔攻": "magic_attack",
    "魔防": "magic_defense",
    "双攻": "dual_attack",
    "双防": "dual_defense",
    "速度": "speed",
    "全技能威力": "skill_power",
    "全技能能耗": "energy_cost",
    "连击数": "hit_count",
}
RESPONSES = {"攻击": "attack", "防御": "defense", "状态": "status"}

_ACTION_CONDITIONS = {
    "若敌方本回合更换精灵": dict(kind="opponent_switched"),
    "若上回合使用状态技能": dict(kind="previous_status"),
    "若上回合应对成功": dict(kind="previous_response"),
    "若先于敌方攻击": dict(kind="first"),
    "若后手攻击": dict(kind="last"),
    "自己有减益时": dict(kind="debuff"),
    "自己每有1层减益": dict(kind="debuff", per_unit=True),
    "敌方每有1只力竭精灵": dict(kind="defeated_opponents", per_unit=True),
    "敌方每有1层冻结": dict(kind="opponent_effect", subject="effect_freeze", per_unit=True),
    "若敌方有中毒效果": dict(kind="opponent_effect", subject="effect_poison"),
    "敌方每有1层中毒效果": dict(kind="opponent_effect", subject="effect_poison", per_unit=True),
    "若敌方有冻结": dict(kind="opponent_effect", subject="effect_freeze"),
    "若敌方有萌化": dict(kind="opponent_effect", subject="effect_cute_regression"),
    "若敌方有印记": dict(kind="opponent_mark"),
    "敌方每有1层印记": dict(kind="opponent_mark", per_unit=True),
    "敌方每有1层星陨印记": dict(
        kind="opponent_mark", subject="effect_starfall_mark", per_unit=True
    ),
    "天气为暴风雪时": dict(kind="weather", subject="weather_blizzard"),
    "天气为雨天时": dict(kind="weather", subject="weather_rain"),
}


def conditional_modifier(body: str) -> list[dict]:
    """仅识别完整的单条件句。不能把百分比、附加效果当作固定威力。"""
    clause, _, tail = body.partition("，")
    condition = _ACTION_CONDITIONS.get(clause)
    if energy := re.fullmatch(r"若敌方能量小于等于(\d+)", clause):
        condition = dict(kind="opponent_energy_at_most", amount=int(energy[1]))
    elif clause == "若敌方能量等于0":
        condition = dict(kind="opponent_energy_at_most", amount=0)
    if hp := re.fullmatch(r"(?:若)?(自己|敌方)的?生命(大于|低于)(\d+)%时?", clause):
        if hp[1] == "敌方" and hp[2] == "大于":
            return []
        key = "actor" if hp[1] == "自己" else "opponent"
        condition = dict(
            kind=key + ("_hp_above" if hp[2] == "大于" else "_hp_below"), percent=int(hp[3])
        )
    if missing := re.fullmatch(r"(自己|敌方)每失去(\d+)%生命", clause):
        condition = dict(
            kind=("actor" if missing[1] == "自己" else "opponent") + "_hp_missing_steps",
            amount=int(missing[2]),
        )
    if energy_per := re.fullmatch(r"自己每有(\d+)能量", clause):
        condition = dict(kind="actor_energy", amount=int(energy_per[1]))
    if not condition:
        return []
    tail = tail.removesuffix("。")
    if m := re.fullmatch(r"本次(?:技能|攻击)(威力|连击数)(?:([+-])(\d+)|(翻倍))", tail):
        field = "power" if m[1] == "威力" else "hits"
        mode, value = (
            ("multiply", 2)
            if m[4]
            else (("add" if m[2] == "+" else "subtract"), int(m[3]))
        )
    elif multiplier := re.fullmatch(r"造成(\d+)倍伤害", tail):
        field, mode, value = "power", "multiply", int(multiplier[1])
    elif m := re.fullmatch(r"改为(\d+)连击", tail):
        field, mode, value = "hits", "set", int(m[1])
    elif m := re.fullmatch(r"本(?:次)?技能能耗-(\d+)", tail):
        field, mode, value = "energy", "reduce", int(m[1])
    else:
        return []
    return [
        dict(
            key="conditional_modifier",
            phase="on_use",
            target="source_slot",
            operation="conditional_modifier",
            revision=1,
            params=dict(condition=condition, field=field, mode=mode, value=value),
        )
    ]


def conditional_resource_gain(body: str, effects: dict) -> list[dict]:
    """识别按敌方状态层数触发的固定回血或回能。

    这类句子仍然只生成条件提案，实际层数由行动前的状态快照决定。
    未找到稳定状态身份时返回空列表，由上层保留原文待审，不猜测状态。
    """
    match = re.fullmatch(r"敌方每有1层([^，。]+)，自己回复(\d+)(能量|%生命)。", body)
    if not match:
        return []
    info = effects.get(match[1])
    if not info:
        return []
    operation = "energy_gain" if match[3] == "能量" else "heal_percent"
    field = "amount" if operation == "energy_gain" else "percent"
    params = {field: int(match[2])}
    # Both resources use the same explicit condition. This makes an empty
    # snapshot a skipped branch instead of a proposed zero-value change.
    params["when"] = {
        "kind": "opponent_effect",
        "subject": info[0],
        "per_unit": True,
    }
    return [
        dict(
            key=operation,
            phase="after_use",
            target="actor",
            operation=operation,
            revision=1,
            params=params,
        )
    ]


def changes(body: str, effects: dict) -> list[dict]:
    """增减层使用已有离场清除状态。+10% 攻防、+10 速度或威力、+1 费用或段数各为一层。"""
    if not (m := re.fullmatch(r"(自己|敌方)获得([^，。：]+)。", body)):
        return []
    target = "actor" if m[1] == "自己" else "opponent"
    raw = m[2].replace("物攻和魔攻", "双攻").replace("物防和魔防", "双防")
    # 图鉴中常把相邻属性合写为“魔攻魔防+10%”。先展开为独立属性，
    # 这样仍然复用同一套效果身份和层数换算，不新增平行状态类型。
    raw = re.sub(r"(物攻|魔攻)(物防|魔防)([+-]\d+%?)", r"\1\3和\2\3", raw)
    raw = raw.replace("\uFF0C", "\u548C")
    raw = re.sub(r"(物防|魔防)(物攻|魔攻)([+-]\d+%?)", r"\1\3和\2\3", raw)
    raw = re.sub(r"^([^+-]+)和([^+-]+)([+-]\d+%?)$", r"\1\3和\2\3", raw)
    result = []
    ids = {info[0] for info in effects.values() if info and info[1] == "elf"}
    for token in raw.split("和"):
        stat = re.fullmatch(r"(.+?)([+-])(\d+)(%?)", token)
        if not stat or stat[1] not in STAT_NAMES:
            return []
        name = STAT_NAMES[stat[1]]
        unit = 1 if name in {"energy_cost", "hit_count"} else 10
        if bool(stat[4]) != name.endswith(("attack", "defense")):
            return []
        layers, rem = divmod(int(stat[3]), unit)
        eid = f"effect_{name}_{'up' if stat[2] == '+' else 'down'}_layered"
        if rem or not layers or eid not in ids:
            return []
        result.append(
            dict(
                key=eid,
                phase="after_use",
                target=target,
                operation="add_layers",
                revision=1,
                params=dict(effect_id=eid, layers=layers),
            )
        )
    return result


def response_branches(body: str, effects: dict, category: str | None) -> list[dict]:
    if match := re.fullmatch(
        r"(自己|敌方)获得(速度|全技能能耗|全技能威力)([+-]\d+)，应对(攻击|防御|状态)：改为(速度|能耗|技能能耗|威力)([+-]\d+)。",
        body,
    ):
        if not match[2].endswith(match[5]):
            return []
        normal, alternate = [
            changes(f"{match[1]}获得{match[2]}{amount}。", effects)
            for amount in (match[3], match[6])
        ]
        if not normal or not alternate or normal[0]["key"] != alternate[0]["key"]:
            return []
        normal[0]["operation"] = "response_layers"
        normal[0]["params"].update(
            against=RESPONSES[match[4]],
            mode="replace",
            response_layers=alternate[0]["params"]["layers"],
        )
        return normal
    if pair := re.fullmatch(
        r"(自己|敌方)获得(\d+)层([^，。]+)，应对(攻击|防御|状态)：(改为|额外)获得(\d+)层。",
        body,
    ):
        if not (info := effects.get(pair[3])):
            return []
        target = "actor" if pair[1] == "自己" else "opponent"
        return [
            dict(
                key="response_layers",
                phase="after_use",
                target=target + ("_side" if info[1] == "side" else ""),
                operation="response_layers",
                revision=1,
                params=dict(
                    effect_id=info[0],
                    layers=int(pair[2]),
                    against=RESPONSES[pair[4]],
                    mode="replace" if pair[5] == "改为" else "extra",
                    response_layers=int(pair[6]),
                ),
            )
        ]
    m = re.fullmatch(r"(?:减伤\d+%，)?应对(攻击|防御|状态)：(?:额外)?(.+。)", body)
    if not m:
        return []
    response = RESPONSES[m[1]]
    tail = m[2]
    stats = changes(tail, effects)
    if stats:
        for stat in stats:
            stat["params"]["response"] = response
        return stats
    if healing := re.fullmatch(r"自己回复(\d+)%生命。", tail):
        return [
            dict(
                key="heal",
                phase="after_use",
                target="actor",
                operation="heal_percent",
                revision=1,
                params=dict(percent=int(healing[1]), response=response),
            )
        ]
    if category not in {"physical", "magic"}:
        return []
    if power := re.fullmatch(r"本次技能威力变为(\d+)倍。", tail):
        args = dict(field="power", mode="multiply", value=int(power[1]))
    elif tail == "本次技能威力翻倍。":
        args = dict(field="power", mode="multiply", value=2)
    elif hits := re.fullmatch(r"本技能(?:改|变)为(\d+)连击。", tail):
        args = dict(field="hits", mode="set", value=int(hits[1]))
    elif tail == "本次技能连击数翻倍。":
        args = dict(field="hits", mode="multiply", value=2)
    else:
        return []
    return [
        dict(
            key="response",
            phase="on_use",
            target="source_slot",
            operation="current_attack",
            revision=1,
            params=dict(**args, response=response),
        )
    ]


def conditional_layers(body: str, effects: dict) -> list[dict]:
    """条件只作用在相应子句，缺少条件信息时仍可提出独立的基础增益。"""
    if m := re.fullmatch(r"敌方每有1层中毒效果，((?:自己|敌方)获得[^，。]+。)", body):
        actions = changes(m[1], effects)
        condition = dict(kind="opponent_effect", subject="effect_poison", per_unit=True)
    elif m := re.fullmatch(r"若自己生命高于(\d+)%[，]使用后(自己获得[^，。]+。)", body):
        actions = changes(m[2], effects)
        condition = dict(kind="actor_hp_above", percent=int(m[1]))
    elif m := re.fullmatch(
        r"(?:((?:自己|敌方)获得[^，。]+)，)?若敌方本回合更换精灵，(自己|敌方)(?:额外)?获得([^，。]+)。",
        body,
    ):
        actions = changes(f"{m[2]}获得{m[3]}。", effects)
        condition = dict(kind="opponent_switched")
        if m[1]:
            normal = changes(m[1] + "。", effects)
            if not normal or not actions:
                return []
            for item in actions:
                item["params"]["when"] = condition
                item["key"] = "switch_" + item["key"]
            return normal + actions
    else:
        return []
    for item in actions:
        item["params"]["when"] = condition
    return actions


def per_hit_effect(body: str, effects: dict) -> list[dict]:
    """精确识别每段独立施加或回复，不把多段层数合并成一次提案。"""
    if effect := re.fullmatch(r"每次连击(?:使)?(自己|敌方)获得(\d+)层([^。]+)。", body):
        info = effects.get(effect[3])
        if not info:
            return []
        target = "actor" if effect[1] == "自己" else "opponent"
        if info[1] == "side":
            target += "_side"
        return [
            dict(
                key="per_hit_effect",
                phase="after_hit",
                target=target,
                operation="per_hit_effect",
                revision=1,
                params={"effect_id": info[0], "layers": int(effect[2])},
            )
        ]
    if cost := re.fullmatch(r"每次连击(?:使)?敌方获得全技能能耗\+(\d+)。", body):
        info = effects.get("全技能能耗增加")
        if info and info[1] == "side":
            return [
                dict(
                    key="per_hit_effect",
                    phase="after_hit",
                    target="opponent_side",
                    operation="per_hit_effect",
                    revision=1,
                    params={"effect_id": info[0], "layers": int(cost[1])},
                )
            ]
    clauses = re.fullmatch(r"每次连击(自己|敌方)获得([^。]+)。", body) or re.fullmatch(
        r"每次连击使(自己|敌方)获得([^。]+)。", body
    )
    if clauses:
        action = changes(f"{clauses[1]}获得{clauses[2]}。", effects)
        if len(action) != 1:
            return []
        item = action[0]
        return [
            dict(
                key="per_hit_effect",
                phase="after_hit",
                target=item["target"],
                operation="per_hit_effect",
                revision=1,
                params={
                    "effect_id": item["params"]["effect_id"],
                    "layers": item["params"]["layers"],
                },
            )
        ]
    if healing := re.fullmatch(r"每次连击(自己|敌方)回复(\d+)%生命。", body):
        return [
            dict(
                key="per_hit_effect",
                phase="after_hit",
                target="actor" if healing[1] == "自己" else "opponent",
                operation="per_hit_effect",
                revision=1,
                params={"heal_percent": int(healing[2])},
            )
        ]
    return []
