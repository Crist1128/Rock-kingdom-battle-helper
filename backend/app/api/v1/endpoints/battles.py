"""
战斗管理端点模块。

提供手动输入 MVP 所需的战斗接口：创建战斗、录入阵容、进入战斗、切换精灵、
记录通用事件、记录伤害事件和查询战斗状态。
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.battle import Battle
from app.models.effect import BattleEffectSnapshot
from app.models.event import BattleEvent
from app.schemas.battle import (
    BattleCreate,
    BattleOut,
    BattleStateOut,
    EndTurnInput,
    EndTurnResult,
    LevelChangeInput,
    LineupInput,
    LineupOut,
    RuntimeFormChangeInput,
    SelfBuildChangeInput,
    SkillPreviewInput,
    SkillSlotRuntimeUpdateInput,
    StartBattleInput,
    StepChoiceInput,
    SwitchElfInput,
)
from app.schemas.dedication import DedicationSubmitOut, RandomDedicationSubmitInput
from app.schemas.effect import BattleEffectSnapshotOut
from app.schemas.event import (
    BattleEventCorrectInput,
    BattleEventCreate,
    BattleEventOut,
    BattleEventVoidInput,
    BattleReplayResult,
    BattleTimelineTurnOut,
    DamageEventCreate,
    DamageEventCreateResult,
    ResourceChangeEventCreate,
    ResourceChangeEventCreateResult,
    SkillUseEventCreate,
)
from app.schemas.resonance import ResonanceInput
from app.schemas.threat import ThreatConfirmationInput
from app.services import threat_service
from app.services.battle_service import BattleService
from app.services.damage_event_service import DamageEventService
from app.services.dedication_service import DedicationService
from app.services.resonance_service import activate
from app.services.resource_event_service import ResourceEventService
from app.utils.json import dumps_json

router = APIRouter()


@router.post("/{battle_id}/threat-confirmations", response_model=BattleEventOut)
def confirm_threat(
    battle_id: str, payload: ThreatConfirmationInput, db: Session = Depends(get_db),
) -> BattleEvent:
    """确认回合开始的致命威胁，同一回合重试不会重复获得属性。"""
    try:
        return threat_service.confirm(db, battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("", response_model=BattleOut, status_code=201)
def create_battle(payload: BattleCreate, db: Session = Depends(get_db)) -> Battle:
    """创建新战斗，初始阶段为 preparation。"""
    return BattleService(db).create_battle(payload)


@router.get("", response_model=list[BattleOut])
def list_battles(
    phase: str | None = Query(default=None, description="按阶段筛选"),
    include_archived: bool = Query(default=False, description="未指定 phase 时是否包含已归档战斗"),
    limit: int = Query(default=50, ge=1, le=200, description="返回数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
    db: Session = Depends(get_db),
) -> list[Battle]:
    """列出战斗记录。

    默认不返回 archived，用于首页“最近战斗”列表；需要查看归档记录时
    可传 include_archived=true，或显式传 phase=archived。
    """
    return BattleService(db).list_battles(
        phase=phase,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )


@router.get("/{battle_id}", response_model=BattleOut)
def get_battle(battle_id: str, db: Session = Depends(get_db)) -> Battle:
    """获取战斗基础信息。"""
    try:
        return BattleService(db).require_battle(battle_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{battle_id}/lineup", response_model=LineupOut)
def setup_lineup(
    battle_id: str,
    payload: LineupInput,
    db: Session = Depends(get_db),
) -> LineupOut:
    """
    录入双方阵容。

    己方精灵必须带 build_id，敌方只需要 elf_id。提交后会初始化敌方面板估计档案。
    """
    try:
        return BattleService(db).setup_lineup(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/start", response_model=BattleOut)
def start_battle(
    battle_id: str,
    payload: StartBattleInput,
    db: Session = Depends(get_db),
) -> Battle:
    """确认双方首发并进入 battle 阶段。"""
    try:
        return BattleService(db).start_battle(
            battle_id,
            self_active_elf_id=payload.self_active_elf_id,
            enemy_active_elf_id=payload.enemy_active_elf_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/switch", response_model=BattleOut)
def switch_elf(
    battle_id: str,
    payload: SwitchElfInput,
    db: Session = Depends(get_db),
) -> Battle:
    """切换当前上场精灵，并执行状态切换清除规则。"""
    try:
        return BattleService(db).switch_elf(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{battle_id}/elves/{state_id}/level", response_model=BattleStateOut)
def change_level(
    battle_id: str,
    state_id: str,
    payload: LevelChangeInput,
    db: Session = Depends(get_db),
) -> BattleStateOut:
    """修正任意一方本局实际等级，返回最新的速度与伤害预览。"""
    try:
        return BattleService(db).change_level(battle_id, state_id, payload.level)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{battle_id}/elves/{state_id}/self-build", response_model=BattleStateOut)
def change_self_build(
    battle_id: str,
    state_id: str,
    payload: SelfBuildChangeInput,
    db: Session = Depends(get_db),
) -> BattleStateOut:
    """修正本局培养，按需同步到指定己方配置，返回最新的速度与伤害预览。"""
    try:
        return BattleService(db).change_self_build(battle_id, state_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/elves/{state_id}/runtime-form", response_model=BattleStateOut)
def change_runtime_form(
    battle_id: str,
    state_id: str,
    payload: RuntimeFormChangeInput,
    db: Session = Depends(get_db),
) -> BattleStateOut:
    """手动调整精灵运行时有效形态，不触发切换/返场副作用。"""
    try:
        return BattleService(db).change_runtime_form(battle_id, state_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{battle_id}/skill-slots/{slot_id}/runtime", response_model=BattleStateOut)
def update_skill_slot_runtime(
    battle_id: str,
    slot_id: str,
    payload: SkillSlotRuntimeUpdateInput,
    db: Session = Depends(get_db),
) -> BattleStateOut:
    """手动调整技能槽运行时威力/能耗，并让后续预览和伤害计算优先使用覆盖值。"""
    try:
        return BattleService(db).update_skill_slot_runtime(battle_id, slot_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/finish", response_model=BattleOut)
def finish_battle(battle_id: str, db: Session = Depends(get_db)) -> Battle:
    """结束战斗，保留事件、快照和实时估计数据。"""
    try:
        return BattleService(db).finish_battle(battle_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/archive", response_model=BattleOut)
def archive_battle(battle_id: str, db: Session = Depends(get_db)) -> Battle:
    """归档战斗，作为历史记录保留。"""
    try:
        return BattleService(db).archive_battle(battle_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{battle_id}/turns/end", response_model=EndTurnResult)
def end_turn(
    battle_id: str,
    payload: EndTurnInput,
    db: Session = Depends(get_db),
) -> EndTurnResult:
    """结束当前回合，先执行 P0 回合末自动结算，再推进回合号。"""
    try:
        return BattleService(db).end_turn(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/skill-preview")
def preview_skill(
    battle_id: str, payload: SkillPreviewInput, db: Session = Depends(get_db),
) -> dict:
    """只读试算当前上场精灵的额外技能，返回与工作台一致的技能卡。"""
    try:
        return BattleService(db).preview_skill(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{battle_id}/state", response_model=BattleStateOut)
def get_battle_state(battle_id: str, db: Session = Depends(get_db)) -> BattleStateOut:
    """获取战斗完整状态。"""
    try:
        battle = BattleService(db).require_battle(battle_id)
        return BattleService(db).get_state(battle)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{battle_id}/events", response_model=BattleEventOut, status_code=201)
def create_battle_event(
    battle_id: str,
    payload: BattleEventCreate,
    db: Session = Depends(get_db),
) -> BattleEvent:
    """创建通用战斗事件。"""
    try:
        return BattleService(db).create_event(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/{battle_id}/dedications/random",
    response_model=DedicationSubmitOut,
    status_code=201,
)
def submit_random_dedication(
    battle_id: str,
    payload: RandomDedicationSubmitInput,
    db: Session = Depends(get_db),
) -> DedicationSubmitOut:
    """提交已确认的随机奉献分配，写入队伍侧状态并生成快照。"""
    try:
        return DedicationService(db).submit_random(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/resonance", response_model=BattleStateOut)
def set_resonance(
    battle_id: str, payload: ResonanceInput, db: Session = Depends(get_db)
) -> BattleStateOut:
    """补录队伍共鸣或立即执行非行动型魔法。"""
    try:
        return activate(BattleService(db), battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/step-choices", response_model=BattleStateOut)
def confirm_step(
    battle_id: str, payload: StepChoiceInput, db: Session = Depends(get_db)
) -> BattleStateOut:
    try:
        return BattleService(db).confirm_step(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/skill-events", response_model=BattleEventOut, status_code=201)
def create_skill_use_event(
    battle_id: str,
    payload: SkillUseEventCreate,
    db: Session = Depends(get_db),
) -> BattleEvent:
    """创建技能使用事件，并复用结构化技能操作执行器。"""
    service = BattleService(db)
    try:
        battle = service.require_battle(battle_id)
        event_payload: dict[str, object] = {}
        if payload.hit_count is not None:
            event_payload["hit_count"] = payload.hit_count
            event_payload["combo_count_source"] = payload.combo_count_source or "manual_input"
        if payload.condition_flags:
            event_payload["condition_flags"] = payload.condition_flags
        if payload.responded_skill_id:
            event_payload["responded_skill_id"] = payload.responded_skill_id
        if payload.responded_skill_energy_cost is not None:
            event_payload["responded_skill_energy_cost"] = payload.responded_skill_energy_cost
        if payload.observed_energy_cost is not None:
            event_payload["observed_energy_cost"] = payload.observed_energy_cost
        if payload.manual_flags:
            event_payload["manual_flags"] = payload.manual_flags
        if payload.choices is not None:
            event_payload["choices"] = [item.model_dump() for item in payload.choices]
        if payload.skill_completion is not None:
            event_payload["skill_completion"] = payload.skill_completion
        if payload.target_poison_immunity is not None:
            event_payload["target_poison_immunity"] = payload.target_poison_immunity
        if payload.actor_energy_empty_at_turn_end is not None:
            event_payload["actor_energy_empty_at_turn_end"] = payload.actor_energy_empty_at_turn_end
        if payload.hit_index is not None:
            event_payload["hit_index"] = payload.hit_index
        if payload.hit_result is not None:
            event_payload["hit_result"] = payload.hit_result
        if payload.hit_damage is not None:
            event_payload["hit_damage"] = payload.hit_damage
        if payload.damage_reduced is not None:
            event_payload["damage_reduced"] = payload.damage_reduced
        if payload.charge_received_attack is not None:
            event_payload["charge_received_attack"] = payload.charge_received_attack
        if payload.charge_received_attack_power is not None:
            event_payload["charge_received_attack_power"] = payload.charge_received_attack_power
        if payload.charge_release_outcome is not None:
            event_payload["charge_release_outcome"] = payload.charge_release_outcome
        return service.create_event(
            battle_id,
            BattleEventCreate(
                turn_number=payload.turn_number or battle.turn_number,
                action_order=payload.action_order,
                event_type="skill_use",
                actor_side=payload.actor_side,
                actor_elf_id=payload.actor_elf_id,
                target_side=payload.target_side,
                target_elf_id=payload.target_elf_id,
                skill_id=payload.skill_id,
                skill_confirmed=payload.skill_confirmed,
                source="manual_input",
                manual_override=False,
                payload_json=dumps_json(event_payload) if event_payload else None,
                notes=payload.notes,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/damage-events", response_model=DamageEventCreateResult, status_code=201)
def create_damage_event(
    battle_id: str,
    payload: DamageEventCreate,
    db: Session = Depends(get_db),
) -> DamageEventCreateResult:
    """
    创建伤害事件。

    记录手动伤害事实；阶段 C 起会在伤害后尝试结算星陨等 post_attack 触发效果。
    若同步观测开启，会更新敌方实时面板估计。
    """
    try:
        return DamageEventService(db).create_damage_event(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/{battle_id}/resource-events",
    response_model=ResourceChangeEventCreateResult,
    status_code=201,
)
def create_resource_event(
    battle_id: str,
    payload: ResourceChangeEventCreate,
    db: Session = Depends(get_db),
) -> ResourceChangeEventCreateResult:
    """
    创建生命 / 能量变化事件。

    用于手动记录治疗、能量获得、能量消耗等事实。伤害导致的生命变化由
    /damage-events 自动补充 ResourceChangeEvent。
    """
    try:
        return ResourceEventService(db).create_resource_change_event(battle_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{battle_id}/timeline", response_model=list[BattleTimelineTurnOut])
def get_battle_timeline(
    battle_id: str,
    db: Session = Depends(get_db),
) -> list[BattleTimelineTurnOut]:
    """获取按回合聚合的战斗事件时间线。"""
    try:
        return BattleService(db).get_timeline(battle_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{battle_id}/snapshots/{snapshot_id}", response_model=BattleEffectSnapshotOut)
def get_battle_snapshot(
    battle_id: str,
    snapshot_id: str,
    db: Session = Depends(get_db),
) -> BattleEffectSnapshot:
    """读取某个状态快照详情。"""
    try:
        BattleService(db).require_battle(battle_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    snapshot = db.get(BattleEffectSnapshot, snapshot_id)
    if snapshot is None or snapshot.battle_id != battle_id or snapshot.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    return snapshot


@router.post("/{battle_id}/events/{event_id}/void", response_model=BattleEventOut)
def void_battle_event(
    battle_id: str,
    event_id: str,
    payload: BattleEventVoidInput,
    db: Session = Depends(get_db),
) -> BattleEvent:
    """作废历史事件及显式依赖事件。当前不会自动重放重算。"""
    try:
        return BattleService(db).void_event(battle_id, event_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{battle_id}/events/{event_id}/correct", response_model=BattleEventOut)
def correct_battle_event(
    battle_id: str,
    event_id: str,
    payload: BattleEventCorrectInput,
    db: Session = Depends(get_db),
) -> BattleEvent:
    """创建修正事件。当前不会自动重放重算。"""
    try:
        return BattleService(db).correct_event(battle_id, event_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{battle_id}/replay-from/{event_id}", response_model=BattleReplayResult)
def replay_battle_from_event(
    battle_id: str,
    event_id: str,
    db: Session = Depends(get_db),
) -> BattleReplayResult:
    """从某事件开始重放的占位接口。"""
    try:
        return BattleService(db).replay_from_event(battle_id, event_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{battle_id}/events", response_model=list[BattleEventOut])
def list_battle_events(battle_id: str, db: Session = Depends(get_db)) -> list[BattleEvent]:
    """获取战斗事件列表，按回合和创建时间排序。"""
    try:
        BattleService(db).require_battle(battle_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    stmt = select(BattleEvent).where(
        BattleEvent.battle_id == battle_id,
        BattleEvent.is_voided.is_(False),
    ).order_by(
        BattleEvent.turn_number,
        BattleEvent.action_order,
        BattleEvent.created_at,
    )
    return list(db.scalars(stmt).all())
