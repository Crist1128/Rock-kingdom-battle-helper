"""第七阶段正式出招分组。只接受随程序审核的子包，绝不从本机候选中猜测版本。"""

from functools import lru_cache
from pathlib import Path

from app.battle_engine.compiler import Program, compile_rules
from app.battle_engine.planner import plan
from app.battle_engine.schema import Definition, Slot, Use
from app.core.config import settings
from app.models.battle import BattleElfState, BattleSkillSlot
from app.models.event import BattleEvent
from app.models.static import SkillDefinition
from app.services import group_skill_service
from app.services.ailment_service import IMMUNITIES, opponent_immune
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.rule_execution_service import RuleExecutionService
from app.utils.json import dumps_json, loads_json

_DIRECTORY = Path(__file__).resolve().parents[1] / "battle_engine" / "rules_s5"
# 从 S5/analysis.58 逐定义提取。未经过验收的调参包不能直接接管正式对局。
_APPROVED = {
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


@lru_cache(maxsize=16)
def groups(enabled: tuple[str, ...]) -> dict[str, tuple[str, Program, Definition]]:
    """对同一技能只允许一个写入组。损坏文件不能被静默当成新版或旧版继续执行。"""
    index = {}
    for group in dict.fromkeys(enabled):
        expected = _APPROVED[group]
        program = compile_rules((_DIRECTORY / f"{group}.json").read_bytes())
        if program.fingerprint != expected:
            raise ValueError(f"正式规则组 {group} 指纹不符，请恢复原文件或关闭该组")
        for definition in program.rules.definitions:
            if definition.id in index:
                raise ValueError(f"正式规则组重复接管 {definition.name}")
            index[definition.id] = (group, program, definition)
    return index


def match(skill: SkillDefinition) -> tuple[str, Program, Definition] | None:
    """同名异版、改写过的文案沿用原路径，防止用本赛季规则覆盖其他版本。"""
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
        if (definition.name == skill.skill_name and definition.provenance
                and definition.provenance.description == text):
            return item
    return None


def battle_skill_view(skill: SkillDefinition) -> SkillDefinition:
    """工作台、手录、计算器和公式共用已审核基础段数，保留原始库和审阅页。"""
    item = match(skill)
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


def freeze_group(
    event: BattleEvent, item: tuple[str, Program, Definition], slot: BattleSkillSlot,
    position: int, opponent: BattleElfState | None, charge: dict | None = None,
    rule_input: dict | None = None,
) -> dict:
    """冻结整招成功后才可执行的操作。仅支持不读取后续状态的已审核分支。"""
    group, program, definition = item
    data = loads_json(event.payload_json, {})
    choices = data.get("choices") or []
    flags = data.get("condition_flags") or {}
    against = next((b.params.get("against") or b.params.get("response")
                    for b in definition.branches
                    if b.params.get("against") or b.params.get("response")), None)
    response = flags.get(f"response_{against}_success") if against else None
    outcome = (against if response else "failed") if response is not None else None
    if rule_input and "unavailable" not in rule_input and outcome is not None:
        rule_input["response"] = outcome
    charge = charge or {}
    basis = definition.provenance.basis if definition.provenance else None
    power_before = slot.current_power
    if power_before is None and basis:
        power_before = basis.power
    use = Use(
        battle_id=event.battle_id, action_id=event.event_id, side=event.actor_side,
        actor_id=event.actor_elf_id, form_id=event.actor_elf_id, confirmed=True,
        opponent_id=opponent.elf_id if opponent else None,
        opponent_energy=opponent.energy if opponent else None,
        response=outcome,
        opponent_effects=(rule_input or {}).get("opponent_effects") if group == "ailment" else None,
        conditions=(rule_input or {}).get("conditions") if group == "condition" else None,
        charge=charge.get("context"), rule_facts=charge.get("facts"),
        used_slot=slot.slot_id, used_slot_position=position,
        slots=(Slot(slot_id=slot.slot_id, skill_id=definition.id, confirmed=True,
                    power=power_before, power_is_runtime=slot.current_power is not None,
                    energy=slot.current_energy_cost,
                    energy_is_runtime=slot.current_energy_cost is not None),),
        choices=choices, skill_completion="completed",
    )
    result = plan(program, use)
    operations = []
    unknown = []
    power = None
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
    # 龙血先录防御、后录受击时，仅允许补发本次尚未确定的应对分支。
    on_attack = []
    if group == "charge" and response is None and any(
        b.operation == "charge_option" for b in definition.branches
    ):
        confirmed = plan(program, use.model_copy(update={"response": "attack"}))
        for decision in confirmed.proposed:
            if decision.change and decision.change.field == "effect_next_charge_free":
                on_attack.extend(RuleExecutionService._operations_for(program, decision) or ())
    return dict(group=group, version=program.rules.version, fingerprint=program.fingerprint,
                pending_attack_response=on_attack,
                power=power,
                skill_id=definition.id, choices=choices, operations=operations, unknown=unknown)


def execute_frozen(
    executor: EffectOperationExecutor, event: BattleEvent, payload: dict, live: dict,
) -> list[dict]:
    """复用原执行器，每个冻结请求保留一份结果，组内逐个变化仍归属本次行动。"""
    requests = live["operations"]
    if live["group"] == "condition" and requests[-1]["op_type"] == "self_leave_battlefield":
        # 离魂术先结算偷能。登场回合的限制只作用于离场，不能撤回已发生的资源变化。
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
    if live["group"] not in ("ailment", "cleanse"):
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
    effect = requests[0].get("effect_id")
    if kind == "apply_effect" and effect in IMMUNITIES and requests[0]["target"] == "opponent":
        immune = opponent_immune(executor.db, event, payload, effect)
        if immune is not False:
            return [dict(operation=kind, operation_index=0, effect_id=effect,
                         status="skipped" if immune else "unknown",
                         reason="属性免疫" if immune else "目标异常免疫未知")]
    return executor.execute_operations_for_event(event, requests)
