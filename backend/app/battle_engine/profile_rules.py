"""入场选择表的声明与编译。数据表不含代码，不自行抽取随机结果。"""

import json
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from app.battle_engine.schema import Frozen, Identifier, Key

if TYPE_CHECKING:
    from app.battle_engine.compiler import Program
    from app.battle_engine.schema import Use

ProfileStage = Literal["entry", "presence", "turn_end", "action_finished"]
ProfileUnit = Literal[
    "trait_flat_until_exit", "trait_percent_until_exit",
    "ordinary_flat_until_exit", "ordinary_percent_until_exit",
    "presence_flat", "presence_percent", "requested_layers",
    "requested_max_hp_percent", "requested_max_hp_loss_percent",
    "requested_energy_gain", "requested_energy_loss",
]
PHASES = {"entry": "entry", "presence": "on_use", "turn_end": "turn_end",
          "action_finished": "reaction"}


class ProfileValue(Frozen):
    """每个值都明确目标、时点及生命周期，异常继续引用统一状态定义。"""

    stage: ProfileStage
    target: Literal["actor", "opponent", "actor_side", "opponent_side"]
    field: Key
    value: int = Field(strict=True)
    unit: ProfileUnit

    @model_validator(mode="after")
    def semantics(self) -> Self:
        side_target = self.target in ("actor_side", "opponent_side")
        if side_target != (self.field == "effect_starfall_mark"):
            raise ValueError("星陨使用阵营归属，其余选择表效果使用精灵归属")
        stats = {"physical_attack", "magic_attack", "physical_defense", "magic_defense", "speed"}
        if self.unit.endswith("percent_until_exit") or self.unit == "presence_percent":
            allowed = stats | {"lifesteal"}
        elif self.unit.endswith("flat_until_exit") or self.unit == "presence_flat":
            allowed = {"power", "energy", "hits", "speed"}
        elif self.unit == "requested_layers":
            allowed = {"effect_poison", "effect_burn", "effect_freeze", "effect_starfall_mark"}
        elif "energy" in self.unit:
            allowed = {"energy"}
        else:
            allowed = {"hp"}
        if self.field not in allowed or self.value == 0:
            raise ValueError("选择表字段与数值单位不匹配")
        if self.unit.startswith("requested_") and self.value < 0:
            raise ValueError("资源及层数请求使用正数与明确增减单位")
        if self.unit.startswith("trait_") and (self.stage != "entry" or self.target != "actor"):
            raise ValueError("特性入场增益只能赋予持有者")
        if self.unit.startswith("ordinary_") and (
            self.stage != "entry" or self.target != "opponent" or self.value >= 0
        ):
            raise ValueError("选择表普通减益只能在入场时赋予对手")
        if self.unit.startswith("presence_") != (self.stage == "presence"):
            raise ValueError("在场光环不能作为永久增益或反复叠加入场增益")
        return self


class ProfileCase(Frozen):
    key: Key
    label: Identifier
    effects: tuple[ProfileValue, ...]
    pending: tuple[Identifier, ...] = ()


class TraitProfile(Frozen):
    trait_id: Key
    name: Identifier
    description: Identifier
    source: str = Field(pattern=r"^https://wiki\.biligame\.com/nrc/")
    html_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    cases: tuple[ProfileCase, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_cases(self) -> Self:
        if len({c.key for c in self.cases}) != len(self.cases):
            raise ValueError("选择表选项重复")
        for case in self.cases:
            keys = {(e.stage, e.target, e.field, e.unit) for e in case.effects}
            if len(keys) != len(case.effects):
                raise ValueError("同一选项含重复效果")
        return self


class ProfileCatalog(Frozen):
    format_version: Literal["trait-profiles/1"]
    season: Key
    profiles: tuple[TraitProfile, ...]

    @model_validator(mode="after")
    def unique_profiles(self) -> Self:
        if len({p.trait_id for p in self.profiles}) != len(self.profiles):
            raise ValueError("特性选择表重复")
        return self


def load_profiles(raw: bytes, season: str) -> dict[str, TraitProfile]:
    """拒绝重复 JSON 键，避免维护数值时静默覆盖选项。"""
    from app.battle_engine.compiler import _unique

    catalog = ProfileCatalog.model_validate(json.loads(raw, object_pairs_hook=_unique))
    if catalog.season != season:
        raise ValueError("选择表不属于当前赛季")
    return {p.trait_id: p for p in catalog.profiles}


def profile_branches(profile: TraitProfile) -> tuple[list[dict], list[str]]:
    """将同字段的选择值合并为版本化能力，所有选项与来源摘要进入规则包。"""
    groups = {}
    for case in profile.cases:
        for effect in case.effects:
            key = (effect.stage, effect.target, effect.field, effect.unit)
            groups.setdefault(key, {})[case.key] = effect.value
    unresolved = tuple(c.key for c in profile.cases if c.pending)
    branches = [dict(
        key=f"profile_{index}", operation="profile_effect", revision=1,
        phase=PHASES[stage], target=target, listen="actor",
        params=dict(trait_id=profile.trait_id, stage=stage, field=field, unit=unit,
                    values=values, options=[c.key for c in profile.cases],
                    unresolved=unresolved, source_digest=profile.html_sha256),
    ) for index, ((stage, target, field, unit), values) in enumerate(groups.items(), 1)]
    pending = [f"{c.label}：{reason}" for c in profile.cases for reason in c.pending]
    return branches, pending


def unresolved_profile_adapter(program: "Program", use: "Use", fields: set[str]) -> bool:
    """这些表尚未接入正式快照消费者，不能静默按无加成给出支付或伤害。"""
    forms = {use.form_id}
    if use.conditions and use.conditions.opponent_form_id:
        forms.add(use.conditions.opponent_form_id)
    return any(
        item.branch.operation == "profile_effect" and item.mechanism.field in fields
        and forms.intersection(item.definition.elf_ids)
        for item in program.branches
    )
