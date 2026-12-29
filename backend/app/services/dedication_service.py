"""奉献局内确认服务。

随机奉献的类别来自本局画面，静态规则无法推断。该服务只接受玩家或 OCR
确认后的分配，把五类层数作为队伍侧统一状态保存，并由现有快照链记录事实。
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.dedication import (
    DEDICATION_EFFECT_IDS,
    RandomDedicationInput,
    apply_random_dedication,
    completed_gains,
    snapshot_from_effects,
)
from app.battle_engine.schema import DedicationSnapshot
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type
from app.core.enums import EventSource
from app.models.battle import Battle
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent
from app.models.static import ElfDefinition
from app.schemas.dedication import DedicationSubmitOut, RandomDedicationSubmitInput
from app.schemas.effect import EffectApplyInput
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.effect_service import BattleEffectService
from app.services.return_service import active_states
from app.utils.json import loads_json


def _immune(db: Session, event: BattleEvent, payload: dict) -> bool | None:
    """手动实测优先，未录入时按当前目标形态判断。"""
    battle = db.get(Battle, event.battle_id)
    side = "enemy" if event.actor_side == "self" else "self"
    target = active_states(db, battle).get(side)
    if not target or (event.target_elf_id and event.target_side == side
                      and target.elf_id != event.target_elf_id):
        return None
    if isinstance(value := payload.get("target_poison_immunity"), bool):
        return value
    form = db.get(ElfDefinition, target.runtime_form_elf_id or target.elf_id)
    types = loads_json(form.element_types_json, []) if form else []
    if not isinstance(types, list) or not types:
        return None
    elements = [canonical_element_type(t) for t in types]
    if "poison" in elements:
        return True
    return False if all(t in ELEMENT_ALIASES.values() for t in elements) else None


def complete_dedication(
    db: Session, event: BattleEvent, payload: dict, runtime: dict, text: str,
) -> list[dict]:
    """整招成功只走一次。威力、费用和连击在使用前计算，施毒不要求命中。"""
    live = runtime.get("live_rule") or {}
    ops = (list(live["operations"]) if live.get("group") == "dedication"
           else completed_gains(text, payload.get("choices") or []))
    bonus = runtime.get("dedication_bonus") or {}
    if layers := bonus.get("poison_layers"):
        ops.append(dict(op_type="apply_effect", effect_id="effect_poison",
                        target="enemy_side", layers=layers))
    if bonus and text.endswith("每被影响1次，能耗永久+1。") and runtime.get("slot_id"):
        ops.append(dict(op_type="modify_skill_slots", target="actor_side",
                        slot_id=runtime["slot_id"], energy_delta=1))
    if not ops:
        return []
    results = []
    executor = EffectOperationExecutor(db)
    for _ in range(runtime["effective_use_count"]):
        for op in ops:
            if op.get("effect_id") == "effect_poison":
                immune = _immune(db, event, payload)
                if immune is not None:
                    payload["target_poison_immunity"] = immune
                if immune is not False:
                    results.append(dict(
                        status="skipped" if immune else "unknown",
                        reason="目标免疫中毒" if immune else "目标中毒免疫未知",
                        operation="apply_effect", effect_id="effect_poison", request=op,
                    ))
                    continue
            row, = executor.execute_operations_for_event(event, [op])
            results.append(dict(row, request=op))
    payload["dedication_results"] = results
    return results


class DedicationService:
    """写入已确认的随机奉献，并复用统一状态实例和快照。"""

    def __init__(self, db: Session) -> None:
        self.db = db

    def submit_random(
        self, battle_id: str, payload: RandomDedicationSubmitInput
    ) -> DedicationSubmitOut:
        battle = self.db.get(Battle, battle_id)
        if battle is None or battle.deleted_at is not None:
            raise LookupError(f"战斗不存在：{battle_id}")
        if battle.phase in {"finished", "archived"}:
            raise ValueError("已结束或已归档的战斗不能录入奉献")

        result = RandomDedicationInput(
            expected_layers=payload.expected_layers,
            allocations=tuple(
                {"kind": item.kind, "layers": item.layers} for item in payload.allocations
            ),
            source=payload.source,
            confirmed=payload.confirmed,
        )
        result.validate_complete()
        effects = self._active_effects(battle_id)
        current = snapshot_from_effects(effects, owner_side=payload.side) or DedicationSnapshot()
        merged = apply_random_dedication(current, result)
        source = (
            EventSource.AUTO_RECOGNITION.value
            if payload.source == "ocr"
            else EventSource.MANUAL_INPUT.value
        )
        service = BattleEffectService(self.db)
        try:
            for item in payload.allocations:
                service.apply_effect(
                    EffectApplyInput(
                        battle_id=battle_id,
                        effect_id=DEDICATION_EFFECT_IDS[item.kind],
                        owner_scope="side",
                        owner_side=payload.side,
                        turn_number=battle.turn_number,
                        layers=item.layers,
                        source=source,
                        notes=payload.notes or "随机奉献已确认",
                    ),
                    commit=False,
                )
            self.db.commit()
        except Exception:
            # 一次随机分配可能包含多个类别，必须一起成功或一起撤销。
            self.db.rollback()
            raise
        effects = self._active_effects(battle_id)
        latest = self.db.get(Battle, battle_id).current_snapshot_id
        snapshot = snapshot_from_effects(effects, owner_side=payload.side) or merged
        return DedicationSubmitOut(
            battle_id=battle_id,
            side=payload.side,
            counts=[item.model_dump() for item in snapshot.counts],
            source=payload.source,
            latest_snapshot_id=latest,
            effect_instance_ids=[
                item.instance_id
                for item in effects
                if item.owner_scope == "side"
                and item.owner_side == payload.side
                and item.effect_id in DEDICATION_EFFECT_IDS.values()
            ],
        )

    def _active_effects(self, battle_id: str) -> list[BattleEffectInstance]:
        return list(
            self.db.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == battle_id,
                    BattleEffectInstance.is_active.is_(True),
                )
            ).all()
        )
