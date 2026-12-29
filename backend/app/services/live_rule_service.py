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
from app.services.rule_execution_service import RuleExecutionService
from app.utils.json import loads_json

_DIRECTORY = Path(__file__).resolve().parents[1] / "battle_engine" / "rules_s5"
# 从 S5/analysis.58 逐定义提取。未经过验收的调参包不能直接接管正式对局。
_APPROVED = {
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
        if (definition.name == skill.skill_name and definition.provenance
                and definition.provenance.description == (skill.raw_description or "").strip()):
            return item
    return None


def freeze_group(
    event: BattleEvent, item: tuple[str, Program, Definition], slot: BattleSkillSlot,
    position: int, opponent: BattleElfState | None, charge: dict | None = None,
) -> dict:
    """冻结整招成功后才可执行的操作。仅支持不读取后续状态的已审核分支。"""
    group, program, definition = item
    data = loads_json(event.payload_json, {})
    choices = data.get("choices") or []
    flags = data.get("condition_flags") or {}
    response = flags.get("response_attack_success")
    charge = charge or {}
    use = Use(
        battle_id=event.battle_id, action_id=event.event_id, side=event.actor_side,
        actor_id=event.actor_elf_id, form_id=event.actor_elf_id, confirmed=True,
        opponent_id=opponent.elf_id if opponent else None,
        opponent_energy=opponent.energy if opponent else None,
        response=("attack" if response else "failed") if response is not None else None,
        charge=charge.get("context"), rule_facts=charge.get("facts"),
        used_slot=slot.slot_id, used_slot_position=position,
        slots=(Slot(slot_id=slot.slot_id, skill_id=definition.id, confirmed=True),),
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
        mapped = RuleExecutionService._operations_for(program, decision)
        if decision.definition_id != definition.id or not mapped:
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
