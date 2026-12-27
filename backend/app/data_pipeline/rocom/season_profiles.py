"""离线展开页转入场选择表。只解析已保存 HTML，未知标签报错，不执行页面脚本。"""

import argparse
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup, Tag

from app.battle_engine.profile_rules import ProfileCatalog
from app.core.element_aliases import canonical_element_type
from app.services.data_packages.archive import digest, encode

SOURCES = {
    "稀兽花宝": ("trait_skill_000121", "根据自己的血脉，入场时获得不同效果。", 18),
    "契约的形状": ("trait_skill_000056", "根据捕捉所用的咕噜球，入场时获得不同效果。", 31),
    "游戏的本质（滴廿豚）": (
        "trait_dc5g_cde402e5e70b3f", "入场时随机获得1~20点，在场时双方根据点数获得不同效果。", 20,
    ),
    "游戏的本质（滴溜豚）": (
        "trait_dc5g_b94c4ce38083a1", "入场时随机获得1~6点，在场时双方根据点数获得不同效果。", 6,
    ),
}
STATS = {
    "物攻": ("physical_attack",), "魔攻": ("magic_attack",),
    "物防": ("physical_defense",), "魔防": ("magic_defense",), "速度": ("speed",),
    "双攻": ("physical_attack", "magic_attack"),
    "双防": ("physical_defense", "magic_defense"),
    "双攻、双防、速度": (
        "physical_attack", "magic_attack", "physical_defense", "magic_defense", "speed",
    ),
    "技能威力": ("power",), "所有技能能耗": ("energy",), "技能能耗": ("energy",),
    "连击次数": ("hits",), "连击数": ("hits",), "吸血": ("lifesteal",),
}
STATUSES = {"中毒": "effect_poison", "灼烧": "effect_burn", "冻结": "effect_freeze",
            "星陨印记": "effect_starfall_mark"}


def _text(node: Tag, selector: str) -> str:
    found = node.select_one(selector)
    if found is None:
        raise ValueError(f"效果表缺少字段 {selector}")
    return found.get_text(" ", strip=True)


def _effects(row: Tag, stage: str) -> list[dict]:
    result = []
    for node in row.select(".sd-t-mechanism-effect"):
        target = _text(node, ".sd-t-target")
        targets = {"自身": ("actor",), "对手": ("opponent",),
                   "场上所有精灵": ("actor", "opponent")}.get(target)
        if targets is None:
            raise ValueError(f"未知效果目标 {target}")
        label = _text(node, ".sd-t-effect-label").removeprefix("获得")
        raw = _text(node, ".sd-t-effect-value").replace("−", "-")
        if not re.fullmatch(r"[+-]?\d+(?:%|层)?", raw):
            raise ValueError(f"未知数值 {raw}")
        parsed = int(raw.rstrip("%层"))
        for target in targets:
            value = parsed
            if label in STATS:
                prefix = "presence" if stage == "presence" else (
                    "trait" if target == "actor" else "ordinary"
                )
                suffix = "percent" if raw.endswith("%") else "flat"
                unit = f"{prefix}_{suffix}" + ("" if stage == "presence" else "_until_exit")
                fields = STATS[label]
            elif label in STATUSES:
                fields, unit = (STATUSES[label],), "requested_layers"
            elif label in ("回复生命", "失去生命"):
                fields = ("hp",)
                unit = "requested_max_hp_percent" if label == "回复生命" else (
                    "requested_max_hp_loss_percent"
                )
            elif label == "能量":
                fields = ("energy",)
                unit = "requested_energy_gain" if value > 0 else "requested_energy_loss"
                value = abs(value)
            else:
                raise ValueError(f"未知效果标签 {label}")
            result.extend(dict(stage=stage, target=target + "_side" if f == "effect_starfall_mark"
                               else target, field=f, value=value, unit=unit) for f in fields)
    if not result:
        raise ValueError("空效果行不能被当作已完成规则")
    return result


def extract_profiles(raw: bytes, *, soft_bundle: bool | None = None) -> ProfileCatalog:
    """校验 HTML 摘要和明确表长。柔软球随机组合未确认时保留独立待办。"""
    payload = json.loads(raw)
    records = payload["records"]
    if payload.get("errors") or len(records) != 4 or {r["page"] for r in records} != SOURCES.keys():
        raise ValueError("展开来源不完整或含重复页面")
    profiles = []
    for record in records:
        page = record["page"]
        trait_id, description, count = SOURCES[page]
        if digest(record["html"].encode("utf8")) != record["sha256"]:
            raise ValueError(f"展开 HTML 摘要不符 {page}")
        soup = BeautifulSoup(record["html"], "html.parser")
        rows = soup.select(".sd-t-mechanism-row")
        if len(rows) != count:
            raise ValueError(f"效果表行数发生变化，需重新审核 {page}")
        cases = []
        for index, row in enumerate(rows, 1):
            if page == "契约的形状" and index >= 13:
                if index == 13:
                    if soft_bundle is None:
                        cases.append(dict(key="soft", label="柔软咕噜球待确认随机结果", effects=[],
                                          pending=["速度与连击是否成组尚待审核"]))
                    continue
                if soft_bundle is None:
                    continue
                effects = _effects(row, "entry")
                # 只有速度、连击这一行存在随机分组歧义，双攻和双防仍各为一项结果。
                groups = [[e] for e in effects] if index == 19 and not soft_bundle else [effects]
                for group_index, group in enumerate(groups, 1):
                    cases.append(dict(
                        key=f"soft_{index - 13}_{group_index}",
                        label=row.get_text(" ", strip=True), effects=group, pending=[],
                    ))
                continue
            label = _text(row, ".sd-t-mechanism-identity")
            stage = "entry"
            if page.startswith("游戏的本质"):
                match = re.match(r"(\d+) 点", label)
                if match is None or int(match[1]) != index:
                    raise ValueError("骰子点数不连续")
                key = f"roll_{index}"
                stage = "turn_end" if "回合结束" in label else (
                    "action_finished" if "行动后" in label else "presence"
                )
            elif page == "稀兽花宝":
                key = canonical_element_type(label.removesuffix("血脉"))
            else:
                key = f"ball_{index}"
            cases.append(dict(key=key, label=label, effects=_effects(row, stage), pending=[]))
        if page == "稀兽花宝":
            cases.extend(dict(key=k, label=label, effects=[], pending=[]) for k, label in (
                ("leader", "首领血脉无额外效果"), ("pollution", "污染血脉无额外效果"),
                ("off_type", "奇异血脉无额外效果"),
            ))
        profiles.append(dict(trait_id=trait_id, name=page, description=description,
                             source=record["source"], html_sha256=record["sha256"], cases=cases))
    return ProfileCatalog(format_version="trait-profiles/1", season="S5", profiles=profiles)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-expanded", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--soft-bundle", choices=("yes", "no"))
    args = parser.parse_args()
    catalog = extract_profiles(args.source_expanded.read_bytes(), soft_bundle=(
        None if args.soft_bundle is None else args.soft_bundle == "yes"
    ))
    data = encode(catalog.model_dump(mode="json"))
    if args.output.exists() and args.output.read_bytes() != data:
        raise ValueError("输出已存在且不同，请使用新的表版本")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(json.dumps(dict(profiles=len(catalog.profiles),
                          cases=sum(len(p.cases) for p in catalog.profiles),
                          sha256=digest(data)), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
