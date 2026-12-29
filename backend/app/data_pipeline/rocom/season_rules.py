"""全量规则候选生成。只读取已下载的三张列表和本机有效身份，不读取旧技能 JSON。"""

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup, Tag

from app.battle_engine.catalog import available_bundled_effects, check_references
from app.battle_engine.compiler import ENGINE_VERSION, Program, compile_rules
from app.battle_engine.completed_skill import FEARLESS, next_power
from app.battle_engine.dedication import affected_by_dedication
from app.battle_engine.entry import entry_attack_bonus
from app.battle_engine.entry_history import entry_rewards, initial_resource
from app.battle_engine.mana import entry_gate
from app.battle_engine.profile_rules import load_profiles, profile_branches
from app.battle_engine.trait_attack import attack_rule
from app.battle_engine.trait_growth import (
    STATUS_TYPES,
    after_cost_growth,
    effective_reward,
    inflicted_statuses,
    leader_wish,
    permanent_growth,
    poison_from_mark,
)
from app.battle_engine.weather_rules import (
    ELECTRIFY,
    INDUCTION,
    WEATHER_TRAITS,
    weather_skill,
)
from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type
from app.data_pipeline.rocom.nrc_avatar_source import normalize_avatar_identity
from app.data_pipeline.rocom.season_templates import (
    RESPONSES,
    changes,
    conditional_layers,
    conditional_modifier,
    conditional_resource_gain,
    per_hit_effect,
    response_branches,
)
from app.services.data_packages.archive import digest, encode
from app.services.data_packages.database import connect

CATEGORIES = {"物攻": "physical", "魔攻": "magic", "防御": "defense", "状态": "status"}
TOPICS = {
    "应对与打断": "应对|打断",
    "先手与速度": "先于|后于|先手|后手|速度",
    "天气与回合": "天气|回合|暴风雪|雨天|沙暴|霞光梦境",
    "入场与离场": "入场|离场|换下|返场|更换精灵|登场|换上",
    "技能与位置": "携带|传动|技能槽|位置|替换|交换|号位|借用",
    "累计与限次": "累计|至少|每使用|最多|永久|每消耗|仅一次",
    "能量与能耗": "能量|能耗|聚能",
    "生命与击败": "生命|击败|致命|力竭",
    "属性与攻防": "物攻|物防|魔攻|魔防|双攻|双防|攻防",
    "状态与印记": "印记|层|驱散|萌化|中毒|冻结|灼烧|寄生|异常",
    "威力与连击": "威力|连击",
    "随机与选择": "随机|选择|概率",
    "蓄力": "蓄力",
    "等级": "等级|[0-9]级",
}


def text(node: Tag) -> str:
    return " ".join(node.stripped_strings)


def _rows(root: Path, name: str) -> list[Tag]:
    page = BeautifulSoup((root / f"{name}.html").read_text(encoding="utf-8-sig"), "html.parser")
    rows = (
        page.select(".nrc-feature-catalog-card")
        if name == "特性图鉴"
        else page.select("table tr")[1:]
    )
    if not rows:
        raise ValueError(f"{name} 缺少可识别的数据行")
    return rows


def _branch(op: str, target: str, params: dict, **conditions) -> dict:
    return dict(
        key=op,
        phase="after_use",
        target=target,
        operation=op,
        revision=1,
        params=params,
        **conditions,
    )


def _interrupt_actions(response: str, *, category: str | None = None) -> list[dict]:
    params = {"response": response}
    if category:
        params["category"] = category
    return [_branch("interrupt_action", "opponent", params)]


def _charge_option(kind: str) -> dict:
    option = _branch(
        "charge_option", "actor", {}, listen="actor" if kind == "trait" else "used_slot"
    )
    option["phase"] = "selection"
    return option


def _choice_branches(branches: list[dict], choice_id: str, option_id: str) -> list[dict]:
    """给可执行分支绑定统一选择元数据，未识别的选项继续作为待办保留。"""
    for index, branch in enumerate(branches, start=1):
        branch["key"] = f"{branch['key']}_{option_id}_{index}"
        branch["choice_id"] = choice_id
        branch["choice_option"] = option_id
    return branches


def _normalize_choice_option(option: str, first: str, category: str | None) -> str:
    option = option.removesuffix("。")
    option = re.sub(r"^且额外获得", "自己获得", option)
    option = re.sub(r"^(自己有减益时)((?:本次|本)技能能耗-\d+)$", r"\1，\2", option)
    if "奉献：" in first and re.fullmatch(r"(?:威力\+\d+|连击数?\+\d+)", option):
        option = first.split("奉献：", 1)[0] + "奉献：" + option
    if re.fullmatch(r"(?:物攻|物防|魔攻|魔防|速度)[+-]\d+%?", option):
        if target := re.match(r"(自己|敌方)获得", first):
            option = target[0] + option
    if category in ("physical", "magic") and re.fullmatch(r"威力\+\d+%?", option):
        option = "本次技能" + option
    option = re.sub(r"^每次使用后，?(?:本技能)?", "每次使用后，本技能", option)
    if re.fullmatch(r"连击数永久\+\d+", option) and first.startswith("每次使用后"):
        option = "每次使用后，本技能" + option
    option = re.sub(r"^应对(攻击|防御|状态)时", r"应对\1：", option)
    option = re.sub(
        r"^(自己生命(?:大于|低于)\d+%)时(?:本次技能)?威力", r"\1时，本次技能威力", option
    )
    if option.startswith("回复") and not option.startswith("自己回复"):
        option = "自己" + option
    return option + "。"


def dedication_gain(text: str) -> tuple[list[dict], list[str]]:
    """只接入明确指定奉献种类的一层或多层收益。随机和复合效果保留原文。"""
    sentence = text.removesuffix("。")
    prefix = r"(?:己方队伍)?获得(\d+)次奉献："
    match = re.fullmatch(prefix + r"(?:本技能)?威力\+(\d+)", sentence)
    kinds = ("power",)
    if not match:
        match = re.fullmatch(prefix + r"(?:获得)?(?:本技能)?连击数?\+(\d+)", sentence)
        kinds = ("hits",)
    if not match:
        match = re.fullmatch(prefix + r"(?:敌方获得)?(\d+)层中毒", sentence)
        kinds = ("poison",)
    if not match:
        match = re.fullmatch(prefix + r"(?:本技能)?能耗-(\d+)", sentence)
        kinds = ("energy",)
    if not match:
        match = re.fullmatch(prefix + r"(?:获得)?(\d+)%吸血", sentence)
        kinds = ("lifesteal",)
    if not match:
        return [], [text]
    count = int(match[1])
    if count < 1:
        return [], [text]
    return [
        _branch("dedication_gain", "actor_side", dict(kinds=list(kinds), layers=count))
    ], []


def _slot_position_clause(sentence: str) -> tuple[str, tuple[int, ...], str, int] | None:
    """提取语义明确的技能位条件，返回去除条件后的文本和修正字段。

    这里只处理直接作用于本技能本次威力、连击或能耗的句式。相邻技能、
    防御减伤和属性增益的作用对象不明确，继续由待审核流程保留原文。
    """
    pattern = re.compile(
        r"本技能位于(?P<positions>[^，。；]+?)时(?:额外)?"
        r"(?P<field>威力|连击数?|能耗)(?P<sign>[+-])(?P<value>\d+)"
    )
    match = pattern.search(sentence)
    if not match:
        return None
    position_text = match["positions"]
    if not re.fullmatch(r"[1-4](?:号位?|位)?(?:或|、|，|,|和)?[1-4]?(?:号位?|位)?", position_text):
        return None
    positions = tuple(dict.fromkeys(int(item) for item in re.findall(r"[1-4]", position_text)))
    if not positions:
        return None
    field = {"威力": "power", "连击": "hits", "连击数": "hits", "能耗": "energy"}[match["field"]]
    value = int(match["value"])
    if match["sign"] == "-" and field != "energy":
        return None
    remainder = re.sub(r"传动\s*\d+", "", sentence[: match.start()] + sentence[match.end() :])
    remainder = re.sub(r"[，。；]+", "，", remainder).strip("，")
    if remainder and not remainder.endswith(("。", "；")):
        remainder += "。"
    return remainder, positions, field, value


def _slot_stat_clause(sentence: str) -> tuple[str, tuple[int, ...], str, int] | None:
    """提取明确绑定到技能位的属性增益，其他属性或减益仍保留待办。"""
    match = re.search(
        r"本技能位于(?P<positions>[^，。；]+?)时(?:额外)?获得"
        r"(?P<stat>物攻|魔攻|物防|魔防|速度)\+(?P<value>\d+)%?",
        sentence,
    )
    if not match:
        return None
    position_text = match["positions"]
    if not re.fullmatch(r"[1-4](?:号位?|位)?(?:或|、|，|,|和)?[1-4]?(?:号位?|位)?", position_text):
        return None
    positions = tuple(dict.fromkeys(int(item) for item in re.findall(r"[1-4]", position_text)))
    if not positions:
        return None
    remainder = re.sub(
        r"传动\s*\d+", "", sentence[: match.start()] + sentence[match.end() :]
    )
    remainder = re.sub(r"[，。；]+", "，", remainder)
    remainder = remainder.strip("，")
    if remainder and not remainder.endswith(("。", "；")):
        remainder += "。"
    return remainder, positions, match["stat"], int(match["value"])


def infer_choice(description: str, effects: dict, category: str | None) -> dict | None:
    """严格识别技能二选一。无主语的属性分支仅继承第一项明确给出的目标。"""
    sentence = re.sub(r"\s+", "", description)
    if sentence == "自己获得全技能威力+20，选择：本次能耗-1或应对防御时改为全技能威力永久+20。":
        def reward(unit, **params):
            return _branch("lifecycle_value", "actor", dict(
                field="power", unit=unit, value=20, completed=True, **params,
            ))

        discount = _branch("conditional_modifier", "source_slot", dict(
            condition=dict(kind="selected_choice", subject="choice_1", value="option_1"),
            field="energy", mode="reduce", value=1,
        ))
        discount["phase"] = "on_use"
        branches = _choice_branches([
            reward("ordinary_flat_add"), discount,
        ], "choice_1", "option_1")
        branches += _choice_branches([
            reward("ordinary_flat_add", exclude_response="defense"),
            reward("ordinary_permanent_flat_add", response="defense"),
        ], "choice_1", "option_2")
        return dict(branches=branches, pending=[], hits=None, choices=[dict(
            id="choice_1", options=[
                dict(id="option_1", label="本次能耗-1", pending=[]),
                dict(id="option_2", label="应对防御时改为全技能威力永久+20", pending=[]),
            ],
        )])
    if sentence.count("选择：") != 1:
        return None
    prefix, tail = sentence.split("选择：", 1)
    labels = tail.removesuffix("。").split("或")
    if len(labels) != 2 or not all(labels):
        return None
    base_text = prefix.rstrip("，。")
    base_text = re.sub(
        r"(自己有减益时)((?:本次|本)技能能耗-\d+)", r"\1，\2", base_text
    )
    base, pending, hits = (
        infer(base_text + "。", "skill", effects, category)
        if base_text
        else ([], [], 1 if category in ("physical", "magic") else None)
    )
    if base_text and "奉献" in base_text:
        base, pending = [], [base_text + "。"]
        gained, unresolved = dedication_gain(base_text + "。")
        if gained:
            base, pending = gained, unresolved
    choice_id = "choice_1"
    branches, options = list(base), []
    normalized_first = _normalize_choice_option(labels[0], labels[0], category).removesuffix("。")
    for index, label in enumerate(labels, start=1):
        option_id = f"option_{index}"
        option_text = _normalize_choice_option(label, normalized_first, category)
        # 选项没有重复写伤害前缀，按当前技能类别复用既有解析器。
        damage_prefix = {"physical": "造成物伤，", "magic": "造成魔伤，"}.get(category, "")
        selected, unresolved, _ = infer(damage_prefix + option_text, "skill", effects, category)
        if "奉献" in option_text:
            selected, unresolved = dedication_gain(option_text)
        if cost := re.fullmatch(r"本次能耗-(\d+)。", option_text):
            selected = [
                _branch(
                    "conditional_modifier",
                    "source_slot",
                    dict(
                        condition=dict(kind="selected_choice", subject=choice_id, value=option_id),
                        field="energy",
                        mode="reduce",
                        value=int(cost[1]),
                    ),
                )
            ]
            selected[0]["phase"] = "on_use"
            unresolved = []
        option_pending = [f"选择项{index}：{item}" for item in unresolved]
        branches.extend(_choice_branches(selected, choice_id, option_id))
        pending.extend(option_pending)
        options.append(dict(id=option_id, label=label, pending=option_pending))
    return dict(
        branches=branches, pending=pending, hits=hits, choices=[dict(id=choice_id, options=options)]
    )


def choice_metadata(description: str, effects: dict, category: str | None) -> list[dict]:
    """随候选保存选项，后续前端可读取稳定键及原文，不需要再次解析描述。"""
    if description.startswith("下次技能无需蓄力，本技能可在蓄力状态下使用。选择："):
        return [
            dict(
                id="dragon_watch",
                options=[
                    dict(id="energy_discount", label="本次能耗-1"),
                    dict(id="interrupt", label="应对防御时打断，敌方下回合获得眩晕"),
                ],
            )
        ]
    result = infer_choice(description, effects, category)
    return result["choices"] if result else []


def infer(
    description: str, kind: str, effects: dict, category: str | None
) -> tuple[list, list, int | None]:
    """严格匹配整个效果。未匹配的子句保留原文，不根据关键词自动执行。"""
    sentence = re.sub(r"\s+", "", description)
    from app.data_pipeline.rocom.season_lifecycle import lifecycle
    if resolved := lifecycle(sentence, kind, effects, category):
        return resolved
    from app.data_pipeline.rocom.season_supplement import supplement
    if resolved := supplement(sentence, kind, effects, category):
        return resolved
    from app.data_pipeline.rocom.season_extended import extended
    if resolved := extended(sentence, kind, effects, category):
        return resolved
    if kind == "skill":
        sentence = re.sub(r"^造成(?:高额|大量)?物理伤害", "造成物伤", sentence)
        sentence = re.sub(r"^造成(?:高额|大量)?魔法伤害", "造成魔伤", sentence)
        sentence = sentence.replace("造成物伤并吸血", "造成物伤，吸血")
    if kind == "skill" and (power := next_power(sentence)):
        if condition := power.pop("condition", None):
            if "alternate" in power:
                power["defense_response_value"] = power.pop("alternate")
            else:
                power["response"] = condition.removeprefix("response_").removesuffix("_success")
        hits = 1 if category in ("physical", "magic") else None
        return [_branch("next_attack_power", "actor", power)], [], hits
    if kind == "skill" and sentence == FEARLESS:
        heal = _branch("heal_from_damage_reduced", "actor", dict(percent=100, response="attack"))
        heal["phase"] = "after_hit"
        growth = _branch("skill_growth", "source_slot", dict(
            field="energy", delta=2, response="attack", when=dict(kind="skill_completed"),
        ))
        return [heal, growth], [], None
    if kind == "skill" and sentence == "减伤80%，应对攻击：自己脱离。":
        return [_branch("self_leave_battlefield", "actor", dict(response="attack"))], [], None
    if kind == "skill" and sentence == "造成物伤，2连击，自己脱离。":
        return [_branch("self_leave_battlefield", "actor", {})], [], 2
    if kind == "skill" and sentence == "自己回复15%生命，随后脱离。":
        return [
            _branch("heal_percent", "actor", dict(percent=15)),
            _branch("self_leave_battlefield", "actor", {}),
        ], [], None
    if kind == "trait" and (mark := poison_from_mark(sentence)):
        return [_branch("add_layers", "opponent", dict(
            effect_id="effect_poison", layers=mark[1],
            when=dict(kind="opponent_mark", subject="effect_poison_mark", per_unit=True),
        ), listen="actor", element=mark[0])], [], None
    if kind == "skill" and sentence == ELECTRIFY:
        if (INDUCTION, "elf") not in effects.values():
            return [], [sentence], 1
        return [_branch("add_layers", "opponent", dict(effect_id=INDUCTION, layers=1))], [], 1
    if kind == "trait" and sentence in WEATHER_TRAITS:
        key, phase, element, status, layers = WEATHER_TRAITS[sentence]
        if (key, "field") not in effects.values() or (status, "elf") not in effects.values():
            return [], [sentence], None
        action = _branch("add_layers", "opponent", dict(
            effect_id=status, layers=layers, when=dict(kind="weather", subject=key),
        ), element=element, listen="actor")
        action["phase"] = phase
        return [action], [], None
    if kind == "skill" and (weather := weather_skill(sentence)):
        key, turns = weather
        if (key, "field") not in effects.values():
            return [], [sentence], None
        return [_branch("change_weather", "field", dict(weather_id=key, turns=turns))], [], None
    if kind == "trait" and (boost := entry_attack_bonus(sentence)):
        stat, percent = boost
        action = _branch(
            "entry_turn_stat", "actor",
            dict(stat=stat, percent=percent, turns=1), listen="actor",
        )
        action["phase"] = "on_use"
        return [action], [], None
    if kind == "skill" and (m := re.fullmatch(
        r"造成(?:魔伤|物伤)，每次入场，本技能威力永久\+(\d+)。", sentence
    )):
        action = _branch("slot_power", "source_slot", dict(mode="add", value=int(m[1])))
        action["phase"] = "entry"
        return [action], [], 1
    if kind == "skill" and sentence == (
        "造成魔伤，迸发：本技能获得所有生效过的迸发，每获得1种，本技能能耗+1，威力+10。"
    ):
        rows = []
        for field, amount in (("power", 10), ("energy", 1), ("use_count", 0),
                              ("opponent_energy_cost", 0)):
            enemy = field == "opponent_energy_cost"
            row = _branch("burst_inheritance", "opponent" if enemy else "source_slot",
                          dict(field=field, per_effect=amount))
            row.update(key="inherit_" + field, phase="after_use" if enemy else "on_use")
            rows.append(row)
        return rows, [], 1
    if kind == "trait" and "获得迸发：" in sentence and not re.fullmatch(
        r"(?:携带的)?(?:攻击|电系)技能获得迸发：(威力|能耗|使用次数)[+-]\d+。", sentence
    ):
        return [], [sentence], None
    burst_clause = re.search(r"迸发：([^。]+)", sentence)
    if kind in {"skill", "trait"} and burst_clause:
        clause = burst_clause.group(1)
        fields = (
            (r"(?:本次)?(?:技能)?威力([+-])(\d+)", "power"),
            (r"(?:本)?(?:技能)?能耗([+-])(\d+)", "energy"),
            (r"(?:本)?(?:技能)?使用次数([+-])(\d+)", "use_count"),
        )
        parsed = []
        unresolved = []
        for pattern, field in fields:
            match = re.search(pattern, clause)
            if match:
                amount = int(match.group(2)) * (-1 if match.group(1) == "-" else 1)
                branch = _branch("burst_modifier", "source_slot", {"field": field, "delta": amount})
                branch["key"] = f"burst_{field}"
                branch["phase"] = "on_use"
                if kind == "trait":
                    branch["listen"] = "actor"
                    branch["target"] = "actor"
                    if "攻击技能获得迸发" in sentence:
                        branch["params"]["attacks_only"] = True
                    elif "电系技能获得迸发" in sentence:
                        branch["element"] = "electric"
                parsed.append(branch)
        if parsed:
            residue = re.sub(
                r"(?:本次)?(?:技能)?威力[+-]\d+|"
                r"(?:本)?(?:技能)?能耗[+-]\d+|(?:本)?(?:技能)?使用次数[+-]\d+",
                "",
                clause,
            )
            residue = residue.strip("，、和以及 ")
            if residue:
                unresolved.append("迸发附加效果待解析：" + residue)
            remainder_text = (
                sentence[: burst_clause.start()] + sentence[burst_clause.end() :]
            ).strip("，。") if kind == "skill" else ""
            base_actions, base_pending, base_hits = (
                infer(remainder_text + "。", kind, effects, category)
                if remainder_text
                else ([], [], None)
            )
            unresolved = [*base_pending, *unresolved]
            hits = 1 if kind == "skill" and category in ("physical", "magic") else None
            return [*base_actions, *parsed], unresolved, base_hits or hits
    if kind == "skill" and re.search(r"每回合随机变成.+技能", sentence):
        return [], ["随机变更后的技能身份和本回合效果需由局内信息确认"], None
    if kind == "skill" and (
        lever := re.fullmatch(r"自己回复(\d+)能量，交换两侧技能位置。", sentence)
    ):
        return (
            [
                _branch(
                    "energy_gain",
                    "actor",
                    {
                        "amount": int(lever[1]),
                        "when": {"kind": "skill_completed"},
                    },
                ),
                _branch("swap_adjacent_slots", "source_slot", {}),
            ],
            [],
            None,
        )
    if kind == "skill" and "选择：" not in sentence and (
        slot_clause := _slot_position_clause(sentence)
    ):
        remainder, positions, field, value = slot_clause
        # 先解析位置条件之外的内容，例如基础伤害、连击和传动。
        actions, pending, hits = (
            infer(remainder, kind, effects, category) if remainder else ([], [], None)
        )
        modifier = _branch(
            "conditional_modifier",
            "source_slot",
            {
                "field": field,
                "mode": "reduce" if field == "energy" else "add",
                "value": value,
            },
        )
        modifier["phase"] = "on_use"
        modifier["slot_positions"] = list(positions)
        actions.append(modifier)
        return actions, pending, hits
    if kind == "skill" and "选择：" not in sentence and (
        stat_clause := _slot_stat_clause(sentence)
    ):
        remainder, positions, stat, value = stat_clause
        actions, pending, hits = (
            infer(remainder, kind, effects, category) if remainder else ([], [], None)
        )
        stat_actions = changes(f"自己获得{stat}+{value}%。", effects)
        if len(stat_actions) != 1:
            return [], [description], hits
        stat_actions[0]["slot_positions"] = list(positions)
        actions.extend(stat_actions)
        return actions, pending, hits
    if kind == "skill" and re.fullmatch(r"(?:造成(?:物|魔)伤，)?(?:随后)?自己脱离。", sentence):
        return (
            [_branch("self_leave_battlefield", "actor", {})],
            [],
            1 if category in ("physical", "magic") else None,
        )
    if kind == "skill" and (
        next_attack := re.fullmatch(r"(?:自己获得)?下次攻击(?:技能)?威力(\+|翻倍)(\d*)。", sentence)
    ):
        mode = "multiply" if next_attack[1] == "翻倍" else "add"
        value = int(next_attack[2]) if next_attack[2] else 2
        return (
            [_branch("next_attack_power", "actor", {"mode": mode, "value": value})],
            [],
            1 if category in ("physical", "magic") else None,
        )
    dedication_growth = re.fullmatch(
        r"(?:造成(?:物|魔)伤，)?(?:\d+连击，)?本技能会受奉献影响，每被影响1次，能耗永久\+(\d+)。",
        sentence,
    )
    if kind == "skill" and dedication_growth:
        return [
            _branch(
                "dedication_skill_growth",
                "source_slot",
                dict(field="energy", delta=int(dedication_growth[1])),
            )
        ], [], category in ("physical", "magic") and 1 or None
    if (
        kind == "skill"
        and (stun := re.fullmatch(r"(?:(.+)，)?(自己|敌方)下回合获得眩晕。", sentence))
        and not re.search(r"应对|选择：", stun[1] or "")
    ):
        if effect := effects.get("眩晕"):
            action = _branch(
                "add_layers",
                "actor" if stun[2] == "自己" else "opponent",
                dict(effect_id=effect[0], layers=1),
            )
            pending = [stun[1] + "。"] if stun[1] and (stun[1], category) not in {
                ("造成物伤", "physical"), ("造成魔伤", "magic")
            } else []
            hits = 1 if category in ("physical", "magic") else None
            return [action], pending, hits
    if kind == "skill" and sentence.startswith("蓄力，"):
        if re.fullmatch(
            r"蓄力，造成(?:物|魔)伤，若蓄力期间受到攻击，本技能威力变为敌方技能威力的3倍。",
            sentence,
        ):
            gate = _branch("charge", "source_slot", {})
            gate["phase"] = "charge"
            return [
                gate,
                {
                    **_branch("charge_damage_power", "source_slot", {"multiplier": 3}),
                    "phase": "on_use",
                },
            ], [], 1
        rest = sentence.removeprefix("蓄力，")
        rest = rest.replace("对敌方造成魔法伤害。", "对敌方精灵造成魔法伤害。")
        actions, unmatched, hits = infer(rest, kind, effects, category)
        gate = _branch("charge", "source_slot", {})
        gate["phase"] = "charge"
        if rest == "自己获得双攻+80%和速度+30。任意方式蓄力2次后，本技能不再需要蓄力。":
            gate["revision"] = 2
            gate["params"] = {"threshold": 2}
        return [gate, *actions], unmatched, hits
    if kind == "skill" and "奉献" in sentence:
        actions, unmatched = dedication_gain(sentence)
        if actions:
            return actions, unmatched, 1 if category in ("physical", "magic") else None
    if kind == "skill" and (
        defeated := re.fullmatch(r"造成(物|魔)伤，若使用本技能击败敌方，回复(\d+)能量。", sentence)
    ):
        element = "physical" if defeated[1] == "物" else "magic"
        return (
            (
                [
                    _branch(
                        "energy_gain",
                        "actor",
                        dict(amount=int(defeated[2]), when={"kind": "opponent_defeated"}),
                    )
                ],
                [],
                1,
            )
            if category == element
            else ([], [description], None)
        )
    if kind == "skill" and sentence == "自己回复20%生命，下次技能无需蓄力。":
        return (
            [
                _branch("heal_percent", "actor", {"percent": 20}),
                _branch("add_layers", "actor", dict(effect_id="effect_next_charge_free", layers=1)),
            ],
            [],
            None,
        )
    if kind == "skill" and (
        m := re.fullmatch(
            r"减伤\d+%，本技能可以在蓄力状态下使用，应对攻击：下次技能无需蓄力。", sentence
        )
    ):
        return (
            [
                _branch(
                    "add_layers",
                    "actor",
                    dict(effect_id="effect_next_charge_free", layers=1, response="attack"),
                ),
                _charge_option(kind),
            ],
            [],
            None,
        )
    if kind == "skill" and sentence.startswith(
        "下次技能无需蓄力，本技能可在蓄力状态下使用。选择："
    ):
        options = sentence.removeprefix("下次技能无需蓄力，本技能可在蓄力状态下使用。选择：")
        if options == "本次能耗-1或应对防御时打断，敌方下回合获得眩晕。" and (
            stun := effects.get("眩晕")
        ):
            choice_id = "dragon_watch"
            discount = dict(kind="selected_choice", subject=choice_id, value="energy_discount")
            interrupt = dict(kind="selected_choice", subject=choice_id, value="interrupt")
            charge_free = _branch(
                "add_layers", "actor", dict(effect_id="effect_next_charge_free", layers=1)
            )
            charge_free["key"] = "next_charge_free"
            cost_discount = _branch(
                "conditional_modifier",
                "source_slot",
                dict(condition=discount, field="energy", mode="reduce", value=1),
            )
            cost_discount["phase"] = "on_use"
            stun_effect = _branch(
                "add_layers",
                "opponent",
                dict(effect_id=stun[0], layers=1, response="defense", when=interrupt),
            )
            stun_effect["key"] = "choice_stun"
            return (
                [
                    _charge_option(kind),
                    charge_free,
                    cost_discount,
                    _branch(
                        "interrupt_action",
                        "opponent",
                        dict(response="defense", when=interrupt),
                    ),
                    stun_effect,
                ],
                [],
                None,
            )
        return (
            [
                _charge_option(kind),
                _branch("add_layers", "actor", dict(effect_id="effect_next_charge_free", layers=1)),
            ],
            ["选择：" + options],
            None,
        )
    if kind == "skill" and "选择：" in sentence:
        if selected := infer_choice(sentence, effects, category):
            return selected["branches"], selected["pending"], selected["hits"]
        return [], [description], None
    if kind == "trait":
        if statuses := inflicted_statuses(sentence):
            actions = []
            for element, maximum, status, count in statuses:
                # “使用…系技能时”原本按 on_use 生成，允许独立推导后再做整包引用校验。
                on_use = sentence.startswith("使用") and "系技能时，" in sentence
                if status not in effects and not on_use:
                    return [], [sentence], None
                effect_id = STATUS_TYPES[status][0] if on_use else effects[status][0]
                params = dict(effect_id=effect_id, layers=count)
                if maximum is not None:
                    params["when"] = dict(kind="unit_cost_at_most", amount=maximum)
                action = _branch("add_layers", "opponent", params, listen="actor", element=element)
                if on_use:
                    action["phase"] = "on_use"
                action["key"] = f"inflict_{element or 'cost'}_{params['effect_id']}"
                actions.append(action)
            return actions, [], None
        history = [
            dict(
                operation="team_entry_reward", target="actor", revision=1, listen="actor",
                phase="entry", key="entry_" + reward.field, params={"reward": reward.model_dump()},
            )
            for reward in entry_rewards(sentence)
        ]
        if history and (resource := initial_resource(sentence)):
            history.append(dict(
                operation="initial_resource", target="actor", revision=1, listen="actor",
                phase="battle_start", key="initial_" + resource, params={"field": resource},
            ))
        if parsed := attack_rule(sentence):
            rule, remaining = parsed
            return history + [dict(
                key="trait_attack", phase="on_use", operation="trait_attack", revision=1,
                params={"rule": rule.model_dump()}, listen="actor", target="actor",
            )], [] if history else remaining, None
        if history:
            return history, [], None
        if gate := entry_gate(sentence, "self"):
            side, required, stat, layers = gate
            condition = "actor_entry_mana" if side == "self" else "opponent_entry_mana"
            return [dict(
                operation="trait_layers", target="actor", revision=1, listen="actor",
                phase="entry", key=f"entry_mana_{stat}",
                params=dict(
                    effect_id=f"effect_{stat}_up_layered", layers=layers,
                    when=dict(kind=condition, amount=required),
                ),
            )], [], None
        if bonus := after_cost_growth(sentence):
            if bonus.percent % 10:
                return [], [sentence], None
            return [
                dict(
                    operation="trait_layers", target="actor", revision=1, listen="actor",
                    phase="after_use", key=f"after_cost_{stat}",
                    params=dict(
                        effect_id=f"effect_{stat}_up_layered", layers=bonus.percent // 10,
                        when=bonus.params(stat)["when"],
                    ),
                ) for stat in bonus.stats
            ], [], None
        if growth := permanent_growth(sentence):
            return [
                dict(
                    operation="permanent_stat_boost", target="actor", revision=1,
                    params=growth.params(stat), element=growth.element,
                    key=f"{growth.trigger}_permanent_{stat}", phase=growth.phase, listen="actor",
                )
                for stat in growth.stats
            ], [], None
        if effective_reward(sentence):
            condition = {"kind": "actor_dealt_super_effective"}
            stats = []
            for stat in ("physical_attack", "magic_attack", "physical_defense",
                         "magic_defense", "speed"):
                effect_id = f"effect_{stat}_up_layered"
                if (effect_id, "elf") not in effects.values():
                    return [], [sentence], None
                stats.append(dict(
                    operation="trait_layers", target="actor", revision=1, listen="actor",
                    phase="after_hit", key=f"super_effective_{effect_id}",
                    params=dict(effect_id=effect_id, layers=1 if stat == "speed" else 2,
                                when=condition),
                ))
            stats.append(dict(
                operation="energy_gain", target="actor", revision=1, listen="actor",
                phase="after_hit", key="super_effective_energy_gain",
                params=dict(amount=2, when=condition),
            ))
            if wish := leader_wish(sentence):
                stats.append(dict(
                    operation="leader_wish", target="actor", revision=1, listen="actor",
                    phase="leader_activation", key="leader_first_slot",
                    params=dict(element=canonical_element_type(wish)),
                ))
            return stats, [], None
        if m := re.fullmatch(
            r"每受到1次技能攻击（不含连击），敌方获得(\d+)层([^，。]+)。", sentence
        ):
            if effect := effects.get(m[2]):
                return [
                    _branch(
                        "received_skill_attack_effect",
                        "opponent_side" if effect[1] == "side" else "opponent",
                        dict(effect_id=effect[0], layers=int(m[1])),
                        listen="actor",
                    )
                ], [], None
        if m := re.fullmatch(r"每受到1次攻击伤害，敌方获得(\d+)层([^，。]+)。", sentence):
            if effect := effects.get(m[2]):
                return [
                    _branch(
                        "received_skill_attack_effect",
                        "opponent_side" if effect[1] == "side" else "opponent",
                        dict(effect_id=effect[0], layers=int(m[1]), per_damage_hit=True),
                        listen="actor",
                    )
                ], [], None
        if m := re.fullmatch(
            r"打断敌方时，自己获得双攻\+(\d+)%，被打断的技能进入(\d+)回合冷却。",
            sentence,
        ):
            actions = changes(f"自己获得双攻+{m[1]}%。", effects)
            if actions:
                condition = {"kind": "opponent_action_interrupted"}
                actions[0]["params"]["when"] = condition
                actions[0]["listen"] = "actor"
                cooldown = _branch(
                    "skill_cooldown",
                    "opponent",
                    dict(when=condition, turns=int(m[2])),
                    listen="actor",
                )
                return [*actions, cooldown], [], None
        if m := re.fullmatch(r"敌方(?:精灵)?离场时，?自己获得([^，。]+)。", sentence):
            bonus = re.sub(r"^技能威力", "全技能威力", m[1])
            actions = changes(f"自己获得{bonus}。", effects)
            if actions:
                for action in actions:
                    action.update(phase="opponent_exit", listen="actor", operation="trait_layers")
                return actions, [], None
        if m := re.fullmatch(r"(?:(.+。))?使用任意技能后，该技能冷却(\d+)回合。", sentence):
            return (
                [_branch("used_skill_cooldown", "actor", {"turns": int(m[2])}, listen="actor")],
                [m[1]] if m[1] else [],
                None,
            )
        if sentence == "蓄力状态下，可以使用任一携带技能。":
            return [_charge_option(kind)], [], None
        if guard := re.fullmatch(r"蓄力时可以使用任一携带技能，且获得双防\+(\d+)%。", sentence):
            option = _charge_option(kind)
            option["params"]["defense_percent"] = int(guard[1])
            return [option], [], None
        if loss := re.fullmatch(r"自己使用(.+?)系技能后，敌方失去(\d+)能量。", sentence):
            if canonical_element_type(loss[1]) in ELEMENT_ALIASES.values():
                return (
                    [
                        _branch(
                            "energy_loss",
                            "opponent",
                            dict(amount=int(loss[2])),
                            listen="actor",
                            element=loss[1],
                        )
                    ],
                    [],
                    None,
                )
        if m := re.fullmatch(r"(入场时|离场时|回合结束时)，?(.*)", sentence):
            phase = {"入场时": "entry", "离场时": "exit", "回合结束时": "turn_end"}[m[1]]
            if phase == "entry" and (
                actions := changes("自己获得" + m[2].removeprefix("获得"), effects)
            ):
                for action in actions:
                    action.update(phase=phase, listen="actor")
                return actions, [], None
            if steal := re.fullmatch(r"偷取敌方场上所有精灵(\d+)能量。", m[2]):
                return _steal(phase, int(steal[1])), [], None
            if phase == "turn_end" and (team_gain := re.fullmatch(
                r"双方队伍中的所有精灵回复(\d+)能量。", m[2]
            )):
                amount = int(team_gain[1])
                actor_gain = _branch(
                    "energy_gain", "actor_side", {"amount": amount}, listen="actor"
                )
                opponent_gain = _branch(
                    "energy_gain", "opponent_side", {"amount": amount}, listen="actor"
                )
                actor_gain["key"] = "energy_gain_actor_side"
                opponent_gain["key"] = "energy_gain_opponent_side"
                actor_gain["phase"] = phase
                opponent_gain["phase"] = phase
                return (
                    [actor_gain, opponent_gain],
                    [],
                    None,
                )
            if phase == "turn_end" and (empty := re.fullmatch(
                r"若(?:自己的|自己)能量为0，(?:则)?回复(\d+)能量。", m[2]
            )):
                action = _branch(
                    "energy_gain",
                    "actor",
                    {
                        "amount": int(empty[1]),
                        "when": {"kind": "actor_energy_empty_at_turn_end"},
                    },
                    listen="actor",
                )
                action["phase"] = phase
                return (
                    [action],
                    [],
                    None,
                )
            if gain := re.fullmatch(r"回复(\d+)(能量|%生命)。", m[2]):
                if gain[2] == "能量":
                    action = _branch(
                        "energy_gain", "actor", {"amount": int(gain[1])}, listen="actor"
                    )
                elif phase == "turn_end":
                    action = _branch(
                        "heal_percent", "actor", {"percent": int(gain[1])}, listen="actor"
                    )
                else:
                    return [], [description], None
                action["phase"] = phase
                return [action], [], None
            if phase == "turn_end" and re.fullmatch(r"敌方获得\d+层[^，。]+。", m[2]):
                actions, pending, _ = infer(m[2], "skill", effects, "status")
                for action in actions:
                    action.update(phase=phase, listen="actor")
                return actions, pending, None
        if m := re.fullmatch(r"使用(.+?)系技能后，全技能能耗-(\d+)。", sentence):
            if canonical_element_type(m[1]) in ELEMENT_ALIASES.values():
                return (
                    [
                        _branch(
                            "trait_layers",
                            "actor",
                            dict(effect_id="effect_energy_cost_down_layered", layers=int(m[2])),
                            listen="actor",
                            element=m[1],
                        )
                    ],
                    [],
                    None,
                )
        trigger = re.fullmatch(r"使用(.+?)系技能后，(获得.+。)", sentence)
        if trigger and canonical_element_type(trigger[1]) in ELEMENT_ALIASES.values():
            if items := changes("自己" + trigger[2], effects):
                for item in items:
                    item.update(listen="actor", element=trigger[1], operation="trait_layers")
                return items, [], None
        m = re.fullmatch(r"使用(.+?)系技能后，回复(\d+)%生命。", sentence)
        if m and canonical_element_type(m[1]) in ELEMENT_ALIASES.values():
            return (
                [
                    _branch(
                        "heal_percent",
                        "actor",
                        {"percent": int(m[2])},
                        listen="actor",
                        element=m[1],
                    )
                ],
                [],
                None,
            )
        return [], [description], None
    # 防御/状态技能也可能在应对成功后产生一次性威力或减伤转治疗。
    if kind == "skill":
        response_only = re.fullmatch(r"(?:减伤\d+%，)?应对(攻击|防御|状态)：(.+。)", sentence)
        if response_only:
            kind_key = RESPONSES[response_only[1]]
            tail = response_only[2]
            if m := re.fullmatch(r"下次攻击技能威力(\+|翻倍)(\d*)。", tail):
                return [
                    _branch(
                        "next_attack_power",
                        "actor",
                        {
                            "mode": "multiply" if m[1] == "翻倍" else "add",
                            "value": int(m[2]) if m[2] else 2,
                            "response": kind_key,
                        },
                    )
                ], [], None
            if tail == "减免的伤害变为回复自己生命。":
                branch = _branch(
                    "heal_from_damage_reduced",
                    "actor",
                    {"percent": 100, "response": kind_key},
                )
                branch["phase"] = "after_hit"
                return [branch], [], None
    attack = category in ("physical", "magic")
    hits = 1 if attack else None
    part = "物" if category == "physical" else "魔"
    if attack and sentence == f"对敌方精灵造成{part}" + ("理" if part == "物" else "法") + "伤害。":
        return [], [], 1
    body = sentence
    if attack:
        prefix = re.match(f"造成{part}伤[，。]", sentence)
        if not prefix:
            if not re.match(r"\d+连击[，。]", sentence):
                return [], [description], None
        else:
            body = sentence[prefix.end() :]
    combo = re.match(r"(\d+)连击[，。]", body)
    if combo:
        hits = int(combo[1])
        body = body[combo.end() :]
    lifesteal = re.fullmatch(r"并?吸血(\d+)%[。]", body)
    if lifesteal and attack:
        if int(lifesteal[1]) in (50, 100):
            branch = _branch("lifesteal_from_damage", "actor", {"percent": int(lifesteal[1])})
            branch["phase"] = "after_hit"
            return [branch], [], hits
        return [], [body], hits
    if not body:
        return [], [], hits
    if "奉献" in body:
        actions, unmatched = dedication_gain(body)
        if actions:
            return actions, unmatched, hits
    if attack and (
        power := re.fullmatch(r"(?:应对(攻击|防御|状态)：)?本次技能威力\+(\d+)(%?)。", body)
    ):
        if power[3] and int(power[2]) != 100:
            return [], [body], hits
        params = dict(
            field="power",
            mode="multiply" if power[3] else "add",
            value=2 if power[3] else int(power[2]),
        )
        if power[1]:
            params["response"] = RESPONSES[power[1]]
        action = _branch("current_attack", "source_slot", params)
        action["phase"] = "on_use"
        return [action], [], hits
    if attack and (
        energy_empty := re.fullmatch(r"使用后若能量耗尽，本次技能威力\+(\d+)。", body)
    ):
        action = _branch(
                    "conditional_modifier",
                    "source_slot",
                    dict(
                        condition={"kind": "actor_energy_empty_after_use"},
                        field="power",
                        mode="add",
                        value=int(energy_empty[1]),
                    ),
                )
        action["phase"] = "on_use"
        return (
            [action],
            [],
            hits,
        )
    if hp := re.fullmatch(r"若?自己生命(低于|高于)(\d+)%，(回复\d+%生命|获得[^，。]+)。", body):
        condition = dict(
            kind="actor_hp_below" if hp[1] == "低于" else "actor_hp_above", percent=int(hp[2])
        )
        actions, unmatched, _ = infer("自己" + hp[3] + "。", "skill", effects, "status")
        if actions and not unmatched:
            for action in actions:
                action["params"]["when"] = condition
            return actions, [], hits
    if hit_reward := re.fullmatch(
        r"(每次连击(?:自己|敌方)(?:获得|回复)[^，。]+)，使用后本技能连击数永久\+(\d+)。",
        body,
    ):
        hit_actions = per_hit_effect(hit_reward[1] + "。", effects)
        if hit_actions:
            return (
                [
                    *hit_actions,
                    _branch(
                        "skill_growth",
                        "source_slot",
                        {"field": "hits", "delta": int(hit_reward[2])},
                    ),
                ],
                [],
                hits,
            )
    if items := per_hit_effect(body, effects):
        return items, [], hits
    if attack and (
        growth := re.fullmatch(r"每(?:次|回)击败敌方(?:精灵)?，本技能威力永久\+(\d+)。", body)
    ):
        return [
            _branch(
                "skill_growth",
                "source_slot",
                {
                    "field": "power",
                    "delta": int(growth[1]),
                    "when": {"kind": "opponent_defeated"},
                },
            )
        ], [], hits
    if attack and (
        growth := re.fullmatch(r"每应对成功1次，本技能威力永久\+(\d+)。", body)
    ):
        return [
            _branch(
                "skill_growth",
                "source_slot",
                {
                    "field": "power",
                    "delta": int(growth[1]),
                    "when": {"kind": "response_success"},
                },
            )
        ], [], hits
    if cost := re.fullmatch(r"本技能能耗固定为(\d+)。", body):
        branch = _branch(
            "current_cost",
            "source_slot",
            {"cost": int(cost[1])},
        )
        branch["phase"] = "on_use"
        return [branch], [], hits
    if attack and (items := conditional_modifier(body)):
        return items, [], hits
    if items := conditional_resource_gain(body, effects):
        return items, [], hits
    if m := re.fullmatch(r"(每次使用后，|应对状态：|回合结束时，)本技能能耗永久-(\d+)。", body):
        params = dict(amount=int(m[2]))
        if m[1] == "应对状态：":
            params["response"] = "status"
        op = _branch("permanent_discount", "source_slot", params)
        if m[1] == "回合结束时，":
            op["phase"] = "turn_end"
        return [op], [], hits
    if m := re.fullmatch(r"每使用1次其他(.+?)系技能，本技能能耗永久-(\d+)。", body):
        if canonical_element_type(m[1]) in ELEMENT_ALIASES.values():
            return (
                [
                    _branch(
                        "permanent_discount",
                        "source_slot",
                        dict(amount=int(m[2])),
                        element=m[1],
                        listen="other_slot",
                    )
                ],
                [],
                hits,
            )
    if items := conditional_layers(body, effects):
        return items, [], hits
    if response := re.fullmatch(r"(?:(.+)，)?应对(攻击|防御|状态)：(.+。)", body):
        kind_key = RESPONSES[response[2]]
        tail = response[3]
        interruption = re.fullmatch(r"(?:额外)?打断被应对技能。", tail)
        refund = tail == "造成打断，回复被打断技能能耗的能量。"
        stun = tail == "额外造成打断，且敌方下回合获得眩晕。"
        if m := re.fullmatch(r"下次攻击技能威力(\+|翻倍)(\d*)。", tail):
            mode = "multiply" if m[1] == "翻倍" else "add"
            value = int(m[2]) if m[2] else 2
            base = []
            if response[1]:
                base, pending, _ = infer(response[1] + "。", kind, effects, category)
                if pending:
                    return [], [body], hits
            base.append(
                _branch(
                    "next_attack_power",
                    "actor",
                    {"mode": mode, "value": value, "response": kind_key},
                )
            )
            return base, [], hits
        if tail == "减免的伤害变为回复自己生命。":
            base = []
            if response[1]:
                base, pending, _ = infer(response[1] + "。", kind, effects, category)
                if pending:
                    return [], [body], hits
            base.append(
                _branch("heal_from_damage_reduced", "actor", {"percent": 100, "response": kind_key})
            )
            return base, [], hits
        if interruption or refund or stun:
            base = []
            if response[1]:
                base, pending, _ = infer(response[1] + "。", kind, effects, category)
                if pending:
                    return [], [body], hits
        if interruption:
            return [*base, *_interrupt_actions(kind_key)], [], hits
        if refund:
            return (
                [
                    *base,
                    *_interrupt_actions(kind_key, category="status"),
                    _branch("refund_interrupted_energy", "actor", {"response": kind_key}),
                ],
                [],
                hits,
            )
        if stun:
            if stun := effects.get("眩晕"):
                return (
                    [
                        *base,
                        *_interrupt_actions(kind_key),
                        _branch(
                            "add_layers",
                            "opponent",
                            dict(effect_id=stun[0], layers=1, response=kind_key),
                        ),
                    ],
                    [],
                    hits,
                )
    if stun := re.fullmatch(r"(自己|敌方)下回合获得眩晕。", body):
        if effect := effects.get("眩晕"):
            target = "actor" if stun[1] == "自己" else "opponent"
            return [_branch("add_layers", target, dict(effect_id=effect[0], layers=1))], [], hits
    if m := re.fullmatch(r"若敌方本回合更换精灵，(敌方失去|自己回复)(\d+)点?能量。", body):
        op, target = ("energy_gain", "actor") if m[1] == "自己回复" else ("energy_loss", "opponent")
        return (
            [_branch(op, target, dict(amount=int(m[2]), when=dict(kind="opponent_switched")))],
            [],
            hits,
        )
    if m := re.fullmatch(r"自己回复(\d+)%生命，应对(攻击|防御|状态)：改为回复(\d+)%生命。", body):
        return (
            [
                _branch(
                    "response_recovery",
                    "actor",
                    dict(percent=int(m[1]), against=RESPONSES[m[2]], response_percent=int(m[3])),
                )
            ],
            [],
            hits,
        )
    if m := re.fullmatch(r"敌方失去(\d+)能量，应对(攻击|防御|状态)：改为敌方失去(\d+)能量。", body):
        return (
            [
                _branch(
                    "energy_loss",
                    "opponent",
                    dict(amount=int(m[1]), against=RESPONSES[m[2]], response_amount=int(m[3])),
                )
            ],
            [],
            hits,
        )
    if m := re.fullmatch(r"(?:减伤\d+%，)?应对(攻击|防御|状态)：使?敌方失去(\d+)能量。", body):
        return (
            [_branch("energy_loss", "opponent", dict(amount=int(m[2]), response=RESPONSES[m[1]]))],
            [],
            hits,
        )
    if m := re.fullmatch(r"(敌方获得[^，。]+)，且失去(\d+)能量。", body):
        if stats := changes(m[1] + "。", effects):
            return [*stats, _branch("energy_loss", "opponent", dict(amount=int(m[2])))], [], hits
    if m := re.fullmatch(r"每次使用其他(.+?)系技能后，本技能威力永久\+(\d+)。", body):
        if canonical_element_type(m[1]) in ELEMENT_ALIASES.values():
            return (
                [
                    _branch(
                        "slot_power",
                        "source_slot",
                        dict(mode="add", value=int(m[2])),
                        listen="other_slot",
                        element=m[1],
                    )
                ],
                [],
                hits,
            )
    if m := re.fullmatch(r"偷取敌方(\d+)能量。", body):
        return _steal("after_use", int(m[1])), [], hits
    if body == "应对状态：下次技能无需蓄力。":
        return (
            [
                _branch(
                    "add_layers",
                    "actor",
                    dict(effect_id="effect_next_charge_free", layers=1, response="status"),
                )
            ],
            [],
            hits,
        )
    if m := re.fullmatch(r"(?:减伤\d+%，)?应对(攻击|状态|防御)：(.+。)", body):
        tail = m[2]
        if re.fullmatch(
            r"(?:(?:自己|敌方)获得\d+层[^，。]+|(?:自己)?回复\d+(?:能量|%生命和\d+能量))。", tail
        ):
            actions, unmatched, _ = infer(
                "自己" + tail if tail.startswith("回复") else tail, "skill", effects, "status"
            )
            if actions and not unmatched:
                for action in actions:
                    action["params"]["response"] = RESPONSES[m[1]]
                return actions, [], hits
    if m := re.fullmatch(r"自己回复(\d+)%生命和(\d+)能量。", body):
        return (
            [
                _branch("heal_percent", "actor", {"percent": int(m[1])}),
                _branch("energy_gain", "actor", {"amount": int(m[2])}),
            ],
            [],
            hits,
        )
    # 状态技能常把资源回复与属性增益写在同一句。拆成独立提案，
    # 每个提案仍沿用现有的资源和分层状态执行器。
    if m := re.fullmatch(r"自己回复(\d+)能量和(\d+)%生命，并获得(.+)。", body):
        stats = changes(f"自己获得{m[3].replace('，', '和')}。", effects)
        if stats:
            return (
                [
                    _branch("energy_gain", "actor", {"amount": int(m[1])}),
                    _branch("heal_percent", "actor", {"percent": int(m[2])}),
                    *stats,
                ],
                [],
                hits,
            )
    if m := re.fullmatch(r"自己回复(\d+)能量，并获得(.+)。", body):
        stats = changes(f"自己获得{m[2].replace('，', '和')}。", effects)
        if stats:
            return (
                [_branch("energy_gain", "actor", {"amount": int(m[1])}), *stats],
                [],
                hits,
            )
    if m := re.fullmatch(r"自己回复(\d+)能量，己方队伍获得(\d+)次奉献：(.+)。", body):
        dedication, pending = dedication_gain(
            f"己方队伍获得{m[2]}次奉献：{m[3]}。"
        )
        if dedication and not pending:
            return [_branch("energy_gain", "actor", {"amount": int(m[1])}), *dedication], [], hits
    if m := re.fullmatch(r"自己回复(\d+)%生命，己方队伍获得(\d+)次奉献：(.+)。", body):
        dedication, pending = dedication_gain(
            f"己方队伍获得{m[2]}次奉献：{m[3]}。"
        )
        if dedication and not pending:
            return [
                _branch("heal_percent", "actor", {"percent": int(m[1])}),
                *dedication,
            ], [], hits
    # “额外获得威力”省略了主语，语义仍是同一个全技能威力状态。
    if m := re.fullmatch(
        r"自己获得全技能威力\+(\d+)，若敌方本回合更换精灵，额外获得威力\+(\d+)。", body
    ):
        base = changes(f"自己获得全技能威力+{m[1]}。", effects)
        extra = changes(f"自己获得全技能威力+{m[2]}。", effects)
        if base and extra and len(base) == len(extra) == 1:
            extra[0]["params"]["when"] = {"kind": "opponent_switched"}
            extra[0]["key"] = "switch_" + extra[0]["key"]
            return [*base, *extra], [], hits
    if items := changes(body, effects) or response_branches(body, effects, category):
        return items, [], hits
    if m := re.fullmatch(r"驱散敌方所有印记，每驱散1层，获得(物攻|魔攻)\+(\d+)%[。]", body):
        stat = "magic_attack" if m[1] == "魔攻" else "physical_attack"
        layers, remainder = divmod(int(m[2]), 10)
        if not layers or remainder:
            return [], [body], hits
        return (
            [
                _branch("dispel_all", "opponent_side", {"group": "mark"}),
                dict(
                    key="reward",
                    phase="after_dispel",
                    target="actor",
                    operation="reward_removed_marks",
                    revision=1,
                    params={"effect_id": f"effect_{stat}_up_layered", "layers_per_removed": layers},
                ),
            ],
            [],
            hits,
        )
    if re.fullmatch(r"(?:减伤\d+%，应对攻击：)?驱散敌方所有增益。", body):
        params = {"group": "positive"}
        if body.startswith("减伤"):
            params["response"] = "attack"
        return [_branch("dispel_all", "opponent", params)], [], hits
    if body == "驱散自己的减益。":
        return [_branch("dispel_all", "actor", {"group": "negative"})], [], hits
    if m := re.fullmatch(r"自己回复(\d+)能量。", body):
        return [_branch("energy_gain", "actor", {"amount": int(m[1])})], [], hits
    if m := re.fullmatch(r"自己回复(\d+)%生命。", body):
        return [_branch("heal_percent", "actor", {"percent": int(m[1])})], [], hits
    if m := re.fullmatch(r"(自己|敌方)获得(\d+)层([^，。]+)。", body):
        if info := effects.get(m[3]):
            effect, scope = info
            target = "actor" if m[1] == "自己" else "opponent"
            if scope == "side":
                target += "_side"
            return (
                [_branch("add_layers", target, dict(effect_id=effect, layers=int(m[2])))],
                [],
                hits,
            )
    if m := re.fullmatch(r"每次使用后，本技能(威力|连击数|能耗)永久\+(\d+)。", body):
        if m[1] == "威力":
            return (
                [_branch("slot_power", "source_slot", dict(mode="add", value=int(m[2])))],
                [],
                hits,
            )
        field = "hits" if m[1] == "连击数" else "energy"
        return (
            [_branch("skill_growth", "source_slot", dict(field=field, delta=int(m[2])))],
            [],
            hits,
        )
    if m := re.fullmatch(r"回合结束时，本技能威力永久\+(\d+)。", body):
        action = _branch("slot_power", "source_slot", {"mode": "add", "value": int(m[1])})
        action["phase"] = "turn_end"
        return [action], [], hits
    return [], [body], hits


def _steal(phase: str, amount: int) -> list[dict]:
    return [
        dict(
            key=part,
            phase=phase,
            target=target,
            operation="steal_energy",
            revision=1,
            listen="used_slot" if phase == "after_use" else "actor",
            params=dict(amount=amount, part=part),
        )
        for part, target in (("loss", "opponent"), ("gain", "actor"))
    ]


def _local(db: sqlite3.Connection) -> tuple[dict, dict, dict]:
    rows = list(
        db.execute("SELECT skill_name,skill_id FROM skill_definition WHERE deleted_at IS NULL "
                   "AND skill_id NOT GLOB 'core_wish_*'")
    )
    skills = dict(rows)
    if len(rows) != len(skills):
        raise ValueError("存在同名技能，需要稳定身份映射")
    elves = {}
    for elf, raw in db.execute(
        "SELECT elf_id,forms_json FROM elf_definition WHERE deleted_at IS NULL"
    ):
        obj = json.loads(raw or "{}")
        key = (obj.get("avatar_source") or {}).get("identity_key")
        if not key or key in elves:
            raise ValueError(f"形态身份缺失或重复 {elf}")
        elves[key] = elf
    effects = {}
    for eid, name, scope in db.execute(
        "SELECT effect_id,effect_name,owner_scope FROM effect_definition WHERE deleted_at IS NULL"
    ):
        if scope == "field":
            # 场地仅用标识查询，防止与同名异常状态混用。
            effects["field:" + eid] = (eid, scope)
        if scope in {"elf", "side"}:
            # 同名不同范围的状态不能按显示名匹配，留给显式规则绑定。
            effects[name] = None if name in effects else (eid, scope)
    for row in available_bundled_effects(db):
        effects["builtin:" + row["effect_id"]] = (row["effect_id"], row["owner_scope"])
    return skills, elves, effects


def _owners(root, elves):
    owners = defaultdict(list)
    seen = set()
    for row in _rows(root, "精灵列表"):
        cells = row.select("td")
        key = f"nrc:{text(cells[0])}:{normalize_avatar_identity(text(cells[2]))}"
        if key not in elves or key in seen:
            raise ValueError(f"未匹配或重复形态 {key}")
        seen.add(key)
        owners[unquote(cells[4].a["href"])].append(elves[key])
    if seen != elves.keys():
        raise ValueError(f"精灵列表缺少 {len(elves) - len(seen)} 条形态，拒绝生成残缺版本")
    return owners


def _basis(row, cells, description: str = ""):
    category = CATEGORIES[row["data-skill-catalog-category"]]
    element = canonical_element_type(row["data-skill-catalog-type"])
    if element not in ELEMENT_ALIASES.values():
        raise ValueError(f"属性未识别 {element}")
    power = text(cells[5])
    if not power.isdigit() and power not in {"—", "变化"}:
        raise ValueError(f"未识别威力 {power}")
    reduction = re.match(r"^减伤(\d+)%", text(cells[-1]))
    basis = dict(
        category=category,
        element=element,
        energy=int(text(cells[4])),
        power=int(power) if power.isdigit() else None,
        hits=1 if category in ("physical", "magic") else None,
        reduction=int(reduction[1]) if reduction else None,
        dedication_affected=affected_by_dedication(text(cells[-1])),
    )
    if "消耗全部能量" in description and "伤害" in description:
        basis["dynamic_power_rule"] = {
            "type": "all_energy_spent",
            "status": "pending_manual_formula",
            "unknown_factors": [
                "每点能量对应威力",
                "能量扣除与威力读取的先后",
                "外部能耗修正是否参与",
            ],
        }
    return basis


def generate(
    root: Path, db: sqlite3.Connection, reviewed: bytes, season: str, version: str,
    *, acceptance: bytes | None = None, profiles: bytes | None = None,
) -> Program:
    """全量生成已审规则、严格模板与待核分支，版本变化后绝不静默复用旧操作。"""
    skills, elves, effects = _local(db)
    owners = _owners(root, elves)
    pilot = compile_rules(reviewed)
    if pilot.rules.season != season:
        raise ValueError("已审规则不属于本赛季")
    reviewed_defs = {d.id: d for d in pilot.rules.definitions}
    reviewed_forms = {elf: d.id for d in reviewed_defs.values() for elf in d.elf_ids}
    profile_tables = load_profiles(profiles, season) if profiles is not None else {}
    used_profiles = set()
    output = []
    matched = set()
    for kind, table in [("skill", "技能列表"), ("trait", "特性图鉴")]:
        for row in _rows(root, table):
            source_key = row["data-skill-catalog-id"]
            if kind == "skill":
                cells = row.select("td")
                name = text(cells[1])
                href = unquote(cells[1].a["href"])
                description = text(cells[-1])
                if name not in skills:
                    raise ValueError(f"未绑定新技能 {name}")
                identity = skills[name]
                basis = _basis(row, cells, description)
                bindings = []
            else:
                name = text(row.select_one(".nrc-skill-catalog-card-name"))
                href = unquote(row.select_one("a[href]")["href"])
                description = text(row.select_one(".nrc-feature-card-description"))
                bindings = sorted(owners.pop(href, []))
                if not bindings:
                    raise ValueError(f"特性无对应形态 {href}")
                identities = {reviewed_forms[x] for x in bindings if x in reviewed_forms}
                if len(identities) > 1:
                    raise ValueError(f"特性形态绑定冲突 {href}")
                identity = next(iter(identities), f"trait_{source_key}")
                basis = None
            if not href.startswith("/nrc/") or not description:
                raise ValueError(f"来源链接或描述异常 {name}")
            branches, pending, hits = infer(description, kind, effects, basis and basis["category"])
            if rule := reviewed_defs.get(identity):
                matched.add(identity)
                if (
                    rule.name != name
                    or sorted(rule.elf_ids) != bindings
                    or rule.source != "https://wiki.biligame.com" + href
                    or not rule.provenance
                    or rule.provenance.source_key != source_key
                    or rule.provenance.description != description
                ):
                    raise ValueError(f"已审规则原文或绑定变更，需重新审核 {name}")
                # 旧审阅文件中少数选择技能只保存了选择元数据，未保存可执行分支。
                # 有分支时严格沿用审阅版本。分支为空时使用本轮清洗结果，避免
                # 生成只有 choices、无法执行的定义。
                # 本轮只补已确认的溢出治疗待办，已封存包不改写。其余已审分支仍锁定。
                confirmed_overheal_update = (
                    identity == "trait_skill_000240"
                    and rule.pending == ("累计溢出治疗转物攻",)
                    and not pending
                    and any(b["operation"] == "lifecycle_value" for b in branches)
                )
                if rule.branches and not confirmed_overheal_update:
                    branches = [b.model_dump() for b in rule.branches]
                    pending = list(rule.pending)
                    # 彼岸之手保留已审减费分支和键，仅追加用户确认的代付失败保护声明。
                    # 已封存旧包不变，该附加能力只进入新生成的版本。
                    if (identity == "rocom_skill_c06d754a7e" and not pending
                            and description == "造成物伤，自己每失去10%生命，本技能能耗-1。"
                            and not any(b["operation"] == "nonlethal_payment" for b in branches)):
                        branches.append(dict(
                            key="nonlethal_payment", operation="nonlethal_payment", revision=2,
                            target="source_slot", phase="on_use", listen="used_slot", params={},
                        ))
            if profile := profile_tables.get(identity):
                if (kind != "trait" or description != profile.description
                        or "https://wiki.biligame.com" + href != profile.source):
                    raise ValueError(f"选择表身份或原文变更，需重新审核 {name}")
                if branches:
                    raise ValueError(f"选择表与既有分支重叠，需逐项合并 {name}")
                branches, pending = profile_branches(profile)
                used_profiles.add(identity)
            if basis:
                basis["hits"] = hits
                if basis["category"] in ("physical", "magic") and not basis["power"] and not any(
                    (b["operation"], b["params"].get("mode")) in {
                        ("formation_modifier","sweep"),("adjacent_power","sum_third")
                    }
                    for b in branches
                ):
                    pending.append("动态威力待确认")
            for branch in branches:
                if branch["operation"] == "skill_grant":
                    grant = branch["params"]
                    if grant["kind"] == "bug_song_morph":
                        grant["replacement_id"] = skills["虫鸣"]
                    elif grant["kind"] == "sound_morph":
                        grant["skill_ids_filter"] = [skills[name] for name in (
                            "音波弹", "音爆", "金属噪音", "午夜噪音", "广播",
                        )]
                if branch["operation"] == "response_evolution":
                    targets = {}
                    for form_id in bindings:
                        raw = db.execute(
                            "SELECT forms_json FROM elf_definition WHERE elf_id=? "
                            "AND deleted_at IS NULL", (form_id,),
                        ).fetchone()
                        color = json.loads(raw[0]).get("form") if raw else None
                        if color not in ("白子", "黑子"):
                            raise ValueError(f"应对变身来源颜色未确认 {form_id}")
                        key = f"nrc:192:棋绮后{color}"
                        if key not in elves:
                            raise ValueError(f"缺少唯一的棋绮后目标身份 {key}")
                        targets[form_id] = elves[key]
                    branch["params"]["target_forms"] = targets
            topics = [k for k, v in TOPICS.items() if re.search(v, description)]
            output.append(
                dict(
                    kind=kind,
                    id=identity,
                    name=name,
                    elf_ids=bindings,
                    source="https://wiki.biligame.com" + href,
                    branches=branches,
                    pending=pending,
                    choices=(
                        [choice.model_dump() for choice in rule.choices]
                        if rule
                        else choice_metadata(description, effects, basis and basis["category"])
                    )
                    if kind == "skill"
                    else [],
                    provenance=dict(
                        source_key=source_key, description=description, topics=topics, basis=basis
                    ),
                )
            )
    if used_profiles != profile_tables.keys():
        raise ValueError("存在未绑定的特性选择表")
    if owners or matched != reviewed_defs.keys() - {DEFAULT_COMMON_SKILL_ID}:
        raise ValueError("存在未匹配的形态或已审规则")
    output.append(reviewed_defs[DEFAULT_COMMON_SKILL_ID].model_dump())
    if {x["id"] for x in output if x["kind"] == "skill"} != set(skills.values()):
        raise ValueError("站点技能与本地技能集合不符，请核对变动")
    program = compile_rules(
        encode(
            dict(
                format_version="battle-rules/1",
                season=season,
                version=version,
                definitions=output,
                charge_selection="locked/1",
                engine_min_version=ENGINE_VERSION,
                required_capabilities=[
                    dict(id=operation, revision=revision)
                    for operation, revision in sorted({
                        (branch["operation"], branch["revision"])
                        for definition in output for branch in definition["branches"]
                    })
                ],
                test_vectors=[vector.model_dump(mode="json") for vector in pilot.rules.test_vectors]
                + (json.loads(acceptance) if acceptance is not None else []),
            )
        )
    )
    if errors := check_references(db, program):
        raise ValueError("\n".join(errors))
    return program


def summarize(program: Program) -> dict:
    counts = Counter()
    groups = Counter()
    for d in program.rules.definitions:
        basis = d.provenance.basis if d.provenance else None
        if not d.pending:
            status = "modeled"
        elif d.branches or (basis and (basis.hits or basis.reduction)):
            status = "partial"
        else:
            status = "pending"
        counts[f"{d.kind}.{status}"] += 1
        if d.pending and d.provenance:
            groups.update(d.provenance.topics or ["其他"])
    return dict(
        definitions=len(program.rules.definitions),
        branches=len(program.branches),
        bindings=sum(len(d.elf_ids) for d in program.rules.definitions),
        counts=dict(counts),
        pending_topics=dict(groups.most_common()),
        fingerprint=program.fingerprint,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--reviewed", type=Path, required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--acceptance", type=Path, help="人工编写的验收向量 JSON 列表")
    parser.add_argument("--profiles", type=Path, help="独立的版本化特性入场选择表 JSON")
    parser.add_argument("--output", type=Path, help="显式指定才输出清洗结果，不修改数据库")
    args = parser.parse_args()
    try:
        with closing(connect(args.database)) as db:
            db.execute("BEGIN")
            program = generate(
                args.raw, db, args.reviewed.read_bytes(), args.season, args.version,
                acceptance=args.acceptance.read_bytes() if args.acceptance else None,
                profiles=args.profiles.read_bytes() if args.profiles else None,
            )
        result = summarize(program)
        data = encode(program.rules.payload())
        if args.output:
            args.output.parent.mkdir(exist_ok=True, parents=True)
            if args.output.exists():
                if digest(args.output.read_bytes()) != program.fingerprint:
                    raise ValueError("目标文件已存在且内容不同，需更换版本和输出路径")
                result["skipped"] = 1
            else:
                with args.output.open("xb") as file:
                    file.write(data)
                result["created"] = 1
        print(json.dumps({**result, "dry_run": not args.output, "errors": []}, ensure_ascii=False))
        return 0
    except (
        ValueError,
        KeyError,
        OSError,
        sqlite3.Error,
        IndexError,
        TypeError,
        AttributeError,
    ) as exc:
        print(json.dumps({"errors": [str(exc)]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
