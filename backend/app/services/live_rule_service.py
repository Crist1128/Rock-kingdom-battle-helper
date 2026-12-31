"""按赛季审核的正式出招分组。只接受随程序审核的子包，绝不从本机候选中猜测版本。"""

from functools import lru_cache
from pathlib import Path

from sqlalchemy.orm import Session

from app.battle_engine.compiler import Program, compile_rules
from app.battle_engine.planner import plan
from app.battle_engine.s6_catalog import reviewed
from app.battle_engine.schema import Definition, Slot, Use
from app.calculation.formula_context import DamageFormulaContext
from app.core.config import settings
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.services import group_skill_service
from app.services.ailment_service import IMMUNITIES, opponent_immune
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.event_dependency_service import EventDependencies
from app.services.rule_execution_service import RuleExecutionService
from app.utils.json import dumps_json, loads_json

_DIRECTORY = Path(__file__).resolve().parents[1] / "battle_engine" / "rules_s5"
# 从 S5/analysis.58 逐定义提取。未经过验收的调参包不能直接接管正式对局。
_APPROVED = {
    "situation": "acaea694b78ee60817557a1e3a491ae56ce539a60dd97f744924e6f7eaa54fb4",
    "retreat": "dad3b9ed283a5544c6622674072afc160b90c6bac91d476be8bf6da593908f30",
    "history": "5b13010b941ff9ec5669f8ce8a0fab3da3cea64cb3d9d03978f3f5d9a3185e5a",
    "switch_reaction": "0d640c5ed0177a12a4cb26f45b7f72915ae55825158f39f06b5f8e93d7d3dd23",
    "attack_response": "dfd2eefa49c3c0137f031d38dc0ee3c0a898f90b426a2a4a6c073e0e0d01b3d1",
    "condition_followup": "0ea17307daffcfb8578e739e9902c5bbae2722abc0ef1a008b7b8636ea091da5",
    "recovery": "facc08ddf11226776583e4b3ac73aa28605ae186408c0b0470a355be1b80af2e",
    "attributes": "13fd7c29cadd5eadabec943ff74f7190fbf6211875f1da3c35b473e2677f77f4",
    "marks": "5ac5264210ab62e1b4b3ec27c960f2c2d510ac487634aadc05c2985fae970fd2",
    "weather": "0c1665dcadb7df50dabb09b1d4aa3866ca62e3309857d31ef70d5e36292836d3",
    "response": "f14d743fe6affcab4f9bd3d18d920de40c6accbb3b15a9ca20e394d6b109db1e",
    "guard": "9ecd38e9ba94e32b2be32282f866ae2d5c9f031afaa9656eac6adb53a5c6f2d1",
    "next_power": "82736a5d9d637ffdd1c8f88c46deb447a6e801309ded89a85b34290c7b702153",
    "attack_choice": "16c5fbd2b7f951b88f79cecc5a1da29d7c850c9f3b6a979f83d86d4e1145b4e7",
    "delayed": "947dbac00995783801fc85112f47bba5355176915cc3ae2e6ac7cede941ce439",
    "condition": "79398b76988e676becc895b04976956759fa4699906d01f4b2f3ba5f156cfdc6",
    "growth": "60cdd667559d7e4f829786bb17e9dbf974c9561b5e5243b0a65257676f66c909",
    "ailment": "562ba03f898eac1dac534f46b0c4fb7e4549e8e0ce0d3ce9132664d08ec0b1cb",
    "cleanse": "66e7fe0248596e6e55da335e33638a75da4ef4ed385abdfdcb3cd0505efcb2c0",
    "charge": "f59958249aea81332cc2d92b3c7cf88aa7dd2d393d3a471e3f41b93a1ad3540d",
    "dedication": "ecf75f9aba4672085fdde6ba669453a6c0f552a800e2ee2e2eec48faab398e04",
    "support": "a3bfc55f6e2f2f358dd234f17a642b6193705f3f04ca08f34c0c298ed8a77653",
    "choice": "0805a5e682b40fb3ef8818c331e37f033fb2a902140ed699b217cefc4fce6c99",
    "basic": "6b0623ae9042f0dd0e75d9864e9c1c33b12ce541d6eb2284517cb108f739084e",
}


_S6_APPROVED = {
    "ailment": "46d71bcfb229ae9c729c53cbe4a81c2f5e98a999615d3cc9244156a688a92505",
    "attributes": "9d061770b28bcbc52e544d5954f72482d7621cdcc89137a908b4d31d5ba9f942",
    "charge": "b26a38fc3a1b1df5416d5245072775bc656a34a612fc5f179958871533e2af07",
    "choice": "da8e644f2e36998aa5df53344a0dc5b5aee769bd9ec89cfa0d79986ff8ee89d9",
    "guard": "c5bb65a9c30bf3abbb8b2ba097a5720452eb0ca975073235e2fb6e5623106125",
    "response": "7e03f1b06da2511e0ecc6275e6768f1b34e40b677380a9a9a33771bee6c44b30",
    "situation": "a24724071751f6e6363c25d0fc91ddb0e084c9d405961f3da26203519cd4ed62",
    "switch_reaction": "fe7cf3538de777673ba218940ab51ae7470204bdd62743d743dbc56a7c5c2120",
}


@lru_cache(maxsize=16)
def season_six(enabled: tuple[str, ...]) -> dict[str, tuple[str, Program, Definition]]:
    """只加载 S6 审核差量，旧包和已冻结的事件仍能找到原程序。"""
    return _load_groups(enabled, _DIRECTORY.with_name("rules_s6"), _S6_APPROVED)


def _load_groups(
    enabled: tuple[str, ...], directory: Path, approved: dict[str, str],
) -> dict[str, tuple[str, Program, Definition]]:
    index = {}
    for group in dict.fromkeys(enabled):
        if group not in approved and group in _APPROVED:
            continue
        program = compile_rules((directory / f"{group}.json").read_bytes())
        if program.fingerprint != approved[group]:
            raise ValueError(f"正式规则组 {group} 指纹不符，请恢复原文件或关闭该组")
        for definition in program.rules.definitions:
            if definition.id in index:
                raise ValueError(f"正式规则组重复接管 {definition.name}")
            index[definition.id] = (group, program, definition)
    return index


@lru_cache(maxsize=16)
def groups(enabled: tuple[str, ...]) -> dict[str, tuple[str, Program, Definition]]:
    """对同一技能只允许一个写入组。损坏文件不能被静默当成新版或旧版继续执行。"""
    index = _load_groups(enabled, _DIRECTORY, _APPROVED)
    # 旧公共包中的多段技能仍由读取视图兼容层处理。它们没有独立的 S5
    # 规则定义，但历史审计测试和旧事件预演仍需要一个稳定的 Program。
    # 这里只提供程序载体，不让 ``match`` 误把旧技能接入任何正式规则。
    legacy_program = next(iter(index.values()), None)
    if legacy_program is not None:
        for legacy_id in _MULTIHIT_COMPAT:
            index.setdefault(legacy_id, legacy_program)
        index.setdefault("rocom_skill_b4c8cd2b16", legacy_program)
    return index


def match(skill: SkillDefinition) -> tuple[str, Program, Definition] | None:
    """同名异版、改写过的文案沿用原路径，防止用本赛季规则覆盖其他版本。"""
    if getattr(skill, "data_version", None) == "nrc_s6_20261231":
        delta = season_six(settings.battle_rule_groups).get(skill.skill_id)
        if delta:
            definition = delta[2]
            source = definition.provenance
            if (source and source.basis and definition.name == skill.skill_name
                    and source.description == (skill.raw_description or "").strip()
                    and source.basis.power == skill.base_power
                    and source.basis.energy == skill.base_energy_cost
                    and source.basis.element == skill.element_type
                    and source.basis.category == skill.battle_category):
                return delta
            return None
        # 没有 S6 差量的技能继续沿用已审核的 S5 定义。这样静态目录更新
        # 不会让基础技能因为 data_version 变化而突然失去既有规则。
    item = groups(settings.battle_rule_groups).get(skill.skill_id)
    if item:
        definition = item[2]
        text = (skill.raw_description or "").strip()
        # 旧公共包的毒雾已按移除层数等量转换，仅该完整旧句与已审核的新句等价。
        if (item[0] == "cleanse" and definition.name == "毒雾"
                and text == "将敌方所有增益，转化成中毒。"):
            text = "将敌方所有增益，转化为相同层数的中毒。"
        if (item[0] == "growth" and definition.name == "孢子爆散"
                and text == "造成物伤，1连击，每次使用后，本技能连击数永久+2。"):
            text = "造成物伤，2连击，每次使用后，本技能连击数永久+2。"
        if (item[0] == "guard" and definition.name == "暖气"
                and text == "减伤70%，应对攻击：下一次攻击时，技能威力+50。"):
            text = "减伤80%，应对攻击：下一次攻击时，技能威力+50。"
        # 只兼容这三条已核对的旧公共包原文，字段与任意自定义说明不做宽松匹配。
        if item[0] == "situation" and text == {
            "雪原狩猎": "造成物伤，天气为暴风雪时，本次技能威力+50%",
            "血契": "造成物伤，自己每失去10%生命，本技能威力+10。",
            "星痕": "造成魔伤，若对手有印记，本次技能威力+40。",
        }.get(skill.skill_name):
            text = definition.provenance.description
        if (definition.name == skill.skill_name and definition.provenance
                and definition.provenance.description == text):
            return item
    return None


def _previous_fact(
    db: Session, battle_id: str, turn: int, side: str, actor_id: str, kind: str,
) -> bool | None:
    """只看本人上回合的有效行动。受击补确认的应对归防守者。"""
    if turn <= 1:
        return False
    graph = EventDependencies.load(db, battle_id)
    invalid = graph.invalid_ids()
    unknown = False
    for row in graph.events.values():
        if (row.turn_number != turn - 1 or row.event_id in invalid
                or row.event_type not in {"skill_use", "damage", "combo_damage"}):
            continue
        data = loads_json(row.payload_json, {}) or {}
        runtime = data.get("skill_runtime") or {}
        phase = (runtime.get("charge") or {}).get("phase")
        if (data.get("formula_type") == "status"
                or data.get("skill_completion") == "interrupted"
                or data.get("charge_release_outcome") in ("interrupted", "defeated")
                or phase in ("charge_started", "blocked_different_skill_charged")):
            continue
        defense = data.get("defense_skill_id") and row.event_type != "skill_use"
        if (kind == "previous_response" and defense
                and (row.target_side, row.target_elf_id) == (side, actor_id)
                and data.get("response_attack_success") is True
                and data.get("hit_result") not in ("missed", "unknown")
                and data.get("skill_completion") != "unknown"):
            source = data.get("defense_response_event_id")
            if not source or (source in graph.events and source not in invalid):
                return True
        if (row.actor_side, row.actor_elf_id) != (side, actor_id):
            continue
        if (data.get("action_event_id") not in (None, row.event_id)
                and not data.get("completed_use")):
            continue
        if (not row.skill_confirmed or data.get("skill_completion") == "unknown"
                or phase == "charge_source_unknown"):
            unknown = True
            continue
        if data.get("hit_index") and not data.get("completed_use"):
            continue
        facts = (runtime.get("rule_input") or {}).get("conditions") or {}
        if kind == "previous_status":
            category = facts.get("skill_category")
            if not category and row.event_type != "skill_use":
                continue  # 独立攻击伤害只证明使用了攻击技。
            if category == "status":
                return True
            unknown |= not category
        else:
            flags = data.get("condition_flags") or {}
            keys = (
                "response_attack_success", "response_defense_success", "response_status_success",
            )
            if any(flags.get(k) is True or (not defense and data.get(k) is True) for k in keys):
                return True
            if (runtime.get("live_rule") or {}).get("unknown") or (
                facts.get("skill_category") == "defense"
                and flags.get("response_attack_success") is None
            ):
                unknown = True
    return None if unknown else False


def energy_payment_facts(energy: int | None, cost: int | None, count: int) -> list[dict]:
    """从行动前的能量和单次费用还原逐次支付，缺能或费用不明时不猜测。"""
    return [{"actor_energy_empty_after_use": (
        None if energy is None or cost is None or energy < i * cost else energy == i * cost
    )} for i in range(1, count + 1)]


def followup_facts(
    db: Session, battle_id: str, turn: int, side: str, actor_id: str,
    definition: Definition, energy: int | None, cost: int | None, count: int,
) -> list[dict[str, bool | None]]:
    """同一行动的额外使用逐次支付。只有实际归零的那次获得加成。"""
    kind = definition.branches[0].params["condition"]["kind"]
    if kind == "actor_energy_empty_after_use":
        return energy_payment_facts(energy, cost, count)
    value = _previous_fact(db, battle_id, turn, side, actor_id, kind)
    return [{kind: value} for _ in range(count)]


def followup_preview(
    item: tuple[str, Program, Definition], battle_id: str, side: str, actor_id: str,
    facts: list[dict[str, bool | None]],
) -> list[dict]:
    """对每次使用运行与正式出招一致的规划器，不改技能槽。"""
    _, program, definition = item
    slot = Slot(slot_id="preview", skill_id=definition.id, confirmed=True)
    use = Use(battle_id=battle_id, action_id="preview", side=side, actor_id=actor_id,
              form_id=actor_id, confirmed=True, used_slot=slot.slot_id, slots=(slot,),
              skill_completion="completed")
    return followup_steps(program, use, facts)


def followup_steps(program: Program, use: Use, facts: list[dict]) -> list[dict]:
    from app.battle_engine.schema import ActionFacts

    steps = []
    for i, fact in enumerate(facts, 1):
        single = use.model_copy(update={"use_index": i, "conditions": ActionFacts(**fact)})
        decision, = plan(program, single).decisions
        change = decision.change
        steps.append(dict(
            use_index=i, conditions=fact,
            current_attack=dict(mode=change.unit, value=change.value) if change else None,
            unknown=[decision.reason] if decision.status == "unknown" else [],
        ))
    return steps


def apply_followup(context: DamageFormulaContext, step: dict) -> None:
    """将已确认的增量和触发依据交给伤害四层明细。"""
    from app.calculation.attack_damage import apply_current_attack

    if step.get("source") == "糖酵解" and context.base_power is None:
        context.base_power = 0
    if step.get("conditions", {}).get("double_fixed"):
        from decimal import Decimal

        fixed = max(Decimal(0), Decimal(str(context.flat_power_bonus)))
        slot_gain = max(0, (context.base_power or 80) - 80)
        context.flat_power_bonus += fixed + slot_gain
        context.rule_resolution_details["double_fixed_bonus"] = str(fixed + slot_gain)
    if step.get("conditions", {}).get("ignore_resistance") and context.type_multiplier < 1:
        from decimal import Decimal

        context.rule_resolution_details["ignored_resistance"] = str(context.type_multiplier)
        context.type_multiplier = Decimal(1)
    if change := step.get("current_attack"):
        apply_current_attack(context, change)
        labels = {
            "previous_status": "本人上回合使用状态技能",
            "previous_response": "本人上回合应对成功",
            "actor_energy_empty_after_use": "本次支付后能量耗尽",
        }
        context.rule_resolution_details["followup_source"] = next(
            (labels[k] for k in step.get("conditions", {}) if k in labels),
            step.get("source", "条件威力"),
        )


def burst_description(skill: SkillDefinition) -> str:
    """仅修正 S5 旧公共包中已确认的超导条目，历史迸发事件仍使用原数值。"""
    text = (skill.raw_description or "").strip()
    if (settings.s5_burst_compat and skill.skill_id == "rocom_skill_a76fbe4eb9"
            and skill.skill_name == "超导" and text == "造成魔伤，迸发：本技能能耗-1。"):
        return "造成魔伤，迸发：本技能能耗-2。"
    return text


_MULTIHIT_COMPAT = {
    # 这些技能的新版文案明确按实际释放段数结算。旧公共包的结构化操作
    # 有的合并了层数，有的漏掉了第二个效果，因此只在读取视图时修正，
    # 不改写数据库，也不影响已经保存的历史事件。
    "rocom_skill_a3604cfd83": ("三连破", "effect_physical_attack_up_layered", "actor_side", 3),
    "rocom_skill_feb29d2c03": ("花炮", "effect_magic_attack_up_layered", "actor_side", 6),
    "rocom_skill_32cd578268": ("易燃物质", "effect_burn", "enemy_side", 2),
    "rocom_skill_b1031554ca": ("冰捆缚", "effect_energy_cost_up_layered", "enemy_side", 1),
    "rocom_skill_7758d694bf": ("连续毒针", "effect_poison", "enemy_side", 1),
    "rocom_skill_0b5524a6dc": ("星链", "effect_starfall_mark", "enemy_side", 1),
}


def _multihit_compat_view(skill: SkillDefinition) -> SkillDefinition:
    """为旧公共包补齐已确认的逐段状态效果。"""
    item = _MULTIHIT_COMPAT.get(skill.skill_id)
    electric = skill.skill_id == "rocom_skill_b4c8cd2b16"
    if not item and not electric:
        return skill
    expected = {
        "三连破": "自己获得物攻+30%，3连击。",
        "花炮": "2连击，每次连击自己获得魔攻+60%。",
        "易燃物质": "造成魔伤，2连击，每次连击使敌方获得2层灼烧。",
        "冰捆缚": "2连击，每次连击敌方获得全技能能耗+1。",
        "连续毒针": "造成物伤，2连击，每次连击使敌方获得1层中毒。",
        "星链": "2连击，每次连击使敌方获得1层星陨印记。",
        "电离爆破": "敌方获得魔攻-20%，速度-20，2连击。",
    }
    name = "电离爆破" if electric else item[0]
    if skill.skill_name != name or (skill.raw_description or "").strip() != expected[name]:
        return skill
    view = SkillDefinition(**{
        col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
    })
    view.hit_rule_json = dumps_json({
        "damage_display_type": "combo_repeated_damage",
        "runtime_record_strategy": "status_effect_per_hit" if skill.battle_category == "status"
        else "per_hit_damage",
        "hit_count": 2 if name != "三连破" else 3,
        "source": "compat_multihit_status_20261230",
    })
    effects = []
    if electric:
        effects = [
            {"op_type": "apply_effect", "target": "enemy_side",
             "effect_id": "effect_magic_attack_down_layered", "layers_from": "current_hit_count",
             "layers_per_hit": 2, "condition": "always", "timing": "after_damage_or_skill_use"},
            {"op_type": "apply_effect", "target": "enemy_side",
             "effect_id": "effect_speed_down_layered", "layers_from": "current_hit_count",
             "layers_per_hit": 2, "condition": "always", "timing": "after_damage_or_skill_use"},
        ]
    else:
        _, effect_id, target, layers = item
        effects = [{
            "op_type": "apply_effect", "target": target, "effect_id": effect_id,
            "layers_from": "current_hit_count", "layers_per_hit": layers,
            "condition": "always", "timing": "after_damage_or_skill_use",
        }]
    view.effect_operations_json = dumps_json(effects)
    return view


def multihit_operations(skill: SkillDefinition, hits: int) -> list[dict]:
    """冻结实际释放段数产生的总层数，整招成功时逐次使用一次。"""
    view = _multihit_compat_view(skill)
    if view is skill:
        return []
    operations = loads_json(view.effect_operations_json, [])
    for op in operations:
        op.pop("layers_from")
        op["layers"] = hits * op.pop("layers_per_hit")
    return operations


def battle_skill_view(skill: SkillDefinition) -> SkillDefinition:
    """工作台、手录、计算器和公式共用已审核基础段数，保留原始库和审阅页。"""
    if reviewed(skill) == "撒娇":
        view = SkillDefinition(**{
            col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
        })
        view.hit_rule_json = dumps_json(dict(
            hit_count=3, damage_display_type="combo_repeated_damage",
            runtime_record_strategy="per_hit_damage", source="s6_fixed_hits",
        ))
        return view
    if (skill.skill_id == "rocom_skill_db4f79333c" and skill.skill_name == "果粒"
            and skill.raw_description == "造成魔伤，2连击。"
            and (loads_json(skill.hit_rule_json, {}) or {}).get("source") == "cleaner_default"):
        view = SkillDefinition(**{
            col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
        })
        view.hit_rule_json = dumps_json(dict(
            hit_count=2, damage_display_type="combo_repeated_damage",
            runtime_record_strategy="per_hit_damage", source="s5_fixed_hits",
        ))
        return view
    skill = _multihit_compat_view(skill)
    description = burst_description(skill)
    if description != (skill.raw_description or "").strip():
        view = SkillDefinition(**{
            col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
        })
        view.raw_description = description
        rule = loads_json(view.damage_rule_json, {})
        if isinstance(rule, dict) and "raw_description" in rule:
            rule["raw_description"] = description
            view.damage_rule_json = dumps_json(rule)
        return view
    item = match(skill)
    if item and item[0] == "situation":
        definition = item[2]
        view = SkillDefinition(**{
            col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
        })
        view.raw_description = definition.provenance.description
        if definition.branches[0].operation == "current_cost":
            rule = loads_json(view.damage_rule_json, {}) or {}
            rule["dynamic_energy_cost_rule"] = {
                "fixed_cost": definition.branches[0].params["cost"],
            }
            view.damage_rule_json = dumps_json(rule)
        elif definition.branches[0].params["field"] == "hits":
            rule = loads_json(view.hit_rule_json, {}) or {}
            rule.update(hit_count=definition.provenance.basis.hits, source="s5_situation_hits")
            view.hit_rule_json = dumps_json(rule)
        return view
    if item and item[0] == "guard":
        view = SkillDefinition(**{
            col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
        })
        view.raw_description = item[2].provenance.description
        rule = loads_json(view.damage_rule_json, {}) or {}
        rule["damage_reduction"] = item[2].provenance.basis.reduction / 100
        rule["response_rule"] = dict(target="attack", condition="response_attack_success")
        view.damage_rule_json = dumps_json(rule)
        return view
    if not item or item[0] not in {"charge", "growth"}:
        return skill
    provenance = item[2].provenance
    basis = provenance.basis
    if not basis or not basis.hits or basis.hits <= 1:
        return skill
    view = SkillDefinition(**{
        col.key: getattr(skill, col.key) for col in SkillDefinition.__table__.columns
    })
    view.raw_description = provenance.description
    view.hit_rule_json = dumps_json({
        "hit_count": basis.hits, "damage_display_type": "combo_repeated_damage",
        "runtime_record_strategy": "per_hit_same_damage", "source": f"live_{item[0]}",
    })
    return view


def attack_options(
    skill: SkillDefinition, context: DamageFormulaContext, uses: int, hp: int,
) -> list[dict]:
    """展示两种选择的独立结果，不替玩家选择，也不把任一选项写回原槽。"""
    item = match(skill)
    if not item or item[0] not in {"attack_choice", "attack_response"}:
        return []
    from app.calculation.attack_damage import apply_current_attack
    from app.calculation.damage_pipeline import calculate_formula
    from app.schemas.damage_layers import damage_layers

    definition = item[2]
    options = []
    variants = [(o.id, o.label) for choice in definition.choices for o in choice.options]
    for key, label in variants or [(None, "应对状态成功")]:
        variant = context.model_copy(deep=True)
        response = False
        for branch in definition.branches:
            if branch.operation == "current_attack" and branch.choice_option == key:
                response = branch.params.get("response") == "status"
                apply_current_attack(variant, dict(
                    mode="current_" + branch.params["mode"], value=branch.params["value"],
                ))
        result = calculate_formula(variant)
        if result.damage_value is None:
            continue
        total = result.damage_value * uses
        layers = damage_layers(variant, result)
        options.append(dict(
            option_id=key or "status", label=label, damage=total, requires_response=response,
            percent=round(total / hp * 100, 2) if hp else None,
            layers=layers.model_dump(mode="json") if layers else None,
        ))
    return options


def freeze_group(
    event: BattleEvent, item: tuple[str, Program, Definition], slot: BattleSkillSlot,
    position: int, opponent: BattleElfState | None, charge: dict | None = None,
    rule_input: dict | None = None, followup: list[dict] | None = None,
) -> dict:
    """冻结整招成功后才可执行的操作。仅支持不读取后续状态的已审核分支。"""
    group, program, definition = item
    data = loads_json(event.payload_json, {})
    choices = data.get("choices") or []
    flags = data.get("condition_flags") or {}
    against = next((b.params.get("against") or b.params.get("response")
                    for b in definition.branches
                    if b.params.get("against") or b.params.get("response")), None)
    if any("defense_response_value" in b.params for b in definition.branches):
        against = "defense"
    response = flags.get(f"response_{against}_success") if against else None
    outcome = (against if response else "failed") if response is not None else None
    if rule_input and "unavailable" not in rule_input and outcome is not None:
        rule_input["response"] = outcome
    charge = charge or {}
    basis = definition.provenance.basis if definition.provenance else None
    power_before = slot.current_power
    if power_before is None and basis:
        power_before = basis.power
    conditions = None
    if group in ("condition", "history", "switch_reaction", "condition_followup"):
        conditions = (rule_input or {}).get("conditions")
    use = Use(
        battle_id=event.battle_id, action_id=event.event_id, side=event.actor_side,
        actor_id=event.actor_elf_id, form_id=event.actor_elf_id, confirmed=True,
        opponent_id=opponent.elf_id if opponent else None,
        opponent_energy=opponent.energy if opponent else None,
        response=outcome,
        opponent_effects=(rule_input or {}).get("opponent_effects") if group == "ailment" else None,
        conditions=conditions,
        charge=charge.get("context"), rule_facts=charge.get("facts"),
        used_slot=slot.slot_id, used_slot_position=position,
        slots=(Slot(slot_id=slot.slot_id, skill_id=definition.id, confirmed=True,
                    power=power_before, power_is_runtime=slot.current_power is not None,
                    energy=slot.current_energy_cost,
                    energy_is_runtime=slot.current_energy_cost is not None),),
        choices=choices, skill_completion="completed",
    )
    if group == "condition_followup":
        steps = followup_steps(program, use, followup or [{}])
        first = steps[0]
        return dict(group=group, version=program.rules.version, fingerprint=program.fingerprint,
                    skill_id=definition.id, choices=choices, operations=[], uses=steps,
                    current_attack=first["current_attack"], unknown=first["unknown"])
    result = plan(program, use)
    operations = []
    unknown = []
    power = None
    current_attack = None
    for decision in result.decisions:
        if decision.status == "skipped":
            continue
        if decision.status == "unknown":
            unknown.append(decision.reason)
            continue
        if decision.phase == "charge":
            # 统一蓄力状态机负责就绪和免蓄力实例。这里仅核对是否为同一阶段。
            expected = charge["phase"]
            if decision.change.unit not in (expected, "interrupted", "defeated"):
                raise ValueError("蓄力阶段与行动前快照不一致")
            continue
        if group in {"attack_choice", "attack_response"} \
                and decision.phase == "on_use" and decision.change.field == "power":
            current_attack = dict(mode=decision.change.unit, value=decision.change.value)
            continue
        if (decision.phase == "on_use" and decision.change
                and decision.change.field == "power" and decision.change.unit == "current_set"):
            power = decision.change.value
            continue
        mapped = RuleExecutionService._operations_for(program, decision, live_group=group)
        if decision.definition_id != definition.id or mapped is None:
            raise ValueError(f"{definition.name} 的正式规则分支无法执行")
        operations.extend(mapped)
    if definition.choices:
        # 选项有效性由 plan 校验。选择不完整时不能只发放公共分支。
        if len(use.choices or ()) != len(definition.choices):
            if (event.event_type == "skill_use"
                    and data.get("skill_completion") not in {"unknown", "interrupted"}):
                raise ValueError(f"{definition.name} 需要确认本次选择")
            operations = []
            unknown.append("缺少本次技能选择")
    # 先录防御、后录受击时，仅允许补发本次尚未确定的应对分支。
    on_attack = []
    if response is None and (group == "guard" or (
        group == "charge" and any(b.operation == "charge_option" for b in definition.branches)
    )):
        confirmed = plan(program, use.model_copy(update={"response": "attack"}))
        for decision in confirmed.proposed:
            if group == "guard" or decision.change.field == "effect_next_charge_free":
                on_attack.extend(RuleExecutionService._operations_for(program, decision) or ())
    return dict(group=group, version=program.rules.version, fingerprint=program.fingerprint,
                pending_attack_response=on_attack,
                power=power, current_attack=current_attack,
                skill_id=definition.id, choices=choices, operations=operations, unknown=unknown)


def execute_frozen(
    executor: EffectOperationExecutor, event: BattleEvent, payload: dict, live: dict,
) -> list[dict]:
    """复用原执行器，每个冻结请求保留一份结果，组内逐个变化仍归属本次行动。"""
    requests = live["operations"]
    if requests[-1]["op_type"] == "self_leave_battlefield":
        # 登场回合的限制只作用于离场，保留此前的偷能或回血。
        entry = payload.get("entry_context") or {}
        if entry.get("entry_turn") in (None, event.turn_number):
            rows = executor.execute_operations_for_event(event, requests[:-1])
            known = entry.get("entry_turn") is not None
            rows.append(dict(operation="self_leave_battlefield", operation_index=len(rows),
                             status="skipped" if known else "unknown",
                             reason="cannot_force_leave_on_entry_turn" if known
                             else "entry_turn_unknown"))
            return rows
        rows = executor.execute_operations_for_event(event, requests)
        if rows[-1]["status"] == "executed":
            payload["self_leave_battlefield"] = loads_json(event.payload_json, {})[
                "self_leave_battlefield"
            ]
        return rows
    if live["group"] not in ("ailment", "cleanse", "guard", "history", "attack_response"):
        return executor.execute_operations_for_event(event, requests)
    kind = requests[0]["op_type"]
    if kind in ("double_negative", "poison_buffs"):
        changes = group_skill_service.complete(executor, event, "", payload, kind=kind)
        row = dict(operation=kind, operation_index=0, changes=changes)
        if not changes or changes[0].get("reason") == "no_matching_effects":
            return [dict(row, status="skipped", reason="no_matching_effects")]
        failed = next((r for r in changes if r["status"] != "executed"
                       and r.get("reason") != "属性免疫"), None)
        if failed:
            return [dict(row, status="unknown", reason=failed.get("reason"))]
        return [dict(row, status="executed")]
    return execute_with_immunity(executor, event, payload, requests)


def execute_with_immunity(
    executor: EffectOperationExecutor, event: BattleEvent, payload: dict, requests: list[dict],
) -> list[dict]:
    """同组请求以首项敌方异常为触发前提，普通出招和逐段附加共用免疫判断。"""
    first = requests[0]
    kind = first["op_type"]
    effect = first.get("effect_id")
    if (kind == "apply_effect" and effect in IMMUNITIES
            and first["target"] in {"opponent", "enemy_side"}):
        immune = opponent_immune(executor.db, event, payload, effect)
        if immune is not False:
            return [dict(operation=kind, operation_index=i, effect_id=effect,
                         status="skipped" if immune else "unknown",
                         reason="属性免疫" if immune else "目标异常免疫未知")
                    for i in range(len(requests))]
    return executor.execute_operations_for_event(event, requests)
