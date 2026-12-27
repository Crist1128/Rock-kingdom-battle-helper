"""按来源区分特性增益和技能增益，离场保留与能否被驱散互不替代。"""

import re
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.evolution import EVOLUTION_SOURCE
from app.data_pipeline.effects.importer import import_effect_definitions, read_effect_rows
from app.models.battle import BattleElfState
from app.models.static import EffectDefinition, ElfEvolutionChain, ElfEvolutionStage
from app.services.entry_service import current_ability

if TYPE_CHECKING:
    from app.models.event import BattleEvent
    from app.services.effect_operation_executor import EffectOperationExecutor

CUTE = "effect_cute_regression"
CUTE_POWER = "造成魔伤，3连击。自己获得萌化：全技能威力永久+10。"


def protected_buff(definition: EffectDefinition) -> bool:
    """由特性授予的增益，不进入普通驱散、窃取、转换或传递的选择范围。"""
    return definition.special_rule_id == "trait_buff" or definition.effect_id.startswith(
        "effect_trait_"
    )


def ordinary_modifier(definition: EffectDefinition) -> bool:
    """旧包同类属性的 can_be_inherited 并不一致，限定精灵自身增减益，排除异常和印记。"""
    return (
        definition.owner_scope == "elf" and definition.polarity in ("positive", "negative")
        and definition.category in ("stat_modifier", "skill_modifier", "combo_modifier")
        and not protected_buff(definition)
    )


def nutrition_layers(
    db: Session, definition: EffectDefinition, battle_id: str, side: str, elf_id: str,
) -> int:
    """同一组双攻一次性加层。手动校正最终层数不经过这里。"""
    if (
        not ordinary_modifier(definition) or definition.polarity != "positive"
        or definition.special_rule_id == "next_attack_power_once"
        or definition.stack_rule not in ("add", "add_layers")
    ):
        return 0
    state = db.scalar(select(BattleElfState).where(
        BattleElfState.battle_id == battle_id, BattleElfState.side == side,
        BattleElfState.elf_id == elf_id, BattleElfState.deleted_at.is_(None),
        BattleElfState.is_active_elf.is_(True), BattleElfState.is_defeated.is_(False),
    ))
    if not state:
        return 0
    text = current_ability(db, state).get("description") or ""
    m = re.fullmatch(r"获得增益时，额外获得层数\+(\d+)。", text)
    return int(m[1]) if m else 0


def ensure_buff_definitions(db: Session, actions: list[dict]) -> None:
    """兼容旧公共包。只补当前触发缺失的内置定义，与本次战斗操作共同提交或回滚。"""
    ids = {
        op["effect_id"] for op in actions
        if op.get("effect_id", "").startswith((
            "effect_trait_", "effect_skill_permanent_", "effect_skill_next_attack_power_",
            "effect_skill_survive_lethal_",
        ))
        and db.get(EffectDefinition, op["effect_id"]) is None
    }
    if ids:
        seed = Path(__file__).parents[1] / "seed" / "trait_effect_definitions.json"
        rows = read_effect_rows(seed)
        summary = import_effect_definitions(db, [r for r in rows if r["effect_id"] in ids])
        if summary["errors"] or summary["effects_created"] != len(ids):
            raise ValueError("增益状态定义缺失或无效")
        db.flush()


def cute_reward(description: str) -> dict | None:
    """只接收已确认的萌化成长，按当前原文取值。"""
    if m := re.fullmatch(r"自己获得萌化：速度永久\+(\d+)。", description):
        if int(m[1]) % 10 == 0:
            return dict(effect_id="effect_skill_permanent_speed", layers=int(m[1]) // 10)
    if m := re.fullmatch(r"自己获得萌化：全技能能耗永久-(\d+)。", description):
        return dict(effect_id="effect_skill_permanent_cost", layers=int(m[1]))
    return cute_power_reward(description)


def cute_power_reward(description: str) -> dict | None:
    """参数化威力奖励，赛季只改层数时仍沿用整招完成时点。"""
    if m := re.fullmatch(
        r"造成魔伤，\d+连击。自己获得萌化：全技能威力永久\+(\d+)。", description,
    ):
        if int(m[1]) > 0 and int(m[1]) % 10 == 0:
            return dict(effect_id="effect_skill_permanent_power", layers=int(m[1]) // 10)
    return None


def apply_cute_growth(
    executor: "EffectOperationExecutor", event: "BattleEvent", reward: dict,
) -> list[dict]:
    """先实际增加萌化，再发普通永久奖励，免疫或空间不足时不预发。"""
    gain = dict(op_type="apply_effect", effect_id=CUTE, layers=1, target="actor_side")
    result = executor._execute_operation(event, gain, 0)
    if result.get("status") != "executed" or (
        (result.get("layers_after") or 0) <= (result.get("layers_before") or 0)
    ):
        return [result, dict(status="skipped", reason="cute_not_increased")]
    ensure_buff_definitions(executor.db, [reward])
    return [result, executor._execute_operation(
        event, dict(reward, op_type="apply_effect", target="actor_side"), 1,
    )]


def cute_increment(
    db: Session, battle_id: str, side: str, elf_id: str, before: int, requested: int,
) -> tuple[int, str | None]:
    """当前手动形态和已记录萌化可能描述同一次退化。分别计算剩余空间，取小值。"""
    state = db.scalar(select(BattleElfState).where(
        BattleElfState.battle_id == battle_id, BattleElfState.side == side,
        BattleElfState.elf_id == elf_id, BattleElfState.deleted_at.is_(None),
    ))
    if not state:
        return 0, "cute_stage_unknown"
    text = (current_ability(db, state).get("description") or "").strip()
    if text == "可获得的萌化层数不受限制。":
        return requested, None
    if before and text == "若自己在萌化状态下再获得萌化会解除萌化。":
        return 0, "cute_reset"
    current = state.runtime_form_elf_id or elf_id
    stages: dict[str, set[int]] = {}
    for key, index in db.execute(
        select(ElfEvolutionStage.elf_id, ElfEvolutionStage.stage_index)
        .join(ElfEvolutionChain, ElfEvolutionChain.chain_id == ElfEvolutionStage.chain_id)
        .where(
            ElfEvolutionChain.source == EVOLUTION_SOURCE, ElfEvolutionChain.deleted_at.is_(None),
            ElfEvolutionStage.elf_id.in_([elf_id, current]),
        )
    ):
        stages.setdefault(key, set()).add(index)
    if any(len(stages.get(key, set())) != 1 for key in (elf_id, current)):
        return 0, "cute_stage_unknown"
    cap = next(iter(stages[elf_id])) - 1
    if state.leader_form_id and current == state.leader_form_id:
        # 首领形态退回原形只消耗一次萌化。迪莫的图鉴阶段 1 → 4 也只跨一步。
        return min(requested, 1), None
    if state.leader_form_id:
        cap += 1
    remaining = min(cap - before, next(iter(stages[current])) - 1)
    if remaining <= 0:
        return 0, "cute_already_initial"
    return min(requested, remaining), None


def regress_leader(db: Session, instance, event) -> dict | None:
    """实际萌化后只退回原面板，保留本局首领特性与已替换的首槽。"""
    from app.schemas.battle import RuntimeFormChangeInput
    from app.services.battle_service import BattleService

    state = db.scalar(select(BattleElfState).where(
        BattleElfState.battle_id == instance.battle_id,
        BattleElfState.side == instance.owner_side,
        BattleElfState.elf_id == instance.owner_elf_id,
        BattleElfState.deleted_at.is_(None),
    ))
    if not state or not state.leader_form_id or state.runtime_form_elf_id != state.leader_form_id:
        return None
    service = BattleService(db)
    if service.require_battle(state.battle_id).turn_number != event.turn_number:
        return None
    return service.apply_form(state, RuntimeFormChangeInput(reason="cute_after_leader"))
