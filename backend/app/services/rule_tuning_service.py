"""从不可变候选派生微调版本。只接受服务端列出的数值，不接受任意规则路径。"""

import hmac
import secrets
from contextlib import closing
from pathlib import Path

from app.battle_engine.catalog import load_version, stage, stored_version_file
from app.battle_engine.compiler import compile_rules
from app.battle_engine.schema import Branch, Definition
from app.schemas.rule_tuning import (
    Difference,
    Draft,
    Parameter,
    SaveDraft,
    SkillCatalog,
    SkillParameters,
    TuningResult,
    Version,
)
from app.services.data_packages.archive import encode
from app.services.data_packages.database import connect

_PREVIEW_KEY = secrets.token_bytes(32)
_BASIS = {
    "power": ("基础威力", 1, 9999),
    "energy": ("基础能耗", 0, 99),
    "hits": ("初始段数", 1, 99),
    "reduction": ("基础减伤（%）", 0, 100),
}
_TARGET = {"actor": "自己", "opponent": "敌方", "actor_side": "己方", "opponent_side": "敌方"}
_RESPONSE = {"attack": "攻击", "defense": "防御", "status": "状态"}


def _branch_fields(branch: Branch, effects: dict[str, str]) -> list[Parameter]:
    """明确列举可独立修改的值。标记、触发门槛和成对偷能不开放单边修改。"""
    op, params = branch.operation, branch.params
    if branch.revision != 1:
        return []
    response = params.get("response") or params.get("against")
    prefix = f"应对{_RESPONSE[response]} · " if response else ""
    if when := params.get("when"):
        prefix += "每单位 · " if when.get("per_unit") else "条件满足时 · "

    def field(key: str, label: str, maximum: int = 99) -> Parameter:
        return Parameter(
            branch=branch.key, field=key, label=label, value=params[key], minimum=1, maximum=maximum
        )

    if op in ("add_layers", "per_hit_effect", "response_layers", "reward_removed_marks"):
        if op == "per_hit_effect" and "effect_id" not in params:
            return []
        eid = params["effect_id"]
        if eid in ("effect_next_charge_free", "effect_charge_ready"):
            return []
        label = f"{_TARGET[branch.target]}{effects.get(eid, eid)}层数"
        if op == "reward_removed_marks":
            return [field("layers_per_removed", f"每驱散一层 · {label}")]
        if op == "response_layers":
            mode = "改为" if params["mode"] == "replace" else "额外"
            return [field("layers", label), field("response_layers", prefix + mode + label)]
        return [field("layers", prefix + label)]
    if op in ("fact_value", "lifecycle_value"):
        numeric = {
            "current_add",
            "current_percent_add",
            "current_cost_add",
            "current_damage_percent_add",
            "current_damage_multiply",
            "ordinary_percent_add",
            "ordinary_flat_add",
            "ordinary_permanent_flat_add",
            "ordinary_permanent_percent_add",
            "requested_physical_power",
            "protected_percent_add",
            "protected_flat_add",
            "protected_permanent_percent_add",
            "original_skill_permanent_reduce",
            "adjacent_passive_power_add",
            "adjacent_passive_cost_add",
            "adjacent_passive_growth_add",
            "adjacent_passive_growth_reduce",
            "permanent_add",
            "permanent_percent_add",
            "next_action_cost_add",
            "next_turn_uses_add",
            "movement_lock_turns",
            "carried_attack_poison_add",
        }
        if params["unit"] not in numeric:
            return []
        return [
            Parameter(
                branch=branch.key,
                field=key,
                label=f"{prefix}{'应对替代系数' if key == 'alternate' else '每单位系数'}"
                f" · {params['field']} ({params['unit']})",
                value=params[key],
                minimum=-9999 if params[key] < 0 else 0,
                maximum=9999,
            )
            for key in ("value", "alternate")
            if params.get(key) is not None
        ]
    if op == "opponent_cooldown":
        return [field("turns", prefix + "被应对技能冷却回合")]
    if op == "entry_copy_skill":
        return [field("discount", "入场复制技能减费")]
    if op == "skill_grant":
        if params["kind"] == "wing_drain_choice":
            return [field("cost_add", "追加选择能耗增量"),
                    field("lifesteal_percent", "追加选择吸血比例（%）", 999)]
        if params["kind"] == "focus_steal_choice":
            return [field("steal_amount", "追加选择偷能量")]
        return []
    if op in ("burst_modifier", "burst_use_count"):
        name = "use_count" if op == "burst_use_count" else params["field"]
        label = {"power": "威力", "energy": "能耗", "use_count": "使用次数"}[name]
        limit = 9999 if name == "power" else 99
        delta = params["delta"]
        if not delta:
            return []
        return [Parameter(
            branch=branch.key, field="delta", label=f"迸发 · {label}修正", value=delta,
            minimum=-limit if delta < 0 else 1, maximum=-1 if delta < 0 else limit,
        )]
    if op == "burst_inheritance" and params["field"] in ("power", "energy"):
        label = "威力" if params["field"] == "power" else "能耗"
        return [field("per_effect", "每种历史迸发的额外" + label, 9999)]
    if op == "threat_watch" and params["field"] != "departure":
        return [field("value", "满足致命威胁条件时的" + params["field"], 9999)]
    if op == "responded_skill_cost":
        return [field("amount", "被应对技能加费量")]
    if op == "milestone_growth":
        return [field("amount", "整局首次达标永久强化量", 9999)]
    if op == "adjacent_growth":
        result = [field("amount", "两侧技能永久强化量", 9999)]
        if params.get("alternate") is not None:
            result.append(field("alternate", prefix + "两侧技能永久强化量", 9999))
        return result
    if op == "formation_modifier" and "amount" in params:
        return [field("amount", prefix + "每单位增量", 9999)]
    if op in ("applied_status", "random_dedication", "cute_growth", "random_stat_allocation"):
        return [field("layers", prefix + "授予层数")]
    if op in ("timed_cost", "status_timed_cost"):
        return [field("amount", prefix + "能耗增量"), field("turns", "持续回合")]
    if op == "scale_layers":
        return [
            Parameter(
                branch=branch.key,
                field="multiplier",
                label=prefix + "状态层数倍率",
                value=params["multiplier"],
                minimum=2,
                maximum=99,
            )
        ]
    if op == "mark_healing":
        return [field("percent", "每层印记回复生命（%）", 100)]
    if op == "cute_recovery":
        return [field("percent", "实际新增萌化后的治疗比例（%）", 100)]
    if op == "staged_effect_power":
        # layers 是成对协议，不允许单边修改。
        return ([field("power", "实际新增状态后的本次威力增量", 9999)]
                if params["part"] == "power" else [])
    if op == "successor_benefit":
        return [field(key, label, 100 if key == "heal_percent" else 9999)
                for key, label in (("heal_percent", "下一只入场治疗比例（%）"),
                                   ("stat_percent", "下一只入场普通属性增益（%）"))
                if params.get(key)]
    if op == "history_layers":
        return [field("base", "首次施加层数"), field("per_use", "每次使用后增长层数")]
    if op == "overheal_layers":
        return [field("layers_per_step", "每次跨过溢出治疗门槛时施加层数")]
    if op == "heal_inversion":
        return [field("multiplier", "原始治疗请求转损血的倍率")]
    if op == "turn_reward":
        return [field("layers", "每单位累计奖励层数")]
    if op == "slot_power":
        if params["mode"] == "multiply":
            return [field("value", "永久威力倍率")]
        return [field("value", "永久威力增量", 9999)]
    if op == "skill_growth":
        return [field("delta", "永久段数增量" if params["field"] == "hits" else "永久能耗增量")]
    if op == "permanent_discount":
        timing = "回合末" if branch.phase == "turn_end" else "使用后"
        return [field("amount", prefix + timing + "永久减费")]
    if op == "conditional_modifier":
        name = {"power": "威力", "hits": "段数", "energy": "能耗"}[params["field"]]
        mode = {
            "add": "增量", "subtract": "减少量", "reduce": "减免",
            "multiply": "倍率", "set": "固定值",
        }[params["mode"]]
        condition = params.get("condition")
        label = "本次"
        if condition:
            label = "每单位" if condition.get("per_unit") else "条件满足时"
        return [
            field(
                "value",
                f"{label} · {name}{mode}",
                9999 if name == "威力" and mode != "倍率" else 99,
            )
        ]
    if op == "current_attack":
        name = "本次威力" if params["field"] == "power" else "本次段数"
        mode = {"multiply": "倍率", "add": "增量", "set": "固定值"}[params["mode"]]
        maximum = 9999 if params["field"] == "power" and mode != "倍率" else 99
        return [field("value", prefix + name + mode, maximum)]
    if op == "heal_percent":
        return [field("percent", prefix + "回复生命（%）", 100)]
    if op == "response_recovery":
        return [
            field("percent", "回复生命（%）", 100),
            field("response_percent", prefix + "改为回复（%）", 100),
        ]
    if op == "energy_loss":
        if "response_amount" in params:
            return [field("amount", "敌方扣能"), field("response_amount", prefix + "改为扣能")]
        return [field("amount", prefix + "敌方扣能")]
    if op == "energy_gain":
        return [
            field(
                "amount", prefix + ("每层回能" if params.get("per_opponent_effect") else "回复能量")
            )
        ]
    return []


def _parameters(d: Definition, effects: dict[str, str]) -> list[Parameter]:
    values = []
    if d.provenance and (basis := d.provenance.basis):
        for key, (label, low, high) in _BASIS.items():
            value = getattr(basis, key)
            if value is not None and value >= low:
                values.append(
                    Parameter(
                        branch=None, field=key, label=label, value=value, minimum=low, maximum=high
                    )
                )
    for branch in d.branches:
        values.extend(_branch_fields(branch, effects))
    return values


class RuleTuningService:
    def __init__(self, database: Path):
        self.database = database
        self.directory = database.parent / "rule-candidates"

    def versions(self) -> list[Version]:
        """按新到旧列出含技能基础面板的版本，排除早期局部机制试点。"""
        result = []
        for path in sorted(
            self.directory.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
        ):
            program = compile_rules(path.read_bytes())
            rules = program.rules
            if path != stored_version_file(
                self.directory, rules.season, rules.version, program.fingerprint,
            ):
                continue
            skills = [d for d in rules.definitions if d.kind == "skill"]
            if any(d.provenance and d.provenance.basis for d in skills):
                result.append(
                    Version(
                        season=rules.season,
                        version=rules.version,
                        fingerprint=program.fingerprint,
                        skill_count=len(skills),
                        note=rules.tuning.note if rules.tuning else None,
                    )
                )
        return result

    def _effects(self) -> dict[str, str]:
        with closing(connect(self.database)) as db:
            return dict(
                db.execute(
                    "SELECT effect_id,effect_name FROM effect_definition WHERE deleted_at IS NULL"
                )
            )

    def skills(self, season: str, version: str, fingerprint: str) -> SkillCatalog:
        rules = load_version(self.directory, season, version, fingerprint).rules
        effects = self._effects()
        return SkillCatalog(
            tuning=rules.tuning,
            skills=[
                SkillParameters(
                    skill_id=d.id,
                    name=d.name,
                    pending=d.pending,
                    description=d.provenance.description if d.provenance else d.source,
                    parameters=_parameters(d, effects),
                )
                for d in rules.definitions
                if d.kind == "skill"
            ],
        )

    def apply(self, request: Draft | SaveDraft) -> TuningResult:
        """预览与保存共享校验，封存前重新校验基线、变更、预览凭证和数据库引用。"""
        if (request.season, request.version) == (request.base_season, request.base_version):
            raise ValueError("请填写不同的目标版本，不能覆盖基线")
        program = load_version(
            self.directory, request.base_season, request.base_version, request.base_fingerprint
        )
        data = program.rules.payload()
        effects = self._effects()
        skills = {
            d.id: (d.name, row, {(p.branch, p.field): p for p in _parameters(d, effects)})
            for d, row in zip(program.rules.definitions, data["definitions"], strict=True)
            if d.kind == "skill"
        }
        differences = []
        seen = set()
        for change in request.changes:
            skill = skills.get(change.skill_id)
            if not skill or not (param := skill[2].get((change.branch, change.field))):
                raise ValueError(f"{change.skill_id} 无此可调参数，请核对版本与分支")
            name, row, _ = skill
            key = change.skill_id, change.branch, change.field
            if key in seen:
                raise ValueError(f"{name} 的{param.label}重复调整")
            seen.add(key)
            if param.value != change.before or change.after == change.before:
                raise ValueError(f"{name} 的{param.label}原值不符或未改变")
            if not param.minimum <= change.after <= param.maximum:
                raise ValueError(
                    f"{name} 的{param.label}应在 {param.minimum} 至 {param.maximum} 之间"
                )
            if change.branch is None:
                target = row["provenance"]["basis"]
            else:
                target = next(b["params"] for b in row["branches"] if b["key"] == change.branch)
            target[change.field] = change.after
            differences.append(Difference(**change.model_dump(), name=name, label=param.label))
        data.update(
            season=request.season,
            version=request.version,
            tuning=request.model_dump(mode="json", exclude={"season", "version", "preview_token"}),
        )
        # 包内验收样例随派生版本运行。仅迁移样例的版本标签，保留定义摘要与预期决策，
        # 相关定义或行为改变时仍由编译器阻止封存。真实对局和旧版样例均不改动。
        for vector in data.get("test_vectors", ()):
            for effect in vector["use"].get("pre_damage_effects", ()):
                if (effect["season"], effect["version"]) == (
                    request.base_season, request.base_version,
                ):
                    effect.update(season=request.season, version=request.version)
        raw = encode(data)
        token = hmac.digest(_PREVIEW_KEY, raw, "sha256").hex()
        commit = isinstance(request, SaveDraft)
        if commit and not hmac.compare_digest(token, request.preview_token):
            raise ValueError("预览已失效，请重新预览调整")
        report = stage(raw, self.database, self.directory, commit=commit)
        if report["errors"]:
            raise ValueError(
                "当前数据引用校验失败，请核对数据包。\n" + "\n".join(report["errors"][:5])
            )
        return TuningResult(
            fingerprint=report["fingerprint"],
            differences=differences,
            preview_token=None if commit else token,
            created=report["created"],
            already_staged=report["already_staged"],
        )
