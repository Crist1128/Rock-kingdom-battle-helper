"""
战斗服务模块。

本模块提供战斗生命周期和手动输入 MVP 的核心业务流程：
创建战斗、录入阵容、初始化敌方面板估计、切换精灵、记录通用事件和查询状态。
"""

import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.battle_engine import tactical
from app.battle_engine.completed_skill import FEARLESS, SUN_GROWTH, completed_operation
from app.battle_engine.dedication import (
    DEDICATION_KIND_BY_EFFECT_ID,
    DedicationBonus,
    affected_by_dedication,
    snapshot_from_effects,
)
from app.battle_engine.entry import entry_attack_bonus
from app.battle_engine.schema import TransmissionSlot, TransmissionSnapshot
from app.battle_engine.skill_set_effects import REFRACTION_SKILL_NAME, refraction_effects
from app.battle_engine.trait_attack import attack_rule
from app.battle_engine.transmission import (
    ability_transmission_layers,
    preview_transmission,
    skill_transmission_layers,
)
from app.battle_engine.weather_rules import DREAM, ELECTRIFY, INDUCTION
from app.calculation.attack_damage import display_power, merge_power_modifiers
from app.calculation.damage_pipeline import calculate_formula
from app.calculation.energy import recover_energy
from app.calculation.formula_context import DamageFormulaContext, PanelStats
from app.calculation.hit_rule_resolver import HitRuleResolver
from app.calculation.levels import DRAGON, WISH, initial_level, vulnerability
from app.calculation.modifier_resolver import ModifierResolver
from app.calculation.rule_resolver import RuleResolver
from app.calculation.stat_calculator import (
    BaseTalentBlock,
    IndividualTalentDistribution,
    NatureRule,
    StatCalculator,
)
from app.core.default_skills import (
    DEFAULT_COMMON_SKILL_ID,
    DEFAULT_INITIAL_ENERGY,
    append_default_common_skill_ids,
)
from app.core.element_aliases import canonical_element_type, element_type_matches
from app.core.enums import BattleEventType, BattlePhase, EventSource, Side, StatKey
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.estimate import EnemyPanelEstimate, EnemyPanelEstimateEvidence
from app.models.event import BattleEvent, DamageEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import (
    EffectDefinition,
    ElfDefinition,
    ElfLearnableSkill,
    NatureDefinition,
    PlayerElfBuild,
    PlayerElfBuildSkill,
    SkillDefinition,
)
from app.schemas.battle import (
    BattleCreate,
    BattleStateOut,
    EndTurnInput,
    EndTurnResult,
    LineupInput,
    LineupOut,
    RuntimeFormChangeInput,
    SelfBuildChangeInput,
    SkillPreviewInput,
    SkillSlotRuntimeUpdateInput,
    StepChoiceInput,
    SwitchElfInput,
)
from app.schemas.damage_layers import damage_layers
from app.schemas.event import (
    BattleEventCorrectInput,
    BattleEventCreate,
    BattleEventVoidInput,
    BattleReplayResult,
    BattleTimelineEventOut,
    BattleTimelineTurnOut,
)
from app.services import (
    formation_service,
    group_skill_service,
    level_service,
    mana_service,
    modifier_transfer,
    resonance_service,
    situation_service,
    slot_order_service,
    trait_service,
    weather_service,
)
from app.services import (
    s6_skill_service as s6,
)
from app.services.action_link_service import skill_segment_origin
from app.services.battle_state_query_service import BattleStateQueryService
from app.services.buff_service import (
    apply_cute_growth,
    cute_power_reward,
    nutrition_layers,
    ordinary_modifier,
    protected_buff,
)
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.effect_service import BattleEffectService
from app.services.entry_service import (
    EntryTiming,
    current_ability,
    entry_timing,
    precedes,
    resolve_entry,
)
from app.services.estimate_service import EstimateService
from app.services.event_dependency_service import EventDependencies
from app.services.event_replay_service import EventReplayService
from app.services.player_build_service import PlayerElfBuildService
from app.services.return_service import (
    active_states,
    due_returns,
    end_turn_policy,
    plan_return,
    return_bonuses,
    step_attacks,
    step_inheritance,
    successful,
)
from app.services.rule_preview_service import freeze_skill_input
from app.services.snapshot_service import SnapshotService
from app.services.speed_effect_service import apply_speed_steps, ordered_speed_steps
from app.services.team_preset_service import TeamPresetService
from app.services.turn_settlement_service import TurnSettlementService
from app.utils.json import dumps_json, loads_json, model_to_dict

REFLECTIVE_POWER_HOOK_TYPE = "skill_set_composition_power_modifier"


class BattleService:
    """
    战斗业务服务。

    服务层承担事务和跨表协调职责，API 层只负责 HTTP 参数与错误码转换。
    """

    def __init__(self, db: Session) -> None:
        self.db = db

    def create_battle(self, payload: BattleCreate) -> Battle:
        """创建一场准备阶段的新战斗。"""
        battle = Battle(
            battle_id=f"battle_{uuid4().hex}",
            battle_name=payload.battle_name,
            notes=payload.notes,
            phase=BattlePhase.PREPARATION.value,
            turn_number=0,
        )
        self.db.add(battle)
        self.db.commit()
        self.db.refresh(battle)
        return battle

    def list_battles(
        self,
        *,
        phase: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Battle]:
        """列出战斗记录，默认隐藏已归档战斗。

        首页的“移除最近战斗”采用 archive 语义：保留事件、实时估计和快照，
        但从普通最近战斗列表中隐藏。因此未显式筛选阶段时默认排除
        ``phase = archived``。如果前端或管理页需要查看归档记录，可传
        ``include_archived=true``，或直接传 ``phase=archived``。
        """
        stmt = select(Battle).where(Battle.deleted_at.is_(None))
        if phase is not None:
            stmt = stmt.where(Battle.phase == phase)
        elif not include_archived:
            stmt = stmt.where(Battle.phase != BattlePhase.ARCHIVED.value)
        stmt = (
            stmt.order_by(Battle.updated_at.desc(), Battle.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.db.scalars(stmt).all())

    def finish_battle(self, battle_id: str) -> Battle:
        """将战斗标记为 finished。"""
        battle = self.require_battle(battle_id)
        if battle.phase == BattlePhase.ARCHIVED.value:
            raise ValueError("已归档战斗不能重新结束")
        battle.phase = BattlePhase.FINISHED.value
        self.db.commit()
        self.db.refresh(battle)
        return battle

    def archive_battle(self, battle_id: str) -> Battle:
        """将战斗标记为 archived，保留历史数据不删除。"""
        battle = self.require_battle(battle_id)
        battle.phase = BattlePhase.ARCHIVED.value
        self.db.commit()
        self.db.refresh(battle)
        return battle

    def end_turn(self, battle_id: str, payload: EndTurnInput) -> EndTurnResult:
        """结束当前回合，记录事件、创建快照并推进回合号。

        阶段 C 起会在推进回合前调用 TurnSettlementService，生成 P0 回合末状态
        结算事件；上下文不足的状态只返回 skipped/partial 摘要，不改写状态。
        """
        battle = self.require_battle(battle_id)
        if battle.phase != BattlePhase.BATTLE.value:
            raise ValueError("只有 battle 阶段可以结束回合")

        ended_turn_number = battle.turn_number
        next_turn_number = ended_turn_number + 1
        policy = end_turn_policy(self.db, battle)
        count = policy["count"]
        due, returns = due_returns(self.db, battle, suppressed=policy["suppressed"])
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=ended_turn_number,
            event_type=BattleEventType.TURN_END.value,
            source=EventSource.MANUAL_INPUT.value,
            manual_override=True,
            payload_json=dumps_json(
                {
                    "ended_turn_number": ended_turn_number,
                    "next_turn_number": next_turn_number,
                    "scheduled_returns": returns,
                    "end_turn_policy": policy,
                }
            ),
            notes=payload.notes,
        )
        self.db.add(event)
        self.db.flush()

        # 返场先清除离场状态。入场事实用下一回合号，后续回合末伤害仍归旧回合。
        battle.turn_number = next_turn_number
        for side, plans in due.items():
            for plan in (item for item in plans for _ in range(count)):
                if side not in active_states(self.db, battle):
                    returns.append(dict(side=side, status="skipped", reason="返场后力竭"))
                    break
                bonus = {k: plan[k] for k in ("inherit", "next_use_count") if k in plan}
                if plan.get("inherit"):
                    if side == "self":
                        bonus["eligible_skill_ids"] = step_attacks(
                            self.db, active_states(self.db, battle)[side],
                        )
                    bonus["effects"] = self._collect_triggered_burst_effects(
                        battle_id=battle_id, actor_side=side,
                        actor_elf_id=plan["elf_id"], turn=ended_turn_number,
                    )
                switch = self._record_switch(
                    battle, SwitchElfInput(side=side, elf_id=plan["elf_id"],
                                           notes=plan["reason"] + "自动返场"),
                    automatic={
                        "return_sources": [plan["source_event_id"]],
                        "return_bonus": bonus,
                        "turn_end_event_id": event.event_id,
                    },
                )
                returns.append(dict(side=side, status="returned", switch_event_id=switch.event_id,
                                    plan=plan))
        self.db.flush()
        level_changes = []
        settlement_events = []
        trait_results = []
        end_turn_skill_runtime_results = []
        if count or policy["poison_count"]:
            settlement_events = TurnSettlementService(self.db).settle_end_turn(
                battle=battle, turn_number=ended_turn_number, repeats=count,
                poison_repeats=policy["poison_count"],
            )
            self.db.flush()
        if count:
            end_turn_skill_runtime_results = self._apply_end_turn_skill_runtime_hooks(
                battle=battle, turn_number=ended_turn_number, repeats=count,
            )
            for state in active_states(self.db, battle).values():
                for _ in range(count):
                    if state.is_defeated:
                        break
                    if state.level > 1 and current_ability(self.db, state).get("name") == DRAGON:
                        try:
                            change = level_service.change(
                                self.db, state, max(1, state.level - 10), DRAGON,
                            )
                        except ValueError as exc:
                            trait_results.append(dict(status="unknown", reason=str(exc)))
                            break
                        level_changes.append(change)
                        mana_service.record_defeat(self.db, event, state, False, hostile=False)
                        if state.is_defeated:
                            break
                    trait_results.extend(trait_service.trigger(self.db, event, state, "turn_end"))
                    self.db.flush()
        weather_ticks = TurnSettlementService(self.db).tick_weather(event)
        timed_effect_ticks = TurnSettlementService(self.db).tick_timed_effects(event)
        from app.services.survival_service import expire

        expired_survival = expire(self.db, event)
        from app.services.charge_service import expire as expire_charge

        expired_charge = expire_charge(self.db, event)
        immortal_revivals = self._revive_immortals_after_four_end_turns(
            battle=battle, end_turn_event=event, ended_turn_number=ended_turn_number,
        )
        star_land_switches = self._apply_star_land_goodness_switches(
            battle=battle, end_turn_event=event, ended_turn_number=ended_turn_number,
        )
        from app.services.delayed_effect_service import apply_due_stuns

        stuns = apply_due_stuns(self.db, battle, event)
        settlement_status = self._settlement_status(settlement_events)
        transmission = self._apply_turn_start_transmission(battle, next_turn_number)
        event.payload_json = dumps_json({
            **loads_json(event.payload_json, {}), "scheduled_returns": returns,
            "level_changes": level_changes,
            "weather_ticks": weather_ticks,
            "timed_effect_ticks": timed_effect_ticks, "delayed_stuns": stuns,
            "expired_survival": expired_survival,
            "expired_charge": expired_charge,
            "immortal_revivals": immortal_revivals,
            "star_land_switches": star_land_switches,
            "turn_start_transmission": transmission, "trait_results": trait_results,
            "settlement_status": settlement_status, "settlement_events": settlement_events,
            "end_turn_skill_runtime_results": end_turn_skill_runtime_results,
        })
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle_id,
            next_turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        event.snapshot_id = snapshot.snapshot_id
        self.db.commit()
        self.db.refresh(battle)
        self.db.refresh(event)
        return EndTurnResult(
            battle=battle,
            battle_event=event,
            ended_turn_number=ended_turn_number,
            next_turn_number=next_turn_number,
            snapshot_id=snapshot.snapshot_id,
            settlement_status=settlement_status,
            settlement_events=settlement_events,
        )

    def _apply_star_land_goodness_switches(
        self,
        *,
        battle: Battle,
        end_turn_event: BattleEvent,
        ended_turn_number: int,
    ) -> list[dict[str, Any]]:
        """能量归零时，按阵容顺序换入第一只未战败的星地善良精灵。

        入场回合保护优先。无法还原入场事实时不猜测是否可以强制离场。
        """
        results: list[dict[str, Any]] = []
        for side in (Side.SELF.value, Side.ENEMY.value):
            active = active_states(self.db, battle).get(side)
            if not active or active.energy != 0:
                continue
            candidates = list(self.db.scalars(
                select(BattleElfState)
                .where(
                    BattleElfState.battle_id == battle.battle_id,
                    BattleElfState.side == side,
                    BattleElfState.is_defeated.is_(False),
                    BattleElfState.deleted_at.is_(None),
                )
                .order_by(
                    BattleElfState.lineup_order,
                    BattleElfState.created_at,
                    BattleElfState.state_id,
                )
            ))
            holder = next((
                state for state in candidates
                if current_ability(self.db, state).get("name") == "星地善良"
            ), None)
            if holder is None or holder.elf_id == active.elf_id:
                continue
            entry = resolve_entry(self.db, active, ended_turn_number)
            if entry is None:
                results.append({
                    "status": "unknown",
                    "side": side,
                    "leaving_elf_id": active.elf_id,
                    "reason": "active_entry_history_missing",
                })
                continue
            if entry.entry_turn == ended_turn_number:
                results.append({
                    "status": "protected",
                    "side": side,
                    "leaving_elf_id": active.elf_id,
                    "entry_turn": entry.entry_turn,
                    "reason": "cannot_force_leave_on_entry_turn",
                })
                continue

            switch = self._record_switch(
                battle,
                SwitchElfInput(
                    side=side,
                    elf_id=holder.elf_id,
                    turn_number=battle.turn_number,
                    notes="星地善良：己方上场精灵能量为 0，按阵容顺序自动替换",
                ),
                automatic={
                    "trigger_trait": "星地善良",
                    "trigger_turn_end_event_id": end_turn_event.event_id,
                    "forced_switch": True,
                    "lineup_order": holder.lineup_order,
                },
            )
            results.append({
                "status": "switched",
                "side": side,
                "leaving_elf_id": active.elf_id,
                "incoming_elf_id": holder.elf_id,
                "lineup_order": holder.lineup_order,
                "switch_event_id": switch.event_id,
            })
        self.db.flush()
        return results

    def _revive_immortals_after_four_end_turns(
        self,
        *,
        battle: Battle,
        end_turn_event: BattleEvent,
        ended_turn_number: int,
    ) -> list[dict[str, Any]]:
        """力竭所在回合的回合末计为第 1 次，满 4 次后恢复不朽精灵。"""
        if ended_turn_number < 1:
            return []

        defeat_turns: dict[tuple[str, str], int] = {}
        defeat_events = self.db.scalars(
            select(BattleEvent)
            .where(
                BattleEvent.battle_id == battle.battle_id,
                BattleEvent.is_voided.is_(False),
                BattleEvent.deleted_at.is_(None),
                BattleEvent.payload_json.contains('"mana_losses"'),
            )
            .order_by(BattleEvent.turn_number, BattleEvent.created_at, BattleEvent.event_id)
        )
        for defeat_event in defeat_events:
            payload = loads_json(defeat_event.payload_json, {})
            losses = payload.get("mana_losses") if isinstance(payload, dict) else None
            if not isinstance(losses, list):
                continue
            for loss in losses:
                if (
                    not isinstance(loss, dict)
                    or loss.get("side") not in (Side.SELF.value, Side.ENEMY.value)
                    or not isinstance(loss.get("elf_id"), str)
                ):
                    continue
                defeat_turns[(loss["side"], loss["elf_id"])] = defeat_event.turn_number

        results: list[dict[str, Any]] = []
        states = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle.battle_id,
                BattleElfState.is_defeated.is_(True),
                BattleElfState.deleted_at.is_(None),
            )
        )
        for state in states:
            ability = current_ability(self.db, state)
            if ability.get("name") != "不朽":
                continue
            defeated_turn = defeat_turns.get((state.side, state.elf_id))
            if defeated_turn is None or ended_turn_number - defeated_turn < 3:
                continue
            max_hp = EffectOperationExecutor._max_hp(state)
            if max_hp is None:
                results.append({
                    "status": "unknown",
                    "side": state.side,
                    "elf_id": state.elf_id,
                    "reason": "max_hp_missing",
                    "defeat_turn": defeated_turn,
                })
                continue

            hp_before = state.current_hp_value
            energy_before = state.energy
            state.current_hp_value = max_hp
            state.current_hp_percent = 100.0
            state.energy = 10
            state.is_defeated = False
            for resource_type, change_type, before, after in (
                ("hp", "heal", hp_before, max_hp),
                ("energy", "gain", energy_before, 10),
            ):
                self.db.add(ResourceChangeEvent(
                    event_id=f"resource_event_{uuid4().hex}",
                    battle_id=battle.battle_id,
                    battle_event_id=end_turn_event.event_id,
                    resource_type=resource_type,
                    change_type=change_type,
                    source_side=state.side,
                    source_elf_id=state.elf_id,
                    target_side=state.side,
                    target_elf_id=state.elf_id,
                    value_type="value",
                    value=max(after - (before or 0), 0),
                    before_value=before,
                    after_value=after,
                    confidence=1.0,
                    manual_override=False,
                ))
            results.append({
                "status": "revived",
                "side": state.side,
                "elf_id": state.elf_id,
                "defeat_turn": defeated_turn,
                "turns_counted": ended_turn_number - defeated_turn + 1,
                "hp_before": hp_before,
                "hp_after": max_hp,
                "energy_before": energy_before,
                "energy_after": 10,
                "is_active_elf": state.is_active_elf,
            })
        self.db.flush()
        return results

    def setup_lineup(self, battle_id: str, payload: LineupInput) -> LineupOut:
        """
        录入双方阵容并初始化敌方面板估计档案。

        处理步骤：
        1. 清理该战斗旧的运行时数据和估计档案；
        2. 己方从 PlayerElfBuild 复制确定面板属性与技能槽；
        3. 敌方只根据 elf_id 创建未知面板运行时状态；
        4. 为每只敌方精灵创建实时面板估计档案；
        5. 生成准备阶段快照。
        """
        battle = self.require_battle(battle_id)
        if battle.phase != BattlePhase.PREPARATION.value:
            raise ValueError(
                "只有 preparation 阶段允许直接录入或重录阵容；"
                "战斗开始后的修正应走事件纠错流程"
            )

        self._validate_lineup(payload)
        self._clear_runtime_data(battle_id)
        battle.self_resonance = payload.self_resonance
        battle.enemy_resonance = payload.enemy_resonance

        created_count = 0
        self_active_elf_id: str | None = None
        enemy_active_elf_id: str | None = None

        lineup_orders: dict[str, int] = {Side.SELF.value: 0, Side.ENEMY.value: 0}
        for item in payload.elves:
            elf = self._require_elf(item.elf_id)
            if item.side == Side.SELF.value:
                state = self._create_self_elf_state(battle_id, item, elf)
            elif item.side == Side.ENEMY.value:
                state = self._create_enemy_elf_state(battle_id, item, elf)
            else:
                raise ValueError(f"未知阵营：{item.side}")

            if item.bloodline:
                state.bloodline = item.bloodline
            state.lineup_order = lineup_orders[item.side]
            lineup_orders[item.side] += 1
            if (getattr(battle, item.side + "_resonance") == "wish"
                    and resonance_service.wish_id(state.bloodline)):
                resonance_service.ensure_wish(self.db, state.bloodline)
            self.db.add(state)
            if item.side == Side.ENEMY.value:
                EstimateService(self.db).create_for_enemy_state(
                    battle_id,
                    state,
                    replace_existing=True,
                    commit=False,
                )
            created_count += 1
            if item.is_active_elf and item.side == Side.SELF.value:
                self_active_elf_id = item.elf_id
            if item.is_active_elf and item.side == Side.ENEMY.value:
                enemy_active_elf_id = item.elf_id

        battle.self_active_elf_id = self_active_elf_id
        battle.enemy_active_elf_id = enemy_active_elf_id
        SnapshotService(self.db).create_effect_snapshot(battle_id, 0, commit=False)
        self.db.commit()

        return LineupOut(
            battle_id=battle_id,
            created_elf_state_count=created_count,
            self_active_elf_id=self_active_elf_id,
            enemy_active_elf_id=enemy_active_elf_id,
        )

    def start_battle(
        self,
        battle_id: str,
        self_active_elf_id: str | None = None,
        enemy_active_elf_id: str | None = None,
    ) -> Battle:
        """
        从准备阶段进入战斗阶段。

        如果请求中传入首发 ID，会同步更新 BattleElfState.is_active_elf。否则使用
        阵容录入时已经标记的首发。
        """
        battle = self.require_battle(battle_id)
        if battle.phase != BattlePhase.PREPARATION.value:
            raise ValueError("只有 preparation 阶段可以开始战斗")
        # 准备阶段的 0 只表示尚未开始，首发和首个可行动回合统一从 1 计。
        battle.turn_number = max(1, battle.turn_number)
        if self_active_elf_id is not None:
            self._set_active_elf(battle_id, Side.SELF.value, self_active_elf_id, battle.turn_number)
            battle.self_active_elf_id = self_active_elf_id
        if enemy_active_elf_id is not None:
            self._set_active_elf(
                battle_id,
                Side.ENEMY.value,
                enemy_active_elf_id,
                battle.turn_number,
            )
            battle.enemy_active_elf_id = enemy_active_elf_id

        if battle.self_active_elf_id is None or battle.enemy_active_elf_id is None:
            raise ValueError("进入战斗阶段前必须指定双方首发精灵")

        battle.phase = BattlePhase.BATTLE.value
        transmission = self._apply_turn_start_transmission(battle, battle.turn_number)
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=battle.turn_number,
            event_type=BattleEventType.TURN_START.value,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json({"turn_start_transmission": transmission}),
            notes="开局回合开始传动结算",
        )
        self.db.add(event)
        self.db.flush()
        from app.services.grating_service import ensure_grating

        ensure_grating(self.db)
        weather_service.ensure_definitions(self.db)
        innate = trait_service.initialize_resources(self.db, event)
        entry_slots = {
            side: formation_service.capture(self.db, actor)
            for side, actor in active_states(self.db, battle).items()
        }
        entry_mana = mana_service.points(self.db, battle_id)
        for state in active_states(self.db, battle).values():
            innate.extend(trait_service.enter(self.db, event, state, entry_mana))
        event.payload_json = dumps_json({
            "entry_mana": entry_mana, "entry_skill_elements": entry_slots,
            "turn_start_transmission": transmission, "trait_results": innate,
        })
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle_id, battle.turn_number, source_event_id=event.event_id, commit=False
        )
        event.snapshot_id = snapshot.snapshot_id
        self.db.commit()
        self.db.refresh(battle)
        return battle

    def _apply_turn_start_transmission(
        self, battle: Battle, turn_number: int
    ) -> list[dict[str, Any]]:
        """按技能原文和特性描述重排当前上场精灵技能槽，并返回完整审计结果。

        缺少四个完整技能槽或无法解析必要静态资料时跳过该精灵，避免敌方未确认技能
        被误当作已知技能。特性只识别明确按槽位授予传动层数的描述。
        """
        active_ids = {
            Side.SELF.value: battle.self_active_elf_id,
            Side.ENEMY.value: battle.enemy_active_elf_id,
        }
        results: list[dict[str, Any]] = []
        for side, elf_id in active_ids.items():
            if elf_id is None:
                continue
            slots = list(
                self.db.scalars(
                    select(BattleSkillSlot)
                    .where(
                        BattleSkillSlot.battle_id == battle.battle_id,
                        BattleSkillSlot.side == side,
                        BattleSkillSlot.elf_id == elf_id,
                        BattleSkillSlot.deleted_at.is_(None),
                        BattleSkillSlot.slot_index.between(0, 3),
                    )
                    .order_by(BattleSkillSlot.slot_index, BattleSkillSlot.slot_id)
                ).all()
            )
            if len(slots) != 4 or len({item.slot_index for item in slots}) != 4:
                results.append(
                    {
                        "turn_number": turn_number,
                        "side": side,
                        "elf_id": elf_id,
                        "status": "skipped",
                        "reason": "需要恰好四个不同槽位的技能",
                    }
                )
                continue
            skill_by_id = {
                item.skill_id: item
                for item in self.db.scalars(
                    select(SkillDefinition).where(
                        SkillDefinition.skill_id.in_({slot.skill_id for slot in slots})
                    )
                ).all()
            }
            if len(skill_by_id) != 4:
                results.append(
                    {
                        "turn_number": turn_number,
                        "side": side,
                        "elf_id": elf_id,
                        "status": "skipped",
                        "reason": "存在无法识别的技能定义",
                    }
                )
                continue
            owner = active_states(self.db, battle).get(side)
            if owner:
                ability = current_ability(self.db, owner)
            else:
                # 旧记录可能只有首发 ID 和技能槽，没有独立状态行。
                definition = self.db.get(ElfDefinition, elf_id)
                forms = loads_json(definition.forms_json, {}) if definition else {}
                ability = forms.get("ability") if isinstance(forms, dict) else None
            ability_description = (
                ability.get("description") if isinstance(ability, dict) else None
            )
            input_slots = []
            for slot in slots:
                skill = skill_by_id[slot.skill_id]
                skill_layers = skill_transmission_layers(skill.raw_description)
                ability_layers = ability_transmission_layers(
                    ability_description, slot.slot_index
                )
                input_slots.append(
                    TransmissionSlot(
                        slot_id=slot.slot_id,
                        skill_id=slot.skill_id,
                        layers=min(99, skill_layers + ability_layers),
                        locked=skill.skill_name == "主轴",
                    )
                )
            snapshot = TransmissionSnapshot(slots=tuple(input_slots))
            result = preview_transmission(snapshot)
            old_order = [item.slot_id for item in slots]
            new_order = [item.slot_id for item in result.final_slots]
            by_id = {item.slot_id: item for item in slots}
            for position, slot_id in enumerate(new_order):
                by_id[slot_id].slot_index = position
            results.append(
                {
                    "turn_number": turn_number,
                    "side": side,
                    "elf_id": elf_id,
                    "status": "applied" if result.steps else "unchanged",
                    "initial_order": old_order,
                    "final_order": new_order,
                    "input_slots": [item.model_dump(mode="json") for item in input_slots],
                    "steps": [
                        {
                            "layer": step.layer,
                            "mask": step.mask,
                            "before_slot_ids": list(step.before_slot_ids),
                            "after_slot_ids": list(step.after_slot_ids),
                            "remaining_layers": list(step.remaining_layers),
                        }
                        for step in result.steps
                    ],
                    "exhausted": result.exhausted,
                }
            )
        return results

    def switch_elf(self, battle_id: str, payload: SwitchElfInput) -> Battle:
        """
        切换当前上场精灵，并执行 clear_on_switch 规则。

        切换会创建一个 switch_elf 通用事件。离场精灵身上的状态按状态定义决定
        switch_clear 或 switch_keep，并写入 EffectChangeEvent。
        """
        battle = self.require_battle(battle_id)
        self._record_switch(battle, payload)
        self.db.commit()
        self.db.refresh(battle)
        return battle

    def _record_switch(
        self, battle: Battle, payload: SwitchElfInput, *, automatic: dict | None = None
    ) -> BattleEvent:
        battle_id = battle.battle_id
        turn_number = payload.turn_number if payload.turn_number is not None else battle.turn_number
        old_elf_id = (
            battle.self_active_elf_id
            if payload.side == Side.SELF.value
            else battle.enemy_active_elf_id
        )
        self._set_active_elf(battle_id, payload.side, payload.elf_id, turn_number)

        if payload.side == Side.SELF.value:
            battle.self_active_elf_id = payload.elf_id
        elif payload.side == Side.ENEMY.value:
            battle.enemy_active_elf_id = payload.elf_id
        else:
            raise ValueError(f"未知阵营：{payload.side}")

        event_payload: dict[str, Any] = {
            "from_elf_id": old_elf_id,
            "to_elf_id": payload.elf_id,
            "entry_turn": turn_number,
            "entry_reason": "return" if old_elf_id == payload.elf_id else "switch",
        }
        if automatic:
            event_payload.update(automatic)
        if old_elf_id == payload.elf_id:
            event_payload["switch_mode"] = "return_to_field"
        rule_conflicts = self._switch_rule_conflicts(
            battle_id=battle_id,
            side=payload.side,
            leaving_elf_id=old_elf_id,
        )
        if rule_conflicts:
            event_payload["rule_conflicts"] = rule_conflicts
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.SWITCH_ELF.value,
            actor_side=payload.side,
            actor_elf_id=old_elf_id,
            target_side=payload.side,
            target_elf_id=payload.elf_id,
            source=EventSource.SYSTEM_CALCULATED if automatic else EventSource.MANUAL_INPUT,
            manual_override=not automatic,
            payload_json=dumps_json(event_payload),
            notes=payload.notes,
        )
        self.db.add(event)
        self.db.flush()

        traits = []
        if battle.phase == BattlePhase.BATTLE and turn_number == battle.turn_number and old_elf_id:
            leaving = self.db.scalar(select(BattleElfState).where(
                BattleElfState.battle_id == battle_id, BattleElfState.side == payload.side,
                BattleElfState.elf_id == old_elf_id, BattleElfState.deleted_at.is_(None),
            ))
            if leaving:
                traits.extend(trait_service.trigger(self.db, event, leaving, "exit"))
            for other, observer in active_states(self.db, battle).items():
                if other != payload.side:
                    traits.extend(trait_service.trigger(self.db, event, observer, "opponent_exit"))
            if leaving and old_elf_id != payload.elf_id:
                opponent = active_states(self.db, battle).get(
                    "enemy" if payload.side == "self" else "self"
                )
                if source := trait_service.inheritance_source(self.db, leaving, opponent):
                    # 先移走普通增减益，避免后续击鼓传花再复制一次。
                    traits.append(self._inherit_elf_effects_on_switch(
                        battle_event=event, side=payload.side, old_elf_id=old_elf_id,
                        new_elf_id=payload.elf_id, move_by=source,
                    ))
        pending_switch_results = self._apply_pending_next_switch_in_effects(
            battle_event=event,
            side=payload.side,
            old_elf_id=old_elf_id,
            new_elf_id=payload.elf_id,
        )
        if pending_switch_results:
            event_payload["pending_next_switch_in_results"] = pending_switch_results
            event.payload_json = dumps_json(event_payload)
        if old_elf_id is not None:
            BattleEffectService(self.db).switch_clear_effects(
                battle_id=battle_id,
                side=payload.side,
                leaving_elf_id=old_elf_id,
                turn_number=turn_number,
                battle_event_id=event.event_id,
            )
        if (old_elf_id and battle.phase == BattlePhase.BATTLE
                and turn_number == battle.turn_number):
            # 针对新入场目标的特性必须晚于离场清理，尤其是原精灵自身返场。
            for other, observer in active_states(self.db, battle).items():
                if other != payload.side:
                    traits.extend(trait_service.trigger(
                        self.db, event, observer, "opponent_replaced",
                    ))
        switch_out_skill_runtime_results = self._apply_switch_out_skill_runtime_hooks(
            battle_event=event,
            side=payload.side,
            old_elf_id=old_elf_id,
        )
        if switch_out_skill_runtime_results:
            event_payload["switch_out_skill_runtime_results"] = switch_out_skill_runtime_results
            event.payload_json = dumps_json(event_payload)
        if battle.phase == BattlePhase.BATTLE and turn_number == battle.turn_number:
            incoming = active_states(self.db, battle).get(payload.side)
            if incoming and (sources := level_service.pending_wish(self.db, incoming)):
                level = min(99, incoming.level + 2 * sum(sources.values()))
                try:
                    event_payload["level_changes"] = [
                        level_service.change(self.db, incoming, level, WISH)
                    ] if level != incoming.level else []
                    event_payload["wish_sources"] = sources
                except ValueError as exc:
                    traits.append(dict(status="unknown", reason=str(exc)))
        switch_in_settlement_events = TurnSettlementService(self.db).settle_switch_in(
            battle=battle,
            turn_number=turn_number,
            side=payload.side,
            elf_id=payload.elf_id,
        )
        if switch_in_settlement_events:
            event_payload["switch_in_settlement_events"] = switch_in_settlement_events
        if battle.phase == BattlePhase.BATTLE and turn_number == battle.turn_number:
            if incoming := active_states(self.db, battle).get(payload.side):
                entry_mana = mana_service.points(self.db, battle_id)
                event_payload["entry_mana"] = entry_mana
                event_payload["entry_skill_elements"] = {
                    incoming.side: formation_service.capture(self.db, incoming),
                }
                traits.extend(trait_service.enter(self.db, event, incoming, entry_mana))
        event_payload["trait_results"] = traits
        event.payload_json = dumps_json(event_payload)

        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle_id,
            turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        event.snapshot_id = snapshot.snapshot_id
        self.db.flush()
        return event

    def _apply_pending_next_switch_in_effects(
        self,
        *,
        battle_event: BattleEvent,
        side: str,
        old_elf_id: str | None,
        new_elf_id: str,
    ) -> list[dict[str, Any]]:
        """执行由上一技能登记的“下一只入场精灵”效果。"""
        if old_elf_id is None:
            return []
        source_events = self.db.scalars(
            select(BattleEvent)
            .where(
                BattleEvent.battle_id == battle_event.battle_id,
                BattleEvent.event_type == BattleEventType.SKILL_USE.value,
                BattleEvent.actor_side == side,
                BattleEvent.actor_elf_id == old_elf_id,
                BattleEvent.is_voided.is_(False),
            )
            .order_by(
                BattleEvent.turn_number.desc(),
                BattleEvent.action_order.desc().nullslast(),
                BattleEvent.created_at.desc(),
            )
        ).all()
        results: list[dict[str, Any]] = []
        for source_event in source_events:
            payload = loads_json(source_event.payload_json, {})
            if not isinstance(payload, dict):
                continue
            pending = payload.get("pending_next_switch_in")
            if not isinstance(pending, list):
                continue
            changed_payload = False
            for item in pending:
                if not isinstance(item, dict) or item.get("consumed_by_switch_event_id"):
                    continue
                if item.get("source_side") not in {None, side}:
                    continue
                if item.get("source_elf_id") not in {None, old_elf_id}:
                    continue
                effect_type = item.get("effect_type")
                if effect_type == "inherit_positive_elf_effects":
                    result = self._inherit_elf_effects_on_switch(
                        battle_event=battle_event,
                        side=side,
                        old_elf_id=old_elf_id,
                        new_elf_id=new_elf_id,
                    )
                elif effect_type == "resource_change":
                    result = self._apply_switch_in_resource_change(
                        battle_event=battle_event,
                        side=side,
                        new_elf_id=new_elf_id,
                        pending=item,
                    )
                elif effect_type == "force_switch":
                    result = {
                        "status": "recorded",
                        "effect_type": "force_switch",
                        "switch_mode": item.get("switch_mode"),
                    }
                else:
                    result = {"status": "skipped", "reason": "unsupported_pending_effect"}
                result["source_event_id"] = source_event.event_id
                results.append(result)
                item["consumed_by_switch_event_id"] = battle_event.event_id
                changed_payload = True
            if changed_payload:
                source_event.payload_json = dumps_json(payload)
        return results

    def _inherit_elf_effects_on_switch(
        self,
        *,
        battle_event: BattleEvent,
        side: str,
        old_elf_id: str,
        new_elf_id: str,
        move_by: str | None = None,
    ) -> dict[str, Any]:
        """击鼓传花复制正面状态。洁癖和孤傲把增减益移给替补，永久技能增益也要移走。"""
        if old_elf_id == new_elf_id:
            return {
                "status": "skipped",
                "effect_type": "inherit_positive_elf_effects",
                "reason": "same_elf_return_to_field",
            }
        definitions = {
            item.effect_id: item
            for item in self.db.scalars(
                select(EffectDefinition).where(EffectDefinition.deleted_at.is_(None))
            ).all()
        }
        inherited: list[dict[str, Any]] = []
        instances = self.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == battle_event.battle_id,
                BattleEffectInstance.owner_scope == "elf",
                BattleEffectInstance.owner_side == side,
                BattleEffectInstance.owner_elf_id == old_elf_id,
                BattleEffectInstance.is_active.is_(True),
            )
        ).all()
        for source_instance in instances:
            definition = definitions.get(source_instance.effect_id)
            if not definition or protected_buff(definition) or source_instance.deleted_at:
                continue
            if not ordinary_modifier(definition) or (
                not move_by and definition.polarity != "positive"
            ):
                continue
            original = max(int(source_instance.layers or 0), 0)
            if original <= 0:
                continue
            extra = nutrition_layers(self.db, definition, battle_event.battle_id, side, new_elf_id)
            layers = original + extra
            if definition.max_layers is not None:
                layers = min(layers, definition.max_layers)
            target_instance = self.db.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == battle_event.battle_id,
                    BattleEffectInstance.effect_id == source_instance.effect_id,
                    BattleEffectInstance.owner_scope == "elf",
                    BattleEffectInstance.owner_side == side,
                    BattleEffectInstance.owner_elf_id == new_elf_id,
                    BattleEffectInstance.is_active.is_(True),
                )
            ).first()
            if target_instance is None:
                target_instance = BattleEffectInstance(
                    instance_id=f"effect_instance_{uuid4().hex}",
                    battle_id=battle_event.battle_id,
                    effect_id=source_instance.effect_id,
                    category=source_instance.category,
                    owner_scope="elf",
                    owner_side=side,
                    owner_elf_id=new_elf_id,
                    source_side=source_instance.source_side,
                    source_elf_id=source_instance.source_elf_id,
                    source_skill_id=source_instance.source_skill_id,
                    source_event_id=battle_event.event_id,
                    layers=layers,
                    remaining_turns=source_instance.remaining_turns,
                    remaining_uses=source_instance.remaining_uses,
                    is_active=True,
                    applied_turn=battle_event.turn_number,
                    expire_turn=source_instance.expire_turn,
                    last_updated_turn=battle_event.turn_number,
                    recognition_source=EventSource.SYSTEM_CALCULATED.value,
                    recognition_confidence=1.0,
                    manual_override=False,
                    notes=move_by or "pending_switch_inherit_positive_effects",
                )
                self.db.add(target_instance)
                layers_before = None
                change_type = "inherit"
            else:
                layers_before = target_instance.layers
                next_layers = (
                    target_instance.layers + layers
                    if definition.stack_rule in ("add", "add_layers") else layers
                )
                if definition.max_layers is not None:
                    next_layers = min(next_layers, definition.max_layers)
                target_instance.layers = next_layers
                target_instance.last_updated_turn = battle_event.turn_number
                change_type = "stack"
            self.db.flush()
            self.db.add(
                EffectChangeEvent(
                    event_id=f"effect_change_{uuid4().hex}",
                    battle_id=battle_event.battle_id,
                    battle_event_id=battle_event.event_id,
                    turn_number=battle_event.turn_number,
                    change_type=change_type,
                    effect_instance_id=target_instance.instance_id,
                    effect_id=definition.effect_id,
                    effect_name=definition.effect_name,
                    category=definition.category,
                    target_side=side,
                    target_elf_id=new_elf_id,
                    owner_scope="elf",
                    layers_before=layers_before,
                    layers_after=target_instance.layers,
                    duration_before=None,
                    duration_after=target_instance.remaining_turns,
                    source_skill_id=battle_event.skill_id,
                    source_elf_id=old_elf_id,
                    condition_branch=move_by or "pending_next_switch_in",
                    reason="switch_transfer" if move_by else "switch_inherit_positive_effects",
                    source=EventSource.SYSTEM_CALCULATED.value,
                    recognition_confidence=1.0,
                    manual_override=False,
                )
            )
            modifier_transfer.mirror_gain(
                EffectOperationExecutor(self.db), battle_event, target_instance,
                definition, layers_before,
            )
            if move_by:
                source_instance.is_active = False
                source_instance.layers = 0
                source_instance.last_updated_turn = battle_event.turn_number
                EffectOperationExecutor(self.db)._create_effect_change_event(
                    battle_event=battle_event, definition=definition, instance=source_instance,
                    change_type="remove", layers_before=original, condition_branch=move_by,
                    reason="switch_transfer_out",
                )
            inherited.append(
                {
                    "nutrition_layers": extra,
                    "effect_id": definition.effect_id,
                    "effect_name": definition.effect_name,
                    "source_instance_id": source_instance.instance_id,
                    "target_instance_id": target_instance.instance_id,
                    "layers": layers,
                    "layers_after": target_instance.layers,
                }
            )
        return {
            "status": "executed" if inherited else "skipped",
            "effect_type": "move_modifiers" if move_by else "inherit_positive_elf_effects",
            "ability": move_by,
            "reason": None if inherited else "no_eligible_effects",
            "inherited": inherited,
        }

    def _apply_switch_in_resource_change(
        self,
        *,
        battle_event: BattleEvent,
        side: str,
        new_elf_id: str,
        pending: dict[str, Any],
    ) -> dict[str, Any]:
        """切换入场资源变化，目前用于加大功率给新入场精灵回能。"""
        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_event.battle_id,
                BattleElfState.side == side,
                BattleElfState.elf_id == new_elf_id,
            )
        ).first()
        if state is None:
            return {
                "status": "skipped",
                "effect_type": "resource_change",
                "reason": "state_missing",
            }
        resource_type = str(pending.get("resource_type") or "energy")
        change_type = str(pending.get("change_type") or "gain")
        value = int(pending.get("value") or 0)
        max_value = pending.get("max_value")
        try:
            max_value_int = int(max_value) if max_value is not None else None
        except (TypeError, ValueError):
            max_value_int = None
        if resource_type != "energy":
            return {
                "status": "skipped",
                "effect_type": "resource_change",
                "reason": "unsupported_resource_type",
            }
        before = state.energy
        if before is None:
            return {
                "status": "skipped",
                "effect_type": "resource_change",
                "reason": "energy_missing",
            }
        if change_type in {"gain", "heal", "recover"}:
            state.energy = recover_energy(before, value, max_value_int)
            max_value_int = None
        elif change_type in {"consume", "lose", "damage"}:
            state.energy = max(int(before - value), 0)
        elif change_type == "manual_set":
            state.energy = max(value, 0)
        if max_value_int is not None:
            state.energy = min(state.energy, max_value_int)
        event = ResourceChangeEvent(
            event_id=f"resource_event_{uuid4().hex}",
            battle_id=battle_event.battle_id,
            battle_event_id=battle_event.event_id,
            resource_type=resource_type,
            change_type=change_type,
            source_side=battle_event.actor_side,
            source_elf_id=battle_event.actor_elf_id,
            target_side=side,
            target_elf_id=new_elf_id,
            value_type=str(pending.get("value_type") or "value"),
            value=float(value),
            before_value=float(before),
            after_value=float(state.energy),
            confidence=1.0,
            manual_override=False,
        )
        self.db.add(event)
        self.db.flush()
        return {
            "status": "executed",
            "effect_type": "resource_change",
            "resource_type": resource_type,
            "change_type": change_type,
            "target_side": side,
            "target_elf_id": new_elf_id,
            "value": value,
            "before_value": before,
            "after_value": state.energy,
            "resource_event_id": event.event_id,
        }

    def _apply_switch_out_skill_runtime_hooks(
        self,
        *,
        battle_event: BattleEvent,
        side: str,
        old_elf_id: str | None,
    ) -> list[dict[str, Any]]:
        """处理精灵离场时的技能槽持久修正。"""
        if old_elf_id is None:
            return []
        effect_id = "effect_skill_slot_use_count_up_persistent"
        definition = self.db.get(EffectDefinition, effect_id)
        if definition is None or definition.deleted_at is not None:
            return []
        slots = self._listener_slots(battle_event.battle_id, side, old_elf_id)
        results: list[dict[str, Any]] = []
        for slot in slots:
            skill = self.db.get(SkillDefinition, slot.skill_id)
            if skill is None or skill.deleted_at is not None:
                continue
            rule = loads_json(skill.damage_rule_json, {})
            manual_review = rule.get("manual_review") if isinstance(rule, dict) else None
            hooks = manual_review.get("future_hooks") if isinstance(manual_review, dict) else None
            if not isinstance(hooks, list):
                continue
            for hook in hooks:
                if not isinstance(hook, dict):
                    continue
                if hook.get("status") != "executable":
                    continue
                if hook.get("trigger") != "switch_out":
                    continue
                if hook.get("hook_type") != "persistent_skill_use_count_modifier":
                    continue
                delta = int(hook.get("use_count_delta") or 0)
                if delta <= 0:
                    continue
                existing = self.db.scalars(
                    select(BattleEffectInstance).where(
                        BattleEffectInstance.battle_id == battle_event.battle_id,
                        BattleEffectInstance.effect_id == effect_id,
                        BattleEffectInstance.owner_scope == "skill_slot",
                        BattleEffectInstance.owner_skill_slot_id == slot.slot_id,
                        BattleEffectInstance.is_active.is_(True),
                    )
                ).first()
                if existing is None:
                    instance = BattleEffectInstance(
                        instance_id=f"effect_instance_{uuid4().hex}",
                        battle_id=battle_event.battle_id,
                        effect_id=effect_id,
                        category=definition.category,
                        owner_scope="skill_slot",
                        owner_side=side,
                        owner_elf_id=old_elf_id,
                        owner_skill_slot_id=slot.slot_id,
                        source_side=side,
                        source_elf_id=old_elf_id,
                        source_skill_id=skill.skill_id,
                        source_event_id=battle_event.event_id,
                        layers=delta,
                        remaining_turns=None,
                        remaining_uses=None,
                        is_active=True,
                        applied_turn=battle_event.turn_number,
                        expire_turn=None,
                        last_updated_turn=battle_event.turn_number,
                        recognition_source=EventSource.SYSTEM_CALCULATED.value,
                        recognition_confidence=1.0,
                        manual_override=False,
                        notes="switch_out_skill_slot_use_count_modifier",
                    )
                    self.db.add(instance)
                    layers_before = None
                    change_type = "apply"
                else:
                    instance = existing
                    layers_before = existing.layers
                    instance.layers += delta
                    instance.last_updated_turn = battle_event.turn_number
                    change_type = "stack"
                self.db.flush()
                self.db.add(
                    EffectChangeEvent(
                        event_id=f"effect_change_{uuid4().hex}",
                        battle_id=battle_event.battle_id,
                        battle_event_id=battle_event.event_id,
                        turn_number=battle_event.turn_number,
                        change_type=change_type,
                        effect_instance_id=instance.instance_id,
                        effect_id=effect_id,
                        effect_name=definition.effect_name,
                        category=definition.category,
                        target_side=side,
                        target_elf_id=old_elf_id,
                        target_skill_slot_id=slot.slot_id,
                        owner_scope="skill_slot",
                        layers_before=layers_before,
                        layers_after=instance.layers,
                        duration_before=None,
                        duration_after=None,
                        source_skill_id=skill.skill_id,
                        source_elf_id=old_elf_id,
                        condition_branch="switch_out",
                        reason="switch_out_skill_slot_use_count_modifier",
                        source=EventSource.SYSTEM_CALCULATED.value,
                        recognition_confidence=1.0,
                        manual_override=False,
                    )
                )
                results.append(
                    {
                        "status": "executed",
                        "hook_type": "persistent_skill_use_count_modifier",
                        "trigger": "switch_out",
                        "skill_id": skill.skill_id,
                        "slot_id": slot.slot_id,
                        "effect_id": effect_id,
                        "use_count_delta": delta,
                        "layers_before": layers_before,
                        "layers_after": instance.layers,
                    }
                )
        return results

    def change_level(self, battle_id: str, state_id: str, level: int) -> BattleStateOut:
        """双方均可校正本局等级，配置记录始终保持原样。"""
        battle = self.require_battle(battle_id)
        if battle.phase != BattlePhase.BATTLE.value:
            raise ValueError("只能在战斗中修改等级")
        if not 1 <= level <= 99:
            raise ValueError("等级应在 1 至 99 之间")
        state = self.db.get(BattleElfState, state_id)
        if not state or state.deleted_at is not None or state.battle_id != battle_id:
            raise LookupError("本局没有这只精灵")
        if state.level == level:
            return self.get_state(battle)
        change = level_service.change(self.db, state, level, "manual")
        return self._record_panel_change(
            battle, state, BattleEventType.LEVEL_CHANGE, {"level_changes": [change]},
            f"{state.elf_name} · {change['before']} → {level} 级",
        )

    def change_self_build(
        self, battle_id: str, state_id: str, payload: SelfBuildChangeInput
    ) -> BattleStateOut:
        """修改本局培养，可同步到原始己方配置，保留有效形态、血量比例和对局资源。"""
        battle = self.require_battle(battle_id)
        if battle.phase != BattlePhase.BATTLE.value:
            raise ValueError("仅进行中的战斗可调整我方培养")
        state = self.db.get(BattleElfState, state_id)
        if state is None or state.battle_id != battle_id or state.deleted_at is not None:
            raise LookupError(f"战斗精灵状态不存在：{state_id}")
        if state.side != Side.SELF.value:
            raise ValueError("只能调整我方精灵的培养")
        nature = self.db.get(NatureDefinition, payload.nature_id)
        if nature is None or nature.deleted_at is not None:
            raise ValueError("所选性格不存在或已停用")
        talents = payload.individual_talent_distribution
        if talents.model_fields_set != set(type(talents).model_fields):
            raise ValueError("请提交完整的六维资质")
        individual = IndividualTalentDistribution(**talents.model_dump())
        original = loads_json(state.individual_talent_distribution_json, None)
        if payload.scope == "battle" and payload.build_id is not None:
            raise ValueError("仅本局调整不能指定全局配置")
        if payload.scope == "global":
            if not payload.build_id:
                raise ValueError("请指定要同步的己方配置")
            if state.source_build_id and payload.build_id != state.source_build_id:
                raise ValueError("只能同步到开局使用的己方配置")
            PlayerElfBuildService(self.db).sync_training(
                payload.build_id, state.elf_id, nature, individual
            )
        if state.nature_id == nature.nature_id and original == individual.model_dump():
            # 允许先修正本局，再单独同步到全局，不重复生成战斗事件。
            if payload.scope == "global":
                self.db.commit()
            return self.get_state(battle)

        elf = self._require_elf(self._effective_elf_id_for_state(state))
        before = loads_json(state.panel_stats_json, {}) or {}
        panel = StatCalculator.calculate_panel_stats(
            level=state.level,
            base=self._elf_to_base_talent_block(elf),
            individual=individual,
            nature=self._nature_to_rule(nature),
        )
        hp_before = {
            "current_hp_value": state.current_hp_value,
            "current_hp_percent": state.current_hp_percent,
        }
        previous_nature = state.nature_id
        state.nature_id = nature.nature_id
        state.individual_talent_distribution_json = dumps_json(individual)
        state.panel_stats_json = dumps_json(panel)
        if before.get("hp") != panel.hp:
            # 同一百分比只在最大生命改变时换算，避免多次调整产生累计取整误差。
            percent = state.current_hp_percent
            if percent is None and before.get("hp") and state.current_hp_value is not None:
                percent = state.current_hp_value * 100 / before["hp"]
            if state.is_defeated or state.current_hp_value == 0:
                percent = 0
            if percent is not None:
                percent = max(0.0, min(percent, 100.0))
                state.current_hp_percent = percent
                state.current_hp_value = max(1, round(panel.hp * percent / 100)) if percent else 0

        event_payload = {
            "state_id": state.state_id,
            "effective_elf_id": elf.elf_id,
            "scope": payload.scope,
            "build_id": payload.build_id,
            "previous_nature_id": previous_nature,
            "previous_individual_talent_distribution": original,
            "nature_id": nature.nature_id,
            "individual_talent_distribution": individual.model_dump(),
            "panel_before": before,
            "panel_after": panel.model_dump(),
            "hp_before": hp_before,
            "hp_after": {
                "current_hp_value": state.current_hp_value,
                "current_hp_percent": state.current_hp_percent,
            },
        }
        return self._record_panel_change(
            battle,
            state,
            BattleEventType.SELF_BUILD_CHANGE,
            event_payload,
            f"{state.elf_name} · {nature.nature_name} · 速度 {panel.speed}",
        )

    def change_runtime_form(
        self,
        battle_id: str,
        state_id: str,
        payload: RuntimeFormChangeInput,
    ) -> BattleStateOut:
        """手动调整运行时有效形态。

        该操作用于退化、萌化面板回退等“当前按另一个种族值结算”的场景：保留原始
        BattleElfState.elf_id、性格和个体培养，只替换运行时有效形态并重算面板；
        不调用 switch_elf，因此不会触发切换清除、返场、入场结算或首回合机制。
        """
        battle = self.require_battle(battle_id)
        if payload.hp_policy != "keep_percent":
            raise ValueError("运行时形态调整当前仅支持 hp_policy=keep_percent")
        state = self.db.get(BattleElfState, state_id)
        if state is None or state.battle_id != battle_id:
            raise LookupError(f"战斗精灵状态不存在：{state_id}")

        event_payload = self.apply_form(state, payload)
        return self._record_panel_change(
            battle, state, BattleEventType.RUNTIME_FORM_CHANGE, event_payload, payload.notes
        )

    def apply_form(self, state: BattleElfState, payload: RuntimeFormChangeInput) -> dict:
        """形态和生命比例随来源事件一并提交，不会额外返场。"""
        target_elf_id = payload.effective_elf_id or state.elf_id
        target_elf = self._require_elf(target_elf_id)
        previous_effective_elf_id = self._effective_elf_id_for_state(state)
        panel_before = loads_json(state.panel_stats_json, {})
        hp_before = {
            "current_hp_value": state.current_hp_value,
            "current_hp_percent": state.current_hp_percent,
        }

        nature, individual, source = self._runtime_form_build_inputs(state)
        panel_after = StatCalculator.calculate_panel_stats(
            level=state.level,
            base=self._elf_to_base_talent_block(target_elf),
            individual=individual,
            nature=nature,
        )
        state.panel_stats_json = dumps_json(panel_after)
        if state.current_hp_percent is not None:
            percent = max(0.0, min(float(state.current_hp_percent), 100.0))
            state.current_hp_value = int(panel_after.hp * percent / 100)

        if payload.effective_elf_id is None or payload.effective_elf_id == state.elf_id:
            state.runtime_form_elf_id = None
            state.runtime_form_elf_name = None
            state.runtime_form_avatar = None
            state.runtime_form_reason = None
        else:
            state.runtime_form_elf_id = target_elf.elf_id
            state.runtime_form_elf_name = target_elf.elf_name
            state.runtime_form_avatar = target_elf.avatar
            state.runtime_form_reason = payload.reason

        event_payload = {
            "state_id": state.state_id,
            "side": state.side,
            "original_elf_id": state.elf_id,
            "previous_effective_elf_id": previous_effective_elf_id,
            "effective_elf_id": self._effective_elf_id_for_state(state),
            "hp_policy": payload.hp_policy,
            "build_input_source": source,
            "nature_id": state.nature_id,
            "individual_talent_distribution": loads_json(
                state.individual_talent_distribution_json,
                None,
            ),
            "panel_before": panel_before,
            "panel_after": panel_after.model_dump(),
            "hp_before": hp_before,
            "hp_after": {
                "current_hp_value": state.current_hp_value,
                "current_hp_percent": state.current_hp_percent,
            },
            "reason": payload.reason,
        }
        event_payload["leader_form_id"] = state.leader_form_id
        return event_payload

    def _record_panel_change(
        self,
        battle: Battle,
        state: BattleElfState,
        event_type: BattleEventType,
        event_payload: dict[str, Any],
        notes: str | None,
        *,
        leader_activation: bool = False,
    ) -> BattleStateOut:
        """面板变动与事件、状态快照一起提交，不产生换场或技能副作用。"""
        battle_id = battle.battle_id
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=battle.turn_number,
            event_type=event_type.value,
            actor_side=state.side,
            actor_elf_id=state.elf_id,
            target_side=state.side,
            target_elf_id=state.elf_id,
            source=EventSource.MANUAL_INPUT.value,
            manual_override=True,
            payload_json=dumps_json(event_payload),
            notes=notes,
        )
        self.db.add(event)
        self.db.flush()
        if event_type == BattleEventType.LEVEL_CHANGE:
            mana_service.record_defeat(
                self.db, event, state, event_payload["level_changes"][0]["defeated_before"],
                hostile=False,
            )
        replacement = None
        if leader_activation:
            replacement = resonance_service.replace_first(self.db, state, event)
            if replacement and replacement.get("status") == "executed":
                event_payload["leader_replacement"] = replacement
                event.payload_json = dumps_json(event_payload)
                event.notes = f"进化之力 · 首槽替换为{replacement['effect_name']}"
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle_id,
            battle.turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        event.snapshot_id = snapshot.snapshot_id
        self.db.commit()
        self.db.refresh(battle)
        result = self.get_state(battle)
        if replacement and replacement.get("status") == "executed":
            result.resonance[state.side]["replacement"] = {
                "name": replacement["effect_name"],
                "previous_skill_id": (replacement["previous"] or {}).get("skill_id"),
            }
        return result

    def update_skill_slot_runtime(
        self,
        battle_id: str,
        slot_id: str,
        payload: SkillSlotRuntimeUpdateInput,
    ) -> BattleStateOut:
        """手动调整技能槽运行时值。

        `BattleSkillSlot.current_power` 已被 RuleResolver 和工作台预览优先读取，
        因此这里写入后，后续理论伤害、伤害事件计算都会优先使用该手动威力。
        该修改同时落一条事件，便于时间线审计和重放恢复。
        """
        battle = self.require_battle(battle_id)
        slot = self.db.get(BattleSkillSlot, slot_id)
        if slot is None or slot.battle_id != battle_id:
            slot = self._create_recommended_virtual_slot(battle_id, slot_id)

        updated_fields = payload.model_fields_set & {"current_power", "current_energy_cost"}
        if not updated_fields:
            raise ValueError("至少需要提交 current_power 或 current_energy_cost")

        before = {
            "current_power": slot.current_power,
            "current_energy_cost": slot.current_energy_cost,
            "manual_override": slot.manual_override,
        }
        if "current_power" in updated_fields:
            slot.current_power = payload.current_power
        if "current_energy_cost" in updated_fields:
            slot.current_energy_cost = payload.current_energy_cost
        slot.manual_override = True
        after = {
            "current_power": slot.current_power,
            "current_energy_cost": slot.current_energy_cost,
            "manual_override": slot.manual_override,
        }

        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=battle.turn_number,
            event_type=BattleEventType.SKILL_SLOT_RUNTIME_CHANGE.value,
            actor_side=slot.side,
            actor_elf_id=slot.elf_id,
            target_side=slot.side,
            target_elf_id=slot.elf_id,
            skill_id=slot.skill_id,
            skill_confirmed=True,
            source=EventSource.MANUAL_INPUT.value,
            manual_override=True,
            payload_json=dumps_json(
                {
                    "slot_id": slot.slot_id,
                    "side": slot.side,
                    "elf_id": slot.elf_id,
                    "skill_id": slot.skill_id,
                    "slot_index": slot.slot_index,
                    "before": before,
                    "after": after,
                    "updated_fields": sorted(updated_fields),
                }
            ),
            notes=payload.notes,
        )
        self.db.add(event)
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle_id,
            battle.turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        event.snapshot_id = snapshot.snapshot_id
        self.db.commit()
        self.db.refresh(battle)
        return self.get_state(battle)

    def _create_recommended_virtual_slot(
        self, battle_id: str, slot_id: str
    ) -> BattleSkillSlot:
        """首次覆盖热门攻击技能时，将虚拟槽物化为可审计的运行时技能槽。"""
        prefix = "recommended_skill_slot:"
        parts = slot_id.split(":")
        if not slot_id.startswith(prefix) or len(parts) != 5 or parts[1] != battle_id:
            raise LookupError(f"战斗技能槽不存在：{slot_id}")
        _, _, side, elf_id, skill_id = parts
        state = self.db.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_id,
                BattleElfState.side == side,
                BattleElfState.elf_id == elf_id,
            )
        )
        skill = self.db.get(SkillDefinition, skill_id)
        if state is None or side != Side.ENEMY.value or skill is None:
            raise LookupError(f"热门攻击技能槽不存在：{slot_id}")
        definition = self.db.get(ElfDefinition, self._effective_elf_id_for_state(state))
        payload = (
            loads_json(definition.common_individual_talent_patterns_json, {})
            if definition
            else {}
        )
        recommendations = (
            payload.get("recommended_attack_skills")
            if isinstance(payload, dict)
            else None
        )
        if not isinstance(recommendations, list) and isinstance(payload, dict):
            recommendations = payload.get("recommended_skills")
        recommendation = next(
            (
                item for item in recommendations or []
                if isinstance(item, dict) and str(item.get("skill_id") or "") == skill_id
            ),
            None,
        )
        if (
            not isinstance(recommendation, dict)
            or skill.battle_category not in {"physical", "magic"}
        ):
            raise LookupError(f"热门攻击技能槽不存在：{slot_id}")
        slot = BattleSkillSlot(
            slot_id=slot_id,
            battle_id=battle_id,
            side=side,
            elf_id=elf_id,
            slot_index=100 + max(int(recommendation.get("rank") or 1) - 1, 0),
            skill_id=skill_id,
            active_effect_instance_ids_json=dumps_json([]),
            manual_override=False,
        )
        self.db.add(slot)
        self.db.flush()
        return slot

    def confirm_step(self, battle_id: str, payload: StepChoiceInput) -> BattleStateOut:
        """只接受本回合、本阵营实际触发过的效果，不允许客户端指定数值。"""
        battle = self.require_battle(battle_id)
        entry = self.db.get(BattleEvent, payload.entry_id)
        if not entry or entry.battle_id != battle_id or battle.phase != BattlePhase.BATTLE:
            raise ValueError("踏雷返场记录已失效")
        side = entry.actor_side
        actor = active_states(self.db, battle).get(side)
        bonus = return_bonuses(self.db, battle).get(side, {})
        if (not actor or actor.elf_id != entry.actor_elf_id or bonus.get("inherit") != "manual"
                or bonus.get("entry_id") != entry.event_id):
            raise ValueError("当前没有可手动确认的踏雷效果")
        if payload.effect_key is not None and not any(
            e["effect_key"] == payload.effect_key for e in bonus["effects"]
        ):
            raise ValueError("该迸发不在本次返场的有效历史中")
        skill = self.db.get(SkillDefinition, payload.skill_id)
        if not skill or skill.deleted_at or skill.battle_category not in {"physical", "magic"}:
            raise ValueError("踏雷只能分配给攻击技能")
        if skill.skill_id not in bonus["eligible_skill_ids"]:
            raise ValueError("请先确认该精灵实际携带的攻击技能")
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}", battle_id=battle_id,
            turn_number=battle.turn_number, event_type=BattleEventType.EFFECT_TRIGGER,
            actor_side=side, actor_elf_id=actor.elf_id, skill_id=skill.skill_id,
            source=EventSource.MANUAL_INPUT, manual_override=True,
            payload_json=dumps_json({"trigger_type": "step_choice", **payload.model_dump()}),
            notes=f"踏雷局内确认 · {skill.skill_name}",
        )
        self.db.add(event)
        self.db.flush()
        event.snapshot_id = SnapshotService(self.db).create_effect_snapshot(
            battle_id, battle.turn_number, source_event_id=event.event_id, commit=False
        ).snapshot_id
        self.db.commit()
        return self.get_state(battle)

    def get_state(self, battle: Battle) -> BattleStateOut:
        """获取战斗完整状态。"""
        from app.services import threat_service

        rows = BattleStateQueryService(self.db).load(battle.battle_id)
        elves = rows.elves
        effects = rows.effects
        skill_slots = rows.skill_slots
        estimates = rows.estimates
        elf_dicts = self._battle_elf_state_dicts(elves, estimates)
        panel_hp = {
            item["state_id"]: item["effective_panel_stats"]["hp"] for item in elf_dicts
            if item.get("effective_panel_stats")
        }
        projections = TurnSettlementService(self.db).preview_ailments(battle, effects, panel_hp)
        for item in elf_dicts:
            if preview := projections.get(item["state_id"]):
                item["ailment_preview"] = preview
        bonuses = return_bonuses(self.db, battle)
        resonance = resonance_service.describe(
            self.db, battle, active_states(self.db, battle), effects
        )
        slots = self._battle_skill_slot_dicts(
            battle, elves, effects, skill_slots, estimates, bonuses, resonance,
        )
        carried = []
        for slot in slots:
            if slot.get("slot_kind") == "resonance":
                resonance[slot["side"]]["wish"] = slot
            else:
                carried.append(slot)
        return BattleStateOut(
            resonance=resonance,
            mana=mana_service.points(self.db, battle.battle_id),
            return_bonuses=bonuses,
            threat_confirmations=threat_service.describe(self.db, battle),
            battle=battle,
            elves=elf_dicts,
            active_effects=[model_to_dict(item) for item in effects],
            skill_slots=carried,
            speed_preview=self._battle_speed_preview(battle, elves, effects, estimates),
            latest_snapshot_id=battle.current_snapshot_id,
        )

    def _battle_elf_state_dicts(
        self,
        elves: list[BattleElfState],
        estimates: list[EnemyPanelEstimate],
    ) -> list[dict[str, Any]]:
        """返回带性格和当前可计算面板来源的精灵状态。"""
        estimate_by_elf_id = {estimate.elf_id: estimate for estimate in estimates}
        # 旧对局保存的图片可能已随图鉴更新被删除。仅替换响应中的展示地址。
        elf_ids = {state.elf_id for state in elves}
        elf_ids.update(state.runtime_form_elf_id for state in elves if state.runtime_form_elf_id)
        elf_ids.update(state.leader_form_id for state in elves if state.leader_form_id)
        forms = {
            form.elf_id: form
            for form in self.db.scalars(
                select(ElfDefinition).where(
                    ElfDefinition.elf_id.in_(elf_ids),
                    ElfDefinition.deleted_at.is_(None),
                )
            )
        }
        avatars = {key: form.avatar for key, form in forms.items() if form.avatar}
        result: list[dict[str, Any]] = []
        for state in elves:
            item = model_to_dict(state)
            item["avatar"] = avatars.get(state.elf_id, state.avatar)
            if state.runtime_form_elf_id:
                item["runtime_form_avatar"] = avatars.get(
                    state.runtime_form_elf_id, state.runtime_form_avatar
                )
            item["effective_elf_id"] = self._effective_elf_id_for_state(state)
            # 首领化后即使被萌化，仍使用首领特性。
            form = forms.get(state.leader_form_id or item["effective_elf_id"])
            item["ability"] = form.ability if form else None
            if form and form.ability.get("name") == WISH:
                uses = sum(level_service.pending_wish(self.db, state).values())
                item["pending_level_gain"] = min(99 - state.level, 2 * uses)
            item["effective_elf_name"] = state.runtime_form_elf_name or state.elf_name
            item["effective_avatar"] = item["runtime_form_avatar"] or item["avatar"]
            item["effective_form_source"] = (
                "runtime_form" if state.runtime_form_elf_id else "original"
            )
            panel_stats, panel_source = self._effective_panel_stats_for_state(
                state,
                estimate_by_elf_id.get(state.elf_id),
            )
            if panel_stats is not None:
                item["effective_panel_stats"] = panel_stats.model_dump()
                item["effective_panel_source"] = panel_source

            nature = self._nature_for_state(state, estimate_by_elf_id.get(state.elf_id))
            if nature is not None:
                item["nature_id"] = nature["nature_id"]
                item["nature_name"] = nature["nature_name"]
                item["nature_source"] = nature["source"]
            result.append(item)
        return result

    def preview_skill(self, battle_id: str, payload: SkillPreviewInput) -> dict[str, Any]:
        """只计算指定技能。使用原始精灵 ID 定位，面板和系别仍按当前形态读取。"""
        battle = self.require_battle(battle_id)
        rows = BattleStateQueryService(self.db).load(battle_id)
        side, elf_id, skill_id = payload.side, payload.elf_id, payload.skill_id
        if getattr(battle, side + "_active_elf_id") != elf_id or not any(
            state.side == side and state.elf_id == elf_id and state.is_active_elf
            and state.deleted_at is None for state in rows.elves
        ):
            raise ValueError("当前上场精灵已变化，请刷新后重选")
        skill = self.db.get(SkillDefinition, skill_id)
        if skill is None or skill.deleted_at is not None or skill_id.startswith("core_wish_"):
            raise LookupError("找不到可预览的图鉴技能")

        # 已有同名 ID 时沿用该槽的专属修正。未携带的技能不借用任何一个真实槽位。
        matching = (
            slot for slot in rows.skill_slots
            if (slot.side, slot.elf_id, slot.skill_id) == (side, elf_id, skill_id)
        )
        source = min(matching, key=lambda slot: slot.slot_index, default=None)
        preview_id = f"preview:{battle_id}:{side}:{elf_id}:{skill_id}"
        slot = model_to_dict(source) if source else dict(
            slot_id=preview_id, battle_id=battle_id, side=side, elf_id=elf_id,
            slot_index=4, skill_id=skill_id,
        )
        if payload.power is not None:
            slot["current_power"] = payload.power
        result, = self._enrich_skill_slots(
            battle, rows.elves, rows.effects, rows.estimates, [slot],
            return_bonuses(self.db, battle), {},
        )
        # 输出始终是只读虚拟槽，不能把试算威力写回已有槽。
        result.update(slot_id=preview_id, slot_kind="preview", is_virtual=True)
        return result

    def _battle_skill_slot_dicts(
        self,
        battle: Battle,
        elves: list[BattleElfState],
        effects: list[BattleEffectInstance],
        skill_slots: list[BattleSkillSlot],
        estimates: list[EnemyPanelEstimate],
        bonuses: dict | None = None,
        resonance: dict | None = None,
    ) -> list[dict[str, Any]]:
        """返回带静态技能信息和当前威力预览的技能槽。"""
        slot_dicts = [model_to_dict(item) for item in skill_slots]
        recommendation_meta: dict[tuple[str, str, str], dict[str, Any]] = {}
        existing_keys = {
            (item.side, item.elf_id, item.skill_id)
            for item in skill_slots
        }
        for state in elves:
            config = (resonance or {}).get(state.side, {})
            if (state.is_active_elf and config.get("magic") == "wish"
                    and config.get("remaining")
                    and (key := resonance_service.wish_id(state.bloodline))):
                slot_dicts.append(dict(
                    slot_id="resonance:" + state.state_id, side=state.side, elf_id=state.elf_id,
                    skill_id=key, slot_index=0, is_virtual=True, slot_kind="resonance",
                    battle_id=battle.battle_id, manual_override=False,
                ))
            confirmed_skill_ids = loads_json(state.confirmed_skill_ids_json, [])
            if not isinstance(confirmed_skill_ids, list):
                confirmed_skill_ids = []
            existing_indexes = [
                item.slot_index
                for item in skill_slots
                if item.side == state.side and item.elf_id == state.elf_id
            ]
            next_index = max(existing_indexes) + 1 if existing_indexes else 0
            for skill_index, raw_skill_id in enumerate(confirmed_skill_ids[:4]):
                skill_id = str(raw_skill_id)
                if (state.side, state.elf_id, skill_id) in existing_keys:
                    continue
                slot_dicts.append(
                    {
                        "slot_id": (
                            f"virtual_skill_slot:{battle.battle_id}:{state.side}:"
                            f"{state.elf_id}:{skill_id}"
                        ),
                        "battle_id": battle.battle_id,
                        "side": state.side,
                        "elf_id": state.elf_id,
                        "slot_index": skill_index if not existing_indexes else next_index,
                        "skill_id": skill_id,
                        "current_energy_cost": None,
                        "current_power": None,
                        "cooldown_remaining": None,
                        "active_effect_instance_ids_json": dumps_json([]),
                        "manual_override": False,
                        "slot_kind": "confirmed_virtual",
                        "is_virtual": True,
                    }
                )
                next_index += 1
                existing_keys.add((state.side, state.elf_id, skill_id))

            # 攻击榜只用于预览和预填行动。实际提交事件后由真实技能槽接替。
            if state.side != Side.ENEMY.value:
                continue
            elf_definition = self.db.get(ElfDefinition, self._effective_elf_id_for_state(state))
            if elf_definition is None:
                continue
            usage_payload = loads_json(elf_definition.common_individual_talent_patterns_json, {})
            if not isinstance(usage_payload, dict):
                continue
            recommendations = usage_payload.get(
                "recommended_attack_skills", usage_payload.get("recommended_skills")
            )
            if not isinstance(recommendations, list):
                continue
            for index, recommendation in enumerate(recommendations[:4]):
                if not isinstance(recommendation, dict):
                    continue
                skill_id = str(recommendation.get("skill_id") or "").strip()
                if not skill_id or (state.side, state.elf_id, skill_id) in existing_keys:
                    if skill_id:
                        recommendation_meta[(state.side, state.elf_id, skill_id)] = {
                            "recommendation_rank": recommendation.get("rank") or index + 1,
                            "recommendation_percent": recommendation.get("percent"),
                            "recommendation_source": usage_payload.get("source"),
                        }
                    continue
                recommendation_meta[(state.side, state.elf_id, skill_id)] = {
                    "recommendation_rank": recommendation.get("rank") or index + 1,
                    "recommendation_percent": recommendation.get("percent"),
                    "recommendation_source": usage_payload.get("source"),
                }
                slot_dicts.append(
                    {
                        "slot_id": (
                            f"recommended_skill_slot:{battle.battle_id}:{state.side}:"
                            f"{state.elf_id}:{skill_id}"
                        ),
                        "battle_id": battle.battle_id,
                        "side": state.side,
                        "elf_id": state.elf_id,
                        "slot_index": 100 + index,
                        "skill_id": skill_id,
                        "current_energy_cost": None,
                        "current_power": None,
                        "cooldown_remaining": None,
                        "active_effect_instance_ids_json": dumps_json([]),
                        "manual_override": False,
                        "slot_kind": "recommended_virtual",
                        "is_virtual": True,
                        "recommendation_rank": recommendation.get("rank") or index + 1,
                        "recommendation_percent": recommendation.get("percent"),
                        "recommendation_source": usage_payload.get("source"),
                    }
                )
                existing_keys.add((state.side, state.elf_id, skill_id))

        return self._enrich_skill_slots(
            battle, elves, effects, estimates, slot_dicts, bonuses, recommendation_meta,
        )

    def _enrich_skill_slots(
        self,
        battle: Battle,
        elves: list[BattleElfState],
        effects: list[BattleEffectInstance],
        estimates: list[EnemyPanelEstimate],
        slot_dicts: list[dict[str, Any]],
        bonuses: dict | None,
        recommendation_meta: dict[tuple[str, str, str], dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """携带、热门、共鸣和临时技能共用的费用、威力及全队伤害预览。"""
        skill_ids = {str(item["skill_id"]) for item in slot_dicts if item.get("skill_id")}
        skills = {
            item.skill_id: item
            for item in self.db.scalars(
                select(SkillDefinition).where(SkillDefinition.skill_id.in_(skill_ids))
            ).all()
        } if skill_ids else {}
        elf_ids = {state.elf_id for state in elves}
        elf_ids.update(
            state.runtime_form_elf_id
            for state in elves
            if state.runtime_form_elf_id is not None
        )
        elf_definitions = {
            item.elf_id: item
            for item in self.db.scalars(
                select(ElfDefinition).where(ElfDefinition.elf_id.in_(elf_ids))
            ).all()
        } if elf_ids else {}
        state_by_key = {(state.side, state.elf_id): state for state in elves}
        estimate_by_elf_id = {estimate.elf_id: estimate for estimate in estimates}
        panel_by_key: dict[tuple[str, str], tuple[PanelStats, str]] = {}
        for state in elves:
            panel_stats, panel_source = self._effective_panel_stats_for_state(
                state,
                estimate_by_elf_id.get(state.elf_id),
            )
            if panel_stats is not None:
                panel_by_key[(state.side, state.elf_id)] = (panel_stats, panel_source)
        snapshot_payload = [model_to_dict(item) for item in effects]
        effect_definitions = self._effect_definitions_for_instances(effects)
        skill_slot_effects_by_slot: dict[str, list[dict[str, Any]]] = {}
        for effect in effects:
            if effect.owner_scope != "skill_slot" or not effect.owner_skill_slot_id:
                continue
            effect_payload = model_to_dict(effect)
            definition = effect_definitions.get(effect.effect_id)
            if definition is not None:
                effect_payload["effect_name"] = definition.effect_name
                effect_payload["display_group"] = definition.display_group
                effect_payload["polarity"] = definition.polarity
            skill_slot_effects_by_slot.setdefault(effect.owner_skill_slot_id, []).append(
                effect_payload
            )
        active_elf_by_side = {
            Side.SELF.value: battle.self_active_elf_id,
            Side.ENEMY.value: battle.enemy_active_elf_id,
        }
        fixed_hit_count = self._trait_fixed_hit_count(battle.battle_id)

        timings = {
            state.state_id: entry_timing(self.db, state, battle.turn_number)
            for state in elves if state.is_active_elf
        }
        enriched: list[dict[str, Any]] = []
        cooldowns = trait_service.cooldowns(self.db, battle)
        for slot in slot_dicts:
            key = slot["side"], slot["elf_id"], slot.get("skill_id")
            if key in cooldowns:
                current = slot.get("cooldown_remaining") or 0
                slot["cooldown_remaining"] = max(current, cooldowns[key])
            slot["skill_slot_effects"] = skill_slot_effects_by_slot.get(
                str(slot.get("slot_id") or ""),
                [],
            )
            skill = skills.get(str(slot.get("skill_id")))
            # 旧榜单含状态和防御技能。普通技能槽不受此筛选影响。
            if slot.get("slot_kind") == "recommended_virtual" and (
                skill is None
                or skill.deleted_at is not None
                or skill.battle_category not in {"physical", "magic"}
            ):
                continue
            if skill and skill.skill_id.startswith(
                (resonance_service.TEAM, resonance_service.SLOT)
            ):
                owner_key = slot["side"], slot["elf_id"]
                if owner_key in panel_by_key:
                    category = resonance_service.wish_category(
                        self, state_by_key[owner_key], snapshot_payload, panel_by_key[owner_key][0],
                    )
                    skill = SkillDefinition(**{**model_to_dict(skill), "skill_category": category})
                    slot["wish_attack"] = True
                else:
                    slot["wish_unavailable"] = True
            if skill is not None:
                if skill.battle_category == "defense" and (extra := cooldowns.get(
                    (slot["side"], slot["elf_id"], "*defense"),
                )):
                    slot["cooldown_remaining"] = (slot.get("cooldown_remaining") or 0) + extra
                from app.services.live_rule_service import battle_skill_view

                skill = battle_skill_view(skill)
                slot["skill_name"] = skill.skill_name
                slot["skill_icon"] = skill.skill_icon
                slot["element_type"] = skill.element_type
                slot["skill_category"] = skill.battle_category
                slot["static_base_power"] = skill.base_power
                slot["base_energy_cost"] = skill.base_energy_cost
                slot["priority_modifier"] = skill.priority_modifier
                slot["damage_rule_json"] = skill.damage_rule_json
                slot["hit_rule_json"] = skill.hit_rule_json
                slot["effect_operations_json"] = skill.effect_operations_json
                slot["raw_description"] = skill.raw_description
                slot["skill_description"] = self._skill_original_description(skill)
                if affected_by_dedication(skill.raw_description):
                    team = snapshot_from_effects(snapshot_payload, owner_side=slot["side"])
                    slot["dedication_bonus"] = (
                        DedicationBonus.from_snapshot(team).model_dump() if team else None
                    )
                slot["effective_energy_cost"] = (
                    slot.get("current_energy_cost")
                    if slot.get("current_energy_cost") is not None
                    else skill.base_energy_cost
                )
                owner_state = state_by_key.get(
                    (str(slot.get("side") or ""), str(slot.get("elf_id") or ""))
                )
                attacker_effective_elf_id = (
                    self._effective_elf_id_for_state(owner_state)
                    if owner_state is not None
                    else str(slot.get("elf_id") or "")
                )
                elf = elf_definitions.get(attacker_effective_elf_id)
                attacker_elements = (
                    loads_json(elf.element_types_json, []) if elf is not None else []
                )
                if not isinstance(attacker_elements, list):
                    attacker_elements = []
                slot["attacker_element_types"] = [str(item) for item in attacker_elements]
                if attacker_elements and not any(
                    element_type_matches(skill.element_type, e) for e in attacker_elements
                ) and any(
                    item.get("effect_id") == "effect_same_element_only"
                    and item.get("owner_side") == slot["side"]
                    and item.get("owner_elf_id") == slot["elf_id"]
                    for item in snapshot_payload
                ):
                    slot["element_locked"] = True
                slot["effective_elf_id"] = attacker_effective_elf_id
                entry_preview = self._entry_preview(
                    battle, slot, skill, timings.get(owner_state.state_id) if owner_state else None,
                    (bonuses or {}).get(slot.get("side"), {}),
                )
                from app.services.live_rule_service import match

                situation = None
                if (item := match(skill)) and item[0] == "situation":
                    preview_event = BattleEvent(
                        battle_id=battle.battle_id, turn_number=battle.turn_number,
                        actor_side=slot["side"], actor_elf_id=slot["elf_id"],
                        skill_id=skill.skill_id,
                    )
                    situation = situation_service.prepare(
                        self.db, preview_event, item, elves, effects,
                    )
                    entry_preview["situation"] = situation
                    condition = item[2].branches[0].params.get("condition", {})
                    kind = condition.get("kind")
                    if kind in {"opponent_effect", "opponent_hp_missing_steps",
                                "opponent_energy_at_most", "opponent_hp_below"}:
                        entry_preview["situation_targets"] = {
                            e.elf_id: situation_service.prepare(
                                self.db, preview_event, item, elves, effects, target=e,
                            ) for e in elves if e.side != slot["side"] and not e.deleted_at
                            and not e.is_active_elf
                        }
                entry_preview["trait_fixed_hit_count"] = fixed_hit_count
                if fixed_hit_count["status"] != "not_applicable":
                    slot["trait_fixed_hit_count"] = fixed_hit_count
                if slot["effective_energy_cost"] is not None:
                    # 无面板的状态/防御技能也需显示超负荷等能耗修正。
                    cost_context = DamageFormulaContext(
                        battle_id=battle.battle_id, attacker_side=slot["side"],
                        attacker_elf_id=slot["elf_id"], skill_id=skill.skill_id,
                        skill_category=skill.battle_category, skill_element_type=skill.element_type,
                        snapshot_payload=snapshot_payload,
                    )
                    cost_context.rule_resolution_details["condition_flags"] = entry_preview["flags"]
                    cost_mods = self._skill_effect_modifiers_from_snapshot(
                        cost_context, snapshot_payload, slot["slot_id"]
                    )
                    dynamic = self._skill_dynamic_energy_cost_modifier(
                        BattleEvent(
                            battle_id=battle.battle_id, actor_side=slot["side"],
                            actor_elf_id=slot["elf_id"], skill_id=skill.skill_id,
                        ), skill, situation,
                    )
                    trait_cost = self._trait_skill_cost_modifier(
                        battle.battle_id, str(slot["side"]), str(slot["elf_id"]), skill,
                    )
                    slot["effective_energy_cost"] = max(
                        0,
                        (
                            dynamic.get("fixed_cost", slot["effective_energy_cost"])
                            if dynamic.get("fixed_cost") is not None
                            else slot["effective_energy_cost"] + dynamic["energy_cost_delta"]
                        )
                        + entry_preview["energy_delta"]
                        + cost_mods["energy_cost_delta"]
                        + trait_cost["energy_cost_delta"]
                        + entry_preview["inheritance"]["energy_cost_delta"],
                    )
                    slot["trait_energy_cost_modifier"] = trait_cost
                    if any(i.get("status") == "unknown"
                           for i in trait_cost["items"] + dynamic["items"]):
                        slot["effective_energy_cost"] = None
                if (owner_state and (timing := timings.get(owner_state.state_id))
                        and skill.battle_category in ("physical", "magic")
                        and (parsed := attack_rule(timing.ability.get("description") or ""))):
                    other = "enemy" if owner_state.side == "self" else "self"
                    entry_preview.update(trait_service.attack_bonus(
                        parsed[0], skill, owner_state, active_elf_by_side.get(other),
                        snapshot_payload, slot["effective_energy_cost"], attacker_elements,
                    ))
                    entry_preview["power_add"] += entry_preview.get("trait_power_add", 0)
                    if parsed[0].kind == "poison":
                        entry_preview["target_rule"] = parsed[0], owner_state
                if (s6.reviewed(skill) == "占星术"
                        and slot.get("current_energy_cost") is None):
                    slot["effective_energy_cost"] = None
                if owner_state and skill.battle_category in ("physical", "magic"):
                    timing = timings.get(owner_state.state_id)
                    text = timing.ability.get("description") or "" if timing else ""
                    other = "enemy" if owner_state.side == "self" else "self"
                    key = other, active_elf_by_side.get(other)
                    if text in tactical.DRILLS or text == tactical.DIVERSITY or (
                        skill.raw_description == tactical.SWEEP
                    ):
                        entry_preview["formation_context"] = owner_state, text, key
                    extra = self._formation_bonus(
                        battle, owner_state, state_by_key.get(key), text, skill,
                        slot.get("effective_energy_cost"),slot.get("slot_id"),
                    )
                    entry_preview.update(extra)
                    entry_preview["power_add"] += extra.get("adjacent_add",0)
                    entry_preview["power_add"] += extra.get("trait_power_add", 0)
                    entry_preview["power_add"] += extra.get("cost_power_add", 0)
                if skill.battle_category in ("physical", "magic"):
                    slot["trait_power_add"] = entry_preview.get("trait_power_add", 0)
                    slot["trait_hit_delta"] = entry_preview.get("trait_hits", 0)
                    slot["trait_power_percent"] = entry_preview.get("trait_power_percent", 0)
                if owner_state:
                    mirror_power = self._mirror_power_for_skill(
                        battle, owner_state, skill.skill_id,
                    )
                    entry_preview["mirror_power_add"] = mirror_power["power_add"]
                    entry_preview["power_add"] += mirror_power["power_add"]
                    slot["mirror_power_add"] = mirror_power["power_add"]
                    slot["mirror_power_layers"] = len(mirror_power["applications"])
                requires_charge = self._skill_requires_charge(skill)
                if requires_charge or any(
                    e.get("effect_id") == "effect_charge_ready" and e.get("is_active")
                    and e.get("owner_elf_id") == slot["elf_id"]
                    and e.get("owner_side") == slot["side"] for e in snapshot_payload
                ):
                    from app.services.charge_service import preview as charge_preview

                    slot["charge_preview"] = charge_preview(
                        self.db, battle, skill, slot, snapshot_payload, requires_charge,
                    )
                    if slot["charge_preview"]["phase"] == "release":
                        slot["effective_energy_cost"] = 0
                from app.services.live_rule_service import followup_facts, followup_preview, match

                if (group := match(skill)) and group[0] == "condition_followup":
                    cost = slot.get("effective_energy_cost")
                    count = max(1, 1 + entry_preview["use_count_delta"]
                                + entry_preview["inheritance"].get("use_count_delta", 0)
                                + (cost_mods["use_count_delta"] if cost is not None else 0))
                    facts = followup_facts(
                        self.db, battle.battle_id, battle.turn_number, slot["side"], slot["elf_id"],
                        group[2], owner_state.energy if owner_state else None, cost, count,
                    )
                    entry_preview["followup"] = followup_preview(
                        group, battle.battle_id, slot["side"], slot["elf_id"], facts,
                    )
                if (special := s6.reviewed(skill)) in s6.POWER:
                    count = max(1, 1 + entry_preview["use_count_delta"]
                                + entry_preview["inheritance"].get("use_count_delta", 0)
                                + (cost_mods["use_count_delta"]
                                   if slot.get("effective_energy_cost") is not None else 0))
                    source = BattleEvent(battle_id=battle.battle_id, turn_number=battle.turn_number,
                                         actor_side=slot["side"], actor_elf_id=slot["elf_id"],
                                         skill_id=skill.skill_id)
                    if special in s6.TARGET_POWER or special == "追债":
                        variants = {e.elf_id: s6.steps(
                            self.db, battle, source, special, count, e, effects,
                        ) for e in elves if e.side != slot["side"] and not e.deleted_at}
                        entry_preview["followup_targets"] = variants
                        other = "enemy" if slot["side"] == "self" else "self"
                        entry_preview["followup"] = variants.get(active_elf_by_side.get(other))
                    else:
                        entry_preview["followup"] = s6.steps(
                            self.db, battle, source, special, count,
                        )
                slot["power_preview"] = self._skill_slot_power_preview(
                    battle,
                    slot,
                    skill,
                    snapshot_payload,
                    [str(item) for item in attacker_elements],
                    active_elf_by_side,
                    entry_preview,
                )
                slot["damage_preview"] = self._skill_slot_damage_preview(
                    battle,
                    slot,
                    skill,
                    elves,
                    state_by_key,
                    panel_by_key,
                    elf_definitions,
                    snapshot_payload,
                    entry_preview,
                )
            else:
                slot["skill_name"] = None
                slot["power_preview"] = {"status": "skill_definition_missing"}
                slot["damage_preview"] = {"status": "skill_definition_missing"}
            if str(slot.get("slot_id") or "").startswith("recommended_skill_slot:"):
                slot.update(recommendation_meta.get((
                    str(slot.get("side") or ""),
                    str(slot.get("elf_id") or ""),
                    str(slot.get("skill_id") or ""),
                ), {}))
                slot["slot_kind"] = "recommended_virtual"
                slot["is_virtual"] = True
            elif "slot_kind" not in slot:
                slot["slot_kind"] = "carried" if int(slot.get("slot_index") or 0) < 4 else "extra"
                slot["is_virtual"] = False
            enriched.append(slot)
        return sorted(
            enriched,
            key=lambda item: (
                str(item.get("side") or ""),
                str(item.get("elf_id") or ""),
                int(item.get("slot_index") or 0),
                str(item.get("skill_id") or ""),
            ),
        )

    @staticmethod
    def _skill_original_description(skill: SkillDefinition) -> str | None:
        """提取技能原始描述，优先使用爬虫/清洗阶段保留的 raw_description。"""
        if skill.raw_description and skill.raw_description.strip():
            return skill.raw_description.strip()
        rule_jsons = (
            skill.damage_rule_json,
            skill.effect_operations_json,
            skill.hit_rule_json,
        )
        for rule_json in rule_jsons:
            description = BattleService._raw_description_from_json(rule_json)
            if description:
                return description
        return None

    @staticmethod
    def _raw_description_from_json(raw_json: str | None) -> str | None:
        value = loads_json(raw_json, None)
        if isinstance(value, dict):
            raw_description = value.get("raw_description")
            if isinstance(raw_description, str) and raw_description.strip():
                return raw_description.strip()
        if isinstance(value, list):
            descriptions: list[str] = []
            for item in value:
                if not isinstance(item, dict):
                    continue
                raw_description = item.get("raw_description")
                if isinstance(raw_description, str) and raw_description.strip():
                    descriptions.append(raw_description.strip())
            if descriptions:
                return "；".join(dict.fromkeys(descriptions))
        return None

    def _battle_speed_preview(
        self,
        battle: Battle,
        elves: list[BattleElfState],
        effects: list[BattleEffectInstance],
        estimates: list[EnemyPanelEstimate],
    ) -> dict[str, Any]:
        """返回精简速度观察：只做当前速度与常见敌方档位对比，不写入推导。"""
        self_state = next(
            (
                item for item in elves
                if item.side == Side.SELF.value and item.elf_id == battle.self_active_elf_id
            ),
            None,
        )
        if self_state is None:
            return {"status": "missing_self_active"}

        estimate_by_elf_id = {estimate.elf_id: estimate for estimate in estimates}
        self_panel, self_panel_source = self._effective_panel_stats_for_state(self_state, None)
        if self_panel is None:
            return {"status": "missing_self_panel", "self_elf_id": self_state.elf_id}

        elf_ids = {self._effective_elf_id_for_state(state) for state in elves}
        elf_definitions = {
            item.elf_id: item
            for item in self.db.scalars(
                select(ElfDefinition).where(ElfDefinition.elf_id.in_(elf_ids))
            ).all()
        } if elf_ids else {}
        effect_definitions = self._effect_definitions_for_instances(effects)
        self_speed = self._speed_with_effect_modifiers(
            battle=battle,
            base_speed=self_panel.speed,
            side=self_state.side,
            elf_id=self_state.elf_id,
            effects=effects,
            elf_definition=self.db.get(ElfDefinition, self_state.leader_form_id)
            if self_state.leader_form_id else elf_definitions.get(
                self._effective_elf_id_for_state(self_state)
            ),
            effect_definitions=effect_definitions,
        )

        enemy_targets = [
            state for state in elves
            if state.side == Side.ENEMY.value
        ]
        enemy_team = [
            self._speed_preview_for_enemy_target(
                battle=battle,
                self_speed=self_speed,
                target_state=state,
                target_estimate=estimate_by_elf_id.get(state.elf_id),
                effects=effects,
                effect_definitions=effect_definitions,
                elf_definition=elf_definitions.get(self._effective_elf_id_for_state(state)),
            )
            for state in enemy_targets
        ]
        active_enemy = next(
            (item for item in enemy_team if item.get("is_active_target") is True),
            None,
        )

        return {
            "status": "resolved",
            "preview_scope": "speed_observation_only",
            "slower_first": any(e.effect_id == DREAM and e.is_active for e in effects),
            "notes": "仅用于直观速度观察，不写入实时估计，也不做先手反推。",
            "self": {
                "side": self_state.side,
                "elf_id": self_state.elf_id,
                "elf_name": self_state.elf_name,
                "effective_elf_id": self._effective_elf_id_for_state(self_state),
                "effective_elf_name": self_state.runtime_form_elf_name or self_state.elf_name,
                "panel_source": self_panel_source,
                "base_speed": self_panel.speed,
                "speed_modifier": self_speed["modifier"],
                "current_speed": self_speed["current_speed"],
                "modifier_items": self_speed["items"],
                "unknown_factors": self_speed["unknown_factors"],
            },
            "active_enemy": active_enemy,
            "enemy_team": enemy_team,
            "assumptions": {
                "enemy_speed_individual_talent": 10,
                "neutral_speed_nature_multiplier": "1.0",
                "positive_speed_nature_multiplier": "1.2",
            },
        }

    def _speed_preview_for_enemy_target(
        self,
        *,
        battle: Battle,
        self_speed: dict[str, Any],
        target_state: BattleElfState,
        target_estimate: EnemyPanelEstimate | None,
        effects: list[BattleEffectInstance],
        effect_definitions: dict[str, EffectDefinition],
        elf_definition: ElfDefinition | None,
    ) -> dict[str, Any]:
        """计算单个敌方目标的推定/未加速/加速三档速度对比。"""
        target_panel, target_panel_source = self._effective_panel_stats_for_state(
            target_state,
            target_estimate,
        )
        target_speed_modifier = self._speed_with_effect_modifiers(
            battle=battle,
            base_speed=target_panel.speed if target_panel else 0,
            side=target_state.side,
            elf_id=target_state.elf_id,
            effects=effects,
            effect_definitions=effect_definitions,
            elf_definition=self.db.get(ElfDefinition, target_state.leader_form_id)
            if target_state.leader_form_id else elf_definition,
        )
        rows: list[dict[str, Any]] = []
        steps = target_speed_modifier["steps"]
        if target_panel is not None:
            rows.append(
                self._speed_preview_row(
                    self_current_speed=int(self_speed["current_speed"]),
                    label=self._speed_panel_source_label(target_panel_source),
                    source=target_panel_source,
                    enemy_base_speed=target_panel.speed,
                    enemy_speed_modifier=int(target_speed_modifier["modifier"]),
                    unknown_factors=target_speed_modifier["unknown_factors"],
                )
            )

        if elf_definition is not None:
            neutral_base_speed = self._assumed_speed_for_elf(
                elf_definition,
                nature_multiplier=Decimal("1.0"),
                speed_individual=10, level=target_state.level,
            )
            positive_base_speed = self._assumed_speed_for_elf(
                elf_definition,
                nature_multiplier=Decimal("1.2"),
                speed_individual=10, level=target_state.level,
            )
            rows.extend(
                [
                    self._speed_preview_row(
                        self_current_speed=int(self_speed["current_speed"]),
                        label="未加速性格 + 速度资质10",
                        source="assumption_neutral_speed_10",
                        enemy_base_speed=neutral_base_speed,
                        enemy_speed_modifier=apply_speed_steps(neutral_base_speed, steps)[0],
                        unknown_factors=target_speed_modifier["unknown_factors"],
                    ),
                    self._speed_preview_row(
                        self_current_speed=int(self_speed["current_speed"]),
                        label="加速性格 + 速度资质10",
                        source="assumption_positive_speed_10",
                        enemy_base_speed=positive_base_speed,
                        enemy_speed_modifier=apply_speed_steps(positive_base_speed, steps)[0],
                        unknown_factors=target_speed_modifier["unknown_factors"],
                    ),
                ]
            )

        return {
            "side": target_state.side,
            "elf_id": target_state.elf_id,
            "elf_name": target_state.elf_name,
            "effective_elf_id": self._effective_elf_id_for_state(target_state),
            "effective_elf_name": target_state.runtime_form_elf_name or target_state.elf_name,
            "is_active_target": target_state.elf_id == battle.enemy_active_elf_id,
            "speed_modifier": int(target_speed_modifier["modifier"]),
            "modifier_items": target_speed_modifier["items"],
            "unknown_factors": target_speed_modifier["unknown_factors"],
            "rows": rows,
        }

    @staticmethod
    def _speed_preview_row(
        *,
        self_current_speed: int,
        label: str,
        source: str,
        enemy_base_speed: int,
        enemy_speed_modifier: int,
        unknown_factors: list[str],
    ) -> dict[str, Any]:
        enemy_current_speed = max(enemy_base_speed + enemy_speed_modifier, 0)
        delta = self_current_speed - enemy_current_speed
        if delta > 0:
            relation = "self_faster"
        elif delta < 0:
            relation = "enemy_faster"
        else:
            relation = "speed_tie"
        return {
            "label": label,
            "source": source,
            "enemy_base_speed": enemy_base_speed,
            "enemy_speed_modifier": enemy_speed_modifier,
            "enemy_current_speed": enemy_current_speed,
            "self_current_speed": self_current_speed,
            "delta": delta,
            "relation": relation,
            "is_close": 0 < abs(delta) <= 3,
            "unknown_factors": list(unknown_factors),
        }

    @staticmethod
    def _speed_panel_source_label(panel_source: str) -> str:
        labels = {
            "runtime_state": "当前面板",
            "enemy_estimated_panel": "推定配置",
            "enemy_default_panel": "默认配置",
        }
        return labels.get(panel_source, "推定配置")

    @staticmethod
    def _assumed_speed_for_elf(
        elf: ElfDefinition,
        *,
        nature_multiplier: Decimal,
        speed_individual: int,
        level: int = 60,
    ) -> int:
        return StatCalculator.calculate_non_hp(
            elf.base_speed_talent,
            speed_individual,
            nature_multiplier, level,
        )

    def _effect_definitions_for_instances(
        self,
        effects: list[BattleEffectInstance],
    ) -> dict[str, EffectDefinition]:
        effect_ids = {effect.effect_id for effect in effects if effect.effect_id}
        return {
            item.effect_id: item
            for item in self.db.scalars(
                select(EffectDefinition).where(EffectDefinition.effect_id.in_(effect_ids))
            ).all()
        } if effect_ids else {}

    def _speed_with_effect_modifiers(
        self,
        *,
        base_speed: int,
        side: str,
        elf_id: str,
        effects: list[BattleEffectInstance],
        effect_definitions: dict[str, EffectDefinition],
        elf_definition: ElfDefinition | None = None,
        battle: Battle | None = None,
    ) -> dict[str, Any]:
        """按获得次序结算固定速度与百分比速度。"""
        sources = []
        unknown_factors: list[str] = []
        if battle:
            from app.services import threat_service

            owner = active_states(self.db, battle).get(side)
            if owner and owner.elf_id == elf_id:
                unknown_factors.extend(threat_service.unknown_factors(
                    self.db, owner, battle.turn_number, field="speed",
                ))
        for effect in effects:
            if not self._effect_applies_to_speed_target(effect, side, elf_id):
                continue
            definition = effect_definitions.get(effect.effect_id)
            if definition is None or definition.deleted_at is not None:
                continue
            rule = loads_json(definition.stat_modifier_json, {})
            for stat_modifier in self._iter_speed_stat_modifiers(rule):
                percent = stat_modifier.get("value_type") == "percent_add"
                value = (
                    Decimal(str(stat_modifier["value_per_layer"]))
                    if percent and stat_modifier.get("value_per_layer") is not None
                    else self._flat_speed_modifier_value(stat_modifier, 1)
                )
                if value is None:
                    unknown_factors.append(f"speed_modifier_not_supported:{effect.effect_id}")
                    continue
                if stat_modifier.get("value_per_layer") is None:
                    value /= max(1, effect.layers)
                sources.append((effect, definition.effect_name, value, percent))
        steps, missing = ordered_speed_steps(self.db, sources)
        forms = loads_json(elf_definition.forms_json, {}) if elf_definition else {}
        ability = forms.get("ability") if isinstance(forms, dict) else None
        if (isinstance(ability, dict)
                and ability.get("description") == "天气为沙暴时，自己获得速度+50。"):
            sand = next((e for e in effects if e.effect_id == "weather_sandstorm"), None)
            if sand:
                steps.append(dict(
                    stamp=sand.created_at.replace(tzinfo=None), effect_id=sand.effect_id,
                    effect_name="流沙统治者", unit=Decimal(50), layers=1, percent=False,
                ))
                steps.sort(key=lambda step: step["stamp"])
        if battle and isinstance(ability, dict) and ability.get("description") == (
            tactical.DRILL + "，若敌方总能耗大于15，自己获得速度+75。"
        ):
            target = active_states(self.db,battle).get("enemy" if side=="self" else "self")
            costs = self._confirmed_costs(battle,target)
            if costs is None:
                unknown_factors.append("烈冰钻需要对手四槽实际费用")
            elif sum(costs)>15:
                if any(step["percent"] for step in steps):
                    unknown_factors.append("烈冰钻与百分比速度的获得先后未记录")
                steps.append(dict(effect_id="drill_speed",effect_name="烈冰钻",unit=Decimal(75),
                                  layers=1,percent=False))
        unknown_factors.extend(missing)
        modifier_int, items = apply_speed_steps(base_speed, steps)
        return {
            "steps": steps,
            "base_speed": base_speed,
            "modifier": modifier_int,
            "current_speed": max(base_speed + modifier_int, 0),
            "items": items,
            "unknown_factors": sorted(set(unknown_factors)),
        }

    @staticmethod
    def _effect_applies_to_speed_target(
        effect: BattleEffectInstance,
        side: str,
        elf_id: str,
    ) -> bool:
        if effect.owner_scope == "field":
            return True
        if effect.owner_scope == "side":
            return effect.owner_side == side
        if effect.owner_scope == "elf":
            return effect.owner_side == side and effect.owner_elf_id == elf_id
        return False

    @staticmethod
    def _iter_speed_stat_modifiers(rule: Any) -> list[dict[str, Any]]:
        if not isinstance(rule, dict):
            return []
        modifiers = rule.get("modifiers")
        if isinstance(modifiers, list):
            return [
                item for item in modifiers
                if isinstance(item, dict) and item.get("stat") == StatKey.SPEED.value
            ]
        if rule.get("stat") == StatKey.SPEED.value:
            return [rule]
        return []

    @staticmethod
    def _flat_speed_modifier_value(
        modifier: dict[str, Any],
        layers: int,
    ) -> Decimal | None:
        value_type = modifier.get("value_type")
        modifier_type = modifier.get("modifier_type")
        is_flat = value_type == "flat_add" or modifier_type in {"flat_add", "flat_speed"}
        if not is_flat:
            return None
        if modifier.get("value_per_layer") is not None:
            return Decimal(str(modifier["value_per_layer"])) * Decimal(str(layers or 1))
        if modifier.get("value") is not None:
            return Decimal(str(modifier["value"]))
        return None

    def _skill_slot_damage_preview(
        self,
        battle: Battle,
        slot: dict[str, Any],
        skill: SkillDefinition,
        elves: list[BattleElfState],
        state_by_key: dict[tuple[str, str], BattleElfState],
        panel_by_key: dict[tuple[str, str], tuple[PanelStats, str]],
        elf_definitions: dict[str, ElfDefinition],
        snapshot_payload: list[dict[str, Any]],
        entry_preview: dict[str, Any],
    ) -> dict[str, Any]:
        """计算技能对对方当前上场和后备精灵的理论伤害。"""
        if s6.reviewed(skill) == "万毒鸩羽":
            return dict(status="not_attack_skill", reason="poison_only",
                        current_target=None, targets=[])
        if (slot.get("current_power") is None and skill.base_power is None
                and skill.skill_name in {"以重制重", "吨位压制", "砂糖弹球", "占星术"}):
            return dict(status="formula_unavailable", reason="unconfirmed_power",
                        current_target=None, targets=[])
        if skill.battle_category not in {"physical", "magic"} or (
            slot.get("current_power") is None and skill.base_power is None
            and skill.raw_description not in tactical.REPLACE_POWER
            and s6.reviewed(skill) != "糖酵解"
        ):
            return {
                "status": "not_attack_skill",
                "reason": "skill_category_or_power_not_supported",
                "current_target": None,
                "targets": [],
            }

        attacker_side = str(slot.get("side") or "")
        attacker_elf_id = str(slot.get("elf_id") or "")
        attacker_panel_entry = panel_by_key.get((attacker_side, attacker_elf_id))
        if attacker_panel_entry is None:
            return {
                "status": "missing_attacker_panel",
                "current_target": None,
                "targets": [],
            }
        attacker_panel, attacker_panel_source = attacker_panel_entry
        defender_side = Side.ENEMY.value if attacker_side == Side.SELF.value else Side.SELF.value
        active_target_elf_id = (
            battle.enemy_active_elf_id if defender_side == Side.ENEMY.value
            else battle.self_active_elf_id
        )

        targets: list[dict[str, Any]] = []
        for target_state in elves:
            if target_state.side != defender_side:
                continue
            target = self._damage_preview_for_target(
                battle=battle,
                slot=slot,
                skill=skill,
                attacker_panel=attacker_panel,
                attacker_panel_source=attacker_panel_source,
                target_state=target_state,
                target_panel_entry=panel_by_key.get((target_state.side, target_state.elf_id)),
                attacker_definition=elf_definitions.get(
                    self._effective_elf_id_for_state(
                        state_by_key.get((attacker_side, attacker_elf_id))
                    )
                ),
                defender_definition=elf_definitions.get(
                    self._effective_elf_id_for_state(target_state)
                ),
                snapshot_payload=snapshot_payload,
                is_active_target=target_state.elf_id == active_target_elf_id,
                entry_preview=entry_preview,
            )
            targets.append(target)

        current_target = next((item for item in targets if item.get("is_active_target")), None)
        return {
            "status": "resolved" if current_target is not None else "no_opposing_targets",
            "preview_scope": "theoretical_current_state",
            "current_target": current_target,
            "targets": targets,
        }

    def _damage_preview_for_target(
        self,
        *,
        battle: Battle,
        slot: dict[str, Any],
        skill: SkillDefinition,
        attacker_panel: PanelStats,
        attacker_panel_source: str,
        target_state: BattleElfState,
        target_panel_entry: tuple[PanelStats, str] | None,
        attacker_definition: ElfDefinition | None,
        defender_definition: ElfDefinition | None,
        snapshot_payload: list[dict[str, Any]],
        is_active_target: bool,
        entry_preview: dict[str, Any],
    ) -> dict[str, Any]:
        base_result: dict[str, Any] = {
            "side": target_state.side,
            "elf_id": target_state.elf_id,
            "elf_name": target_state.elf_name,
            "effective_elf_id": self._effective_elf_id_for_state(target_state),
            "effective_elf_name": target_state.runtime_form_elf_name or target_state.elf_name,
            "is_active_target": is_active_target,
            "current_hp_percent": target_state.current_hp_percent,
        }
        if (slot.get("charge_preview") or {}).get("pending_power"):
            return dict(base_result, status="formula_unavailable",
                        missing_parts=["charge_received_attack_power"],
                        unknown_factors=["等待确认蓄力期间是否受击及单段最终威力"])
        if target_panel_entry is None:
            return {
                **base_result,
                "status": "formula_unavailable",
                "missing_parts": ["defender_panel_stats"],
                "unknown_factors": [],
            }

        defender_panel, defender_panel_source = target_panel_entry
        attacker_elements = self._element_types_from_definition(attacker_definition)
        defender_elements = self._element_types_from_definition(defender_definition)
        if formation := entry_preview.get("formation_context"):
            owner, text, active_key = formation
            if active_key != (target_state.side, target_state.elf_id):
                entry_preview = entry_preview.copy()
                if text == tactical.DIVERSITY:
                    entry_preview["power_add"] -= entry_preview.pop("trait_power_add", 0)
                if text in tactical.DRILLS:
                    entry_preview.pop("trait_power_percent", None)
                entry_preview.pop("formation_power", None)
                entry_preview.pop("trait_unknown", None)
                extra = self._formation_bonus(
                    battle, owner, target_state, text, skill, slot.get("effective_energy_cost"),
                )
                entry_preview.update(extra)
                entry_preview["power_add"] += extra.get("trait_power_add", 0)
        if any("四槽" in value or "两侧技能" in value
               for value in entry_preview.get("trait_unknown", [])):
            return dict(base_result, status="formula_unavailable",
                        missing_parts=["skill_formation"],
                        unknown_factors=entry_preview.get("trait_unknown", []))
        if pair := entry_preview.get("target_rule"):
            entry_preview = {**entry_preview, **trait_service.attack_bonus(
                pair[0], skill, pair[1], target_state.elf_id, snapshot_payload,
                slot.get("effective_energy_cost"), attacker_elements,
            )}
            entry_preview.pop("trait_unknown", None)
        payload = {"resolve_rules": True}
        if slot.get("wish_attack"):
            payload["response_status_success"] = False
        base_power = (
            slot.get("current_power")
            if slot.get("current_power") is not None
            else 0 if s6.reviewed(skill) == "糖酵解" else skill.base_power
        )
        context = DamageFormulaContext(
            battle_id=battle.battle_id,
            attacker_side=str(slot.get("side") or ""),
            attacker_elf_id=str(slot.get("elf_id") or ""),
            defender_side=target_state.side,
            defender_elf_id=target_state.elf_id,
            skill_id=skill.skill_id,
            skill_element_type=skill.element_type,
            skill_category=skill.battle_category,
            base_power=base_power,
            attacker_panel_stats=attacker_panel,
            defender_panel_stats=defender_panel,
            defender_max_hp=defender_panel.hp,
            defender_hp_percent=target_state.current_hp_percent,
            attacker_element_types=attacker_elements,
            defender_element_types=defender_elements,
            snapshot_payload=snapshot_payload,
        )
        context.entry_attack_percent = entry_preview["attack_up"]
        context.unknown_factors.extend(entry_preview.get("trait_unknown", []))
        context.unknown_factors.extend(entry_preview.get("profile_unknown", []))
        payload["condition_flags"] = entry_preview["flags"]
        from app.services.passive_stat_service import pair

        actor = self.db.scalar(select(BattleElfState).where(
            BattleElfState.battle_id == battle.battle_id,
            BattleElfState.side == context.attacker_side,
            BattleElfState.elf_id == context.attacker_elf_id,
            BattleElfState.deleted_at.is_(None),
        ))
        context.attacker_level = actor.level if actor else 60
        context.defender_level = target_state.level
        context.level_vulnerability = vulnerability(
            current_ability(self.db, target_state), target_state.level,
        )
        context.rule_resolution_details["conditional_trait_stats"] = pair(
            self.db, battle, actor, target_state, snapshot_payload,
        )
        context.rule_resolution_details["cost_power_add"] = entry_preview.get("cost_power_add")
        from app.services.live_rule_service import attack_options, match

        current = entry_preview.get("situation_targets", {}).get(
            target_state.elf_id, entry_preview.get("situation"),
        )
        if current:
            if current["unknown"] and current["field"] != "energy":
                return dict(base_result, status="formula_unavailable",
                            missing_parts=["situation"], unknown_factors=current["unknown"])
            context.rule_resolution_details["disable_skill_dynamic_power_rules"] = True
            context.rule_resolution_details["situation"] = current
            payload["skill_response_rule"] = {}
        steps = entry_preview.get("followup_targets", {}).get(
            target_state.elf_id, entry_preview.get("followup"),
        )
        if steps:
            if any(step["unknown"] for step in steps):
                return dict(base_result, status="formula_unavailable",
                            missing_parts=["followup_condition"],
                            unknown_factors=list(dict.fromkeys(
                                msg for step in steps for msg in step["unknown"]
                            )))
            context.rule_resolution_details["disable_skill_dynamic_power_rules"] = True
        elif (group := match(skill)) and group[0] in {"attack_response", "attack_choice"}:
            payload["skill_response_rule"] = {}
        resolved_context = RuleResolver(self.db).resolve_damage_context(context, payload)
        if "formation_power" in entry_preview:
            resolved_context.base_power = entry_preview["formation_power"]
        skill_modifier = self._skill_power_modifier_from_effects(
            resolved_context,
            snapshot_payload,
            str(slot.get("slot_id") or ""),
        )
        burst_inheritance = entry_preview["inheritance"]
        merge_power_modifiers(
            resolved_context, skill_modifier, trait_service.power_multiplier(entry_preview),
            entry_preview["power_add"] + Decimal(str(burst_inheritance.get("power_add") or 0)),
        )
        if current:
            situation_service.apply_power(resolved_context, current)
        base_hit_count = int(resolved_context.hit_count or 1) + int(
            skill_modifier["hit_count_delta"]
        )
        base_hit_count += entry_preview.get("trait_hits", 0)
        resolved_context.hit_count = max(
            int(
                Decimal(str(base_hit_count))
                * Decimal(str(skill_modifier.get("hit_count_multiplier") or "1"))
            ),
            1,
        )
        fixed_hit_count = entry_preview.get("trait_fixed_hit_count") or {}
        if fixed_hit_count.get("status") == "resolved":
            resolved_context.hit_count = int(fixed_hit_count["hit_count"])
        elif fixed_hit_count.get("status") == "conflict":
            resolved_context.unknown_factors.append("fixed_hit_count_trait_conflict")
            resolved_context.rule_resolution_details["trait_fixed_hit_count"] = fixed_hit_count
        if skill_modifier["items"]:
            resolved_context.rule_resolution_details["skill_modifier"] = skill_modifier["items"]
        response_preview = {}
        if steps:
            from app.services.live_rule_service import apply_followup

            by_use = []
            for step in steps:
                variant = resolved_context.model_copy(deep=True)
                if step.get("hit_delta") and fixed_hit_count.get("status") != "resolved":
                    variant.hit_count = max(1, int(
                        Decimal(base_hit_count + step["hit_delta"])
                        * Decimal(str(skill_modifier.get("hit_count_multiplier") or "1"))
                    ))
                apply_followup(variant, step)
                calculated = calculate_formula(variant)
                by_use.append((variant, calculated))
            resolved_context, result = by_use[0]
            if len(steps) > 1 and all(r.damage_value is not None for _, r in by_use):
                response_preview["damage_by_use"] = [
                    dict(use_index=i, damage=r.damage_value,
                         layers=damage_layers(ctx, r).model_dump(mode="json"))
                    for i, (ctx, r) in enumerate(by_use, 1)
                ]
        else:
            result = calculate_formula(resolved_context)
        if s6.reviewed(skill) == "玫瑰斩" and result.damage_value is not None:
            uses = max(1, 1 + entry_preview["use_count_delta"]
                       + int(skill_modifier.get("use_count_delta") or 0)
                       + int(burst_inheritance.get("use_count_delta") or 0))
            total = result.damage_value * uses * 2
            response_preview["attack_options"] = [dict(
                option_id="status", label="应对状态时每次使用追加一次免费攻击",
                damage=total, requires_response=True, layers=None,
                percent=round(total / defender_panel.hp * 100, 2) if defender_panel.hp else None,
            )]
        if slot.get("wish_attack"):
            wish_context = resolved_context.model_copy(
                update={"response_multiplier": Decimal("2.5")}
            )
            response = calculate_formula(wish_context)
            if response.damage_value is not None:
                response_preview["wish_response_damage"] = response.damage_value
                if wish_layers := damage_layers(wish_context, response):
                    response_preview["wish_response_layers"] = wish_layers.model_dump(mode="json")
        dynamic_power_rule = self._dynamic_power_rule_for_skill(skill)
        unknown_factors = list(result.unknown_factors)
        missing_parts = list(result.missing_parts)
        if dynamic_power_rule is not None:
            missing_parts.append("dynamic_power_formula")
            unknown_factors.extend(dynamic_power_rule.get("unknown_factors", []))
        effective_use_count = max(
            1
            + entry_preview["use_count_delta"]
            + int(skill_modifier.get("use_count_delta") or 0)
            + int(burst_inheritance.get("use_count_delta") or 0),
            1,
        )
        if "wish_response_damage" in response_preview and defender_panel.hp:
            response_preview["wish_response_damage"] *= effective_use_count
            response_preview["wish_response_percent"] = round(
                response_preview["wish_response_damage"] / defender_panel.hp * 100, 2
            )
        if options := attack_options(
            skill, resolved_context, effective_use_count, defender_panel.hp,
        ):
            response_preview["attack_options"] = options
        single_use_total_damage = result.damage_value
        effective_total_damage = (
            single_use_total_damage * effective_use_count
            if single_use_total_damage is not None
            else None
        )
        if response_preview.get("damage_by_use"):
            effective_total_damage = sum(row["damage"] for row in response_preview["damage_by_use"])
        percent = (
            round(result.damage_value / defender_panel.hp * 100, 2)
            if result.damage_value is not None and defender_panel.hp
            else None
        )
        effective_percent = (
            round(effective_total_damage / defender_panel.hp * 100, 2)
            if effective_total_damage is not None and defender_panel.hp
            else None
        )
        explanation = result.explanation or {}
        rule_details = explanation.get("rule_resolution_details")
        if not isinstance(rule_details, dict):
            rule_details = resolved_context.rule_resolution_details
        dynamic_power_unresolved = dynamic_power_rule is not None
        layers = None if dynamic_power_unresolved else damage_layers(resolved_context, result)
        return {
            **base_result,
            "status": "formula_unavailable" if dynamic_power_unresolved else result.status,
            "damage_value": None if dynamic_power_unresolved else result.damage_value,
            "damage_percent": None if dynamic_power_unresolved else percent,
            "damage_percent_text": (
                None if dynamic_power_unresolved else f"{percent}%" if percent is not None else None
            ),
            "confidence": result.confidence,
            "missing_parts": list(dict.fromkeys(missing_parts)),
            "unknown_factors": list(dict.fromkeys(unknown_factors)),
            "dynamic_power_rule": dynamic_power_rule,
            "attacker_panel_source": attacker_panel_source,
            "defender_panel_source": defender_panel_source,
            "defender_max_hp": defender_panel.hp,
            "single_damage": None if dynamic_power_unresolved else explanation.get("single_damage"),
            "hit_count": explanation.get("hit_count"),
            "hit_count_source": explanation.get("hit_count_source"),
            "total_damage": None if dynamic_power_unresolved else explanation.get("total_damage"),
            "single_use_total_damage": (
                None if dynamic_power_unresolved else single_use_total_damage
            ),
            "effective_use_count": effective_use_count,
            **response_preview,
            "burst_inheritance": burst_inheritance,
            "effective_total_damage": (
                None if dynamic_power_unresolved else effective_total_damage
            ),
            "effective_total_damage_percent": (
                None if dynamic_power_unresolved else effective_percent
            ),
            "hit_rule": rule_details.get("hit_rule") if isinstance(rule_details, dict) else None,
            "damage_layers": layers.model_dump(mode="json") if layers else None,
            "stat_modifiers": (rule_details.get("stat_stage_multiplier") or {}).get("items", []),
            "multipliers": {
                "display_power": explanation.get("display_power"),
                "stab": self._rule_detail_value(rule_details, "stab_multiplier"),
                "type": self._rule_detail_value(rule_details, "type_multiplier"),
                "weather": self._rule_detail_value(rule_details, "weather_multiplier"),
                "stat_stage": str(resolved_context.stat_stage_multiplier),
                "power": self._format_decimal(Decimal(str(resolved_context.power_multiplier))),
            },
        }

    def _skill_slot_power_preview(
        self,
        battle: Battle,
        slot: dict[str, Any],
        skill: SkillDefinition,
        snapshot_payload: list[dict[str, Any]],
        attacker_element_types: list[str],
        active_elf_by_side: dict[str, str | None],
        entry_preview: dict[str, Any],
    ) -> dict[str, Any]:
        """计算当前工作台技能槽上的公式输入威力预览。"""
        base_power = (
            slot.get("current_power")
            if slot.get("current_power") is not None
            else 0 if s6.reviewed(skill) == "糖酵解" else skill.base_power
        )
        if (slot.get("charge_preview") or {}).get("pending_power"):
            base_power = None
        if skill.raw_description in tactical.REPLACE_POWER:
            base_power = entry_preview.get("formation_power")
        if base_power is None:
            return {
                "unknown_factors": entry_preview.get("trait_unknown", []),
                "status": "no_power",
                "base_power": None,
                "effective_display_power": None,
                "preview_scope": "non_damage_or_unknown_power",
            }
        attacker_side = str(slot.get("side") or "")
        defender_side = Side.ENEMY.value if attacker_side == Side.SELF.value else Side.SELF.value
        context = DamageFormulaContext(
            battle_id=battle.battle_id,
            attacker_side=attacker_side,
            attacker_elf_id=str(slot.get("elf_id") or ""),
            defender_side=defender_side,
            defender_elf_id=active_elf_by_side.get(defender_side),
            skill_id=skill.skill_id,
            skill_element_type=skill.element_type,
            skill_category=skill.battle_category,
            base_power=base_power,
            attacker_element_types=attacker_element_types,
            snapshot_payload=snapshot_payload,
        )
        context.entry_attack_percent = entry_preview["attack_up"]
        context.unknown_factors.extend(entry_preview.get("trait_unknown", []))
        context.unknown_factors.extend(entry_preview.get("profile_unknown", []))
        context.rule_resolution_details["condition_flags"] = entry_preview["flags"]
        context.rule_resolution_details["cost_power_add"] = entry_preview.get("cost_power_add")
        context.stab_multiplier = (
            Decimal("1.25")
            if any(
                element_type_matches(skill.element_type, item)
                for item in attacker_element_types
            )
            else Decimal("1")
        )
        from app.services.passive_stat_service import pair

        actors = {
            (s.side, s.elf_id): s for s in self.db.scalars(select(BattleElfState).where(
                BattleElfState.battle_id == battle.battle_id,
                BattleElfState.deleted_at.is_(None),
            ))
        }
        context.rule_resolution_details["conditional_trait_stats"] = pair(
            self.db, battle, actors.get((attacker_side, context.attacker_elf_id)),
            actors.get((defender_side, context.defender_elf_id)), snapshot_payload,
        )
        current = entry_preview.get("situation")
        if current:
            if current["unknown"] and current["field"] == "power":
                return dict(status="formula_unavailable", base_power=base_power,
                            effective_display_power=None, missing_parts=["situation"],
                            unknown_factors=current["unknown"])
            context.rule_resolution_details["disable_skill_dynamic_power_rules"] = True
        steps = entry_preview.get("followup")
        if steps:
            if steps[0]["unknown"]:
                return dict(status="formula_unavailable", base_power=base_power,
                            effective_display_power=None, missing_parts=["followup_condition"],
                            unknown_factors=steps[0]["unknown"])
            context.rule_resolution_details["disable_skill_dynamic_power_rules"] = True
        details = ModifierResolver(self.db).resolve_formula_modifiers(
            context, {"condition_flags": entry_preview["flags"]}
        )
        skill_modifier = self._skill_power_modifier_from_effects(
            context,
            snapshot_payload,
            str(slot.get("slot_id") or ""),
        )
        burst_inheritance = entry_preview["inheritance"]
        merge_power_modifiers(
            context, skill_modifier, trait_service.power_multiplier(entry_preview),
            entry_preview["power_add"] + Decimal(str(burst_inheritance.get("power_add") or 0)),
        )
        if steps:
            from app.services.live_rule_service import apply_followup

            apply_followup(context, steps[0])
        if current:
            situation_service.apply_power(context, current)
        flat_power_bonus = context.flat_power_bonus
        effective_power = display_power(context)
        dynamic_power_rule = self._dynamic_power_rule_for_skill(skill)
        return {
            "status": "formula_unavailable" if dynamic_power_rule else "resolved",
            "base_power": base_power,
            "static_base_power": skill.base_power,
            "effective_display_power": (
                None if dynamic_power_rule else self._decimal_to_number(effective_power)
            ),
            "effective_display_power_text": (
                None if dynamic_power_rule else self._format_decimal(effective_power)
            ),
            "preview_scope": "current_state_without_type_effectiveness_or_response",
            "multipliers": {
                "stab": self._format_decimal(Decimal(str(context.stab_multiplier))),
                "stat_stage": self._format_decimal(Decimal(str(context.stat_stage_multiplier))),
                "weather": self._format_decimal(Decimal(str(context.weather_multiplier))),
                "skill_power": self._format_decimal(Decimal(str(context.power_multiplier))),
            },
            "burst_inheritance": burst_inheritance,
            "flat_power_bonus": str(flat_power_bonus),
            "mirror_power_add": int(entry_preview.get("mirror_power_add") or 0),
            "details": {
                **details,
                "skill_modifier": skill_modifier["items"],
            },
            "dynamic_power_rule": dynamic_power_rule,
            "missing_parts": ["dynamic_power_formula"] if dynamic_power_rule else [],
            "unknown_factors": list(context.unknown_factors) + (
                list(dynamic_power_rule.get("unknown_factors", [])) if dynamic_power_rule else []
            ),
        }

    def entry_damage_bonus(
        self, battle: Battle, actor: BattleElfState, skill: SkillDefinition, event: BattleEvent,
    ) -> dict:
        """独立伤害录入与工作台共享当时的首回合和迸发威力。"""
        timing = entry_timing(self.db, actor, event.turn_number, created=event.created_at)
        frozen = {"attacker_level": actor.level}
        if actor.leader_form_id:
            form = self.db.get(ElfDefinition, self._effective_elf_id_for_state(actor))
            frozen["actor_elements"] = self._element_types_from_definition(form)
        if skill.skill_id.startswith((resonance_service.TEAM, resonance_service.SLOT)):
            category = resonance_service.wish_category(
                self, actor, self._active_effect_snapshot_payload(event.battle_id)
            )
            frozen["wish_category"] = category
            skill = SkillDefinition(**{**model_to_dict(skill), "skill_category": category})
        preview = self._entry_preview(
            battle, {"side": actor.side, "elf_id": actor.elf_id}, skill, timing,
            return_bonuses(self.db, battle, event).get(actor.side), event,
        )
        text = (timing.ability.get("description") or "") if timing else ""
        if (text == "天气为雨天时，使用水系攻击技能时吸血100%。"
                and skill.battle_category in {"physical", "magic"}
                and element_type_matches(skill.element_type, "water")):
            frozen["rain_drain"] = True
        if s6.reviewed(skill) in {"蝙蝠", "龙之突进"}:
            frozen["skill_drain"] = 50
        if skill.raw_description == tactical.BEAST and actor.current_hp_percent is not None:
            frozen["skill_drain"] = 50 if actor.current_hp_percent < 50 else 0
        dynamic = {key: preview[key] for key in (
            "trait_power_percent", "previous_use_event_id", "trait_unknown", "profile_unknown",
        ) if key in preview}
        if skill.skill_name == REFRACTION_SKILL_NAME:
            slots = formation_service.confirmed_slots(self.db, actor)
            effects = refraction_effects(
                [
                    {
                        "skill_id": carried.skill_id,
                        "skill_name": carried.skill_name,
                        "element_type": carried.element_type,
                        "slot_index": slot.slot_index,
                    }
                    for slot, carried in slots
                ],
                refraction_skill_id=skill.skill_id,
            )
            dynamic["skill_set_effects"] = {
                "status": "resolved" if effects is not None else "unknown",
                "effects": effects or [],
                "reason": None if effects is not None else "need_four_confirmed_skill_slots",
            }
        if parsed := attack_rule(text):
            target = (battle.enemy_active_elf_id if actor.side == "self"
                      else battle.self_active_elf_id)
            form = self.db.get(ElfDefinition, self._effective_elf_id_for_state(actor))
            dynamic = trait_service.attack_bonus(
                parsed[0], skill, actor, event.target_elf_id or target,
                self._active_effect_snapshot_payload(event.battle_id),
                self._attack_unit_cost(event, skill, preview)
                if parsed[0].kind in ("cost_eq", "cost_gt") else None,
                self._element_types_from_definition(form),
            )
        if skill.battle_category in ("magic", "physical"):
            target = active_states(self.db, battle).get("enemy" if actor.side == "self" else "self")
            if event.target_elf_id and (not target or event.target_elf_id != target.elf_id):
                target = self.db.scalar(select(BattleElfState).where(
                    BattleElfState.battle_id == battle.battle_id,
                    BattleElfState.side != actor.side, BattleElfState.elf_id == event.target_elf_id,
                    BattleElfState.deleted_at.is_(None),
                ))
            unit = self._attack_unit_cost(event, skill, preview) if tactical.cost_power(
                skill.raw_description or ""
            ) else None
            dynamic.update(self._formation_bonus(battle, actor, target, text, skill, unit))
        from app.services.passive_stat_service import pair

        opponent = self.db.scalar(select(BattleElfState).where(
            BattleElfState.battle_id == battle.battle_id,
            BattleElfState.side != actor.side,
            BattleElfState.elf_id == (event.target_elf_id or (
                battle.enemy_active_elf_id if actor.side == "self" else battle.self_active_elf_id
            )),
            BattleElfState.deleted_at.is_(None),
        ))
        frozen["actor_panel"] = loads_json(actor.panel_stats_json, {})
        if opponent:
            frozen.update(
                defender_id=opponent.elf_id, defender_level=opponent.level,
                defender_panel=loads_json(opponent.panel_stats_json, {}),
                level_vulnerability=str(vulnerability(
                    current_ability(self.db, opponent), opponent.level,
                )),
            )
        frozen["conditional_trait_stats"] = pair(
            self.db, battle, actor, opponent,
            self._active_effect_snapshot_payload(battle.battle_id),
            before=event,
        )
        mirror_power = self._mirror_power_for_skill(battle, actor, skill.skill_id, event)
        frozen["mirror_power_add"] = mirror_power["power_add"]
        frozen["mirror_power_applications"] = mirror_power["applications"]
        return {
            **dynamic, **frozen,
            "profile_unknown": preview.get("profile_unknown", []),
            "attack_up": preview["attack_up"],
            "power_add": preview["power_add"] + preview["inheritance"]["power_add"]
            + dynamic.get("trait_power_add", 0) + dynamic.get("cost_power_add", 0)
            + dynamic.get("adjacent_add",0) + mirror_power["power_add"],
        }

    def _mirror_power_for_skill(
        self,
        battle: Battle,
        actor: BattleElfState,
        skill_id: str,
        event: BattleEvent | None = None,
    ) -> dict[str, Any]:
        """汇总本次入场以来漫反射已绑定到该技能身份的强化。"""
        turn = event.turn_number if event else battle.turn_number
        entry = resolve_entry(
            self.db,
            actor,
            turn,
            order=event.action_order if event else None,
            created=event.created_at if event else None,
        )
        if not entry or not entry.entry_event_id:
            return {"power_add": 0, "applications": [], "status": "unknown_entry"}

        rows = self.db.scalars(
            select(BattleEvent).where(
                BattleEvent.battle_id == battle.battle_id,
                BattleEvent.actor_side == actor.side,
                BattleEvent.actor_elf_id == actor.elf_id,
                BattleEvent.event_type == BattleEventType.SKILL_USE.value,
                BattleEvent.is_voided.is_(False),
                BattleEvent.deleted_at.is_(None),
            ).order_by(BattleEvent.turn_number, BattleEvent.created_at)
        )
        applications: list[dict[str, Any]] = []
        for row in rows:
            if event and not precedes(row, turn, event.action_order, event.created_at):
                continue
            source_skill = self.db.get(SkillDefinition, row.skill_id) if row.skill_id else None
            if not self._mirror_power_hook(source_skill):
                continue
            data = loads_json(row.payload_json, {})
            if not isinstance(data, dict):
                continue
            for item in data.get("mirror_power_results", []):
                if (
                    isinstance(item, dict)
                    and item.get("status") == "applied"
                    and item.get("source_event_id") == row.event_id
                    and item.get("source_skill_id") == row.skill_id
                    and item.get("entry_event_id") == entry.entry_event_id
                    and item.get("skill_id") == skill_id
                ):
                    applications.append(item)
        return {
            "power_add": sum(int(item.get("power_add") or 0) for item in applications),
            "applications": applications,
            "status": "active" if applications else "not_applied",
            "entry_event_id": entry.entry_event_id,
        }

    def _apply_mirror_power(
        self,
        event: BattleEvent,
        actor: BattleElfState,
        payload: dict[str, Any],
        runtime: dict[str, Any],
        results: list[dict[str, Any]],
    ) -> None:
        """每次成功使用漫反射，都按当时槽序给各系首招增加身份绑定的 +35。"""
        skill = self.db.get(SkillDefinition, event.skill_id)
        hook = self._mirror_power_hook(skill) if skill else None
        if not skill or not hook:
            return
        battle = self.db.get(Battle, event.battle_id)
        entry = resolve_entry(
            self.db,
            actor,
            event.turn_number,
            order=event.action_order,
            created=event.created_at,
        )
        slots = formation_service.confirmed_slots(self.db, actor)
        if not battle or not entry or not entry.entry_event_id or len(slots) != 4:
            payload["mirror_power_results"] = [{
                "status": "unknown",
                "reason": "需要当前有效入场事实和四个已确认携带技能",
            }]
            return

        selected: dict[str, tuple[BattleSkillSlot, SkillDefinition]] = {}
        for slot, carried in slots:
            element = canonical_element_type(carried.element_type)
            if element and element not in selected:
                selected[element] = slot, carried
        use_count = max(int(runtime.get("effective_use_count") or 1), 1)
        applications = [
            {
                "status": "applied",
                "entry_event_id": entry.entry_event_id,
                "source_event_id": event.event_id,
                "source_skill_id": skill.skill_id,
                "application_index": use_index,
                "skill_id": carried.skill_id,
                "slot_id": slot.slot_id,
                "element_type": element,
                "power_add": int(hook["power_add"]),
            }
            for use_index in range(1, use_count + 1)
            for element, (slot, carried) in selected.items()
        ]
        payload["mirror_power_results"] = applications
        results.append({
            "status": "executed",
            "operation": "mirror_skill_power",
            "application_count": len(applications),
            "power_add_per_application": int(hook["power_add"]),
            "entry_event_id": entry.entry_event_id,
            "bound_skill_ids": list(dict.fromkeys(
                item["skill_id"] for item in applications
            )),
        })

    @staticmethod
    def _mirror_power_hook(skill: SkillDefinition | None) -> dict[str, Any] | None:
        """读取已批准的漫反射槽组成钩子，不按技能名称硬编码执行。"""
        if not skill:
            return None
        rule = loads_json(skill.damage_rule_json, {})
        if not isinstance(rule, dict):
            return None
        review = rule.get("manual_review")
        hooks = review.get("future_hooks") if isinstance(review, dict) else None
        if not isinstance(hooks, list):
            hooks = rule.get("future_hooks")
        if not isinstance(hooks, list):
            return None
        for hook in hooks:
            if (
                not isinstance(hook, dict)
                or hook.get("hook_type") != REFLECTIVE_POWER_HOOK_TYPE
                or hook.get("status") != "executable"
                or hook.get("target") != "actor_side"
                or hook.get("select") != "up_to_one_skill_per_element"
                or hook.get("binding") != "skill_id"
                or hook.get("stacking") != "per_successful_use"
                or hook.get("duration") != "until_actor_leaves"
                or type(hook.get("power_add")) is not int
                or hook["power_add"] <= 0
            ):
                continue
            return hook
        return None

    def _confirmed_costs(
        self, battle: Battle, target: BattleElfState | None,
    ) -> list[int] | None:
        """四槽逐个计算一次使用的实际费用，零费不会抵消其它槽的费用。"""
        rows = formation_service.confirmed_slots(self.db, target)
        if not rows:
            return None
        timing = entry_timing(self.db, target, battle.turn_number)
        bonus = return_bonuses(self.db, battle).get(target.side)
        costs = []
        for slot, skill in rows:
            preview = self._entry_preview(
                battle, dict(side=target.side, elf_id=target.elf_id), skill, timing, bonus,
            )
            event = BattleEvent(
                battle_id=battle.battle_id, turn_number=battle.turn_number, actor_side=target.side,
                actor_elf_id=target.elf_id, skill_id=skill.skill_id,
                payload_json=dumps_json({"condition_flags": preview["flags"]}),
            )
            cost = self._attack_unit_cost(event, skill, preview, slot)
            if cost is None:
                return None
            costs.append(cost)
        return costs

    def _formation_bonus(
        self, battle: Battle, actor: BattleElfState, target: BattleElfState | None,
        text: str, skill: SkillDefinition, unit: int | None, slot_id: str|None = None,
    ) -> dict:
        result = {}
        missing = []
        desc = (skill.raw_description or "").strip()
        if text in tactical.CARRY and tactical.CARRY[text][2] == "percent":
            value = tactical.loadout_bonus(
                text, skill.element_type,
                formation_service.frozen_elements(self.db, actor, battle.turn_number),
            )
            if value is None:
                missing.append("入场四槽未确认")
            else:
                result["trait_power_percent"] = value
        if text == tactical.DIVERSITY:
            elements = formation_service.elements(self.db, target)
            if elements:
                result["trait_power_add"] = len(set(elements)) * 10
                result["target_skill_elements"] = elements
            else:
                missing.append("目标四槽系别未确认")
        if text in tactical.DRILLS or desc == tactical.SWEEP:
            costs = self._confirmed_costs(battle, target)
            if costs is None:
                missing.append("目标四槽单次费用未确认")
            else:
                result["target_skill_costs"] = costs
                if text in tactical.DRILLS:
                    result["trait_power_percent"] = sum(costs) * 10
                if desc == tactical.SWEEP:
                    result["formation_power"] = sum(costs) * 10
        if desc in (tactical.STEEL, tactical.AXES):
            powers = formation_service.adjacent(self.db, actor,skill.skill_id,slot_id)
            if powers is None:
                missing.append("两侧技能威力未确认")
            else:
                result["adjacent_powers"]=powers
                key="formation_power" if desc==tactical.STEEL else "adjacent_add"
                result[key]=tactical.adjacent_power(*powers,difference=desc==tactical.AXES)
        if scale := tactical.cost_power(desc):
            if unit is None or skill.base_energy_cost is None:
                missing.append("技能单次费用未确认")
            else:
                count = max(0, scale[0] * (unit - skill.base_energy_cost))
                result["cost_power_add"] = count * scale[1]
        if missing:
            result["trait_unknown"] = missing
        return result

    def _attack_unit_cost(
        self, event: BattleEvent, skill: SkillDefinition, preview: dict,
        slot: BattleSkillSlot | None = None,
    ) -> int | None:
        """与扣能相同的单次能耗，释放时免二次付费不等于技能为零费。"""
        slot = slot or self.db.scalar(select(BattleSkillSlot).where(
            BattleSkillSlot.battle_id == event.battle_id, BattleSkillSlot.side == event.actor_side,
            BattleSkillSlot.elf_id == event.actor_elf_id,
            BattleSkillSlot.skill_id == skill.skill_id, BattleSkillSlot.deleted_at.is_(None),
        ))
        base = slot.current_energy_cost if slot else None
        if base is None:
            base = skill.base_energy_cost
        if base is None:
            return None
        mods = self._skill_effect_modifiers_for_event(event, skill, slot)
        dynamic = self._skill_dynamic_energy_cost_modifier(event, skill)
        trait = self._trait_skill_cost_modifier(
            event.battle_id, str(event.actor_side), str(event.actor_elf_id), skill,
        )
        if any(i.get("status") == "unknown" for i in trait["items"] + dynamic["items"]):
            return None
        return max(
            base + mods["energy_cost_delta"] + dynamic["energy_cost_delta"]
            + trait["energy_cost_delta"]
            + preview["energy_delta"] + preview["inheritance"]["energy_cost_delta"], 0,
        )

    def _entry_preview(
        self, battle: Battle, slot: dict[str, Any], skill: SkillDefinition,
        timing: EntryTiming | None, bonus: dict | None = None, event: BattleEvent | None = None,
    ) -> dict[str, Any]:
        """每个技能只解析一次，场上与所有场下目标共用。"""
        entry = timing.entry if timing else None
        ability = timing.ability if timing else {}
        active = bool(timing and timing.burst_active)
        side, elf_id = str(slot.get("side") or ""), str(slot.get("elf_id") or "")
        if not bonus or bonus.get("elf_id") != elf_id:
            bonus = {}
        specs = self._burst_effect_specs_for_actor(
            battle_id=battle.battle_id, actor_side=side, actor_elf_id=elf_id, skill=skill
        ) if active else []
        attack_up = 0
        if entry and entry.within() and (boost := entry_attack_bonus(ability.get("description"))):
            stat, percent = boost
            if (stat, skill.battle_category) in {
                ("physical_attack", "physical"), ("magic_attack", "magic")
            }:
                attack_up = percent
        # 旧库的引雷已由 ModifierResolver 读取，技能原文不能再加一次。
        rule = loads_json(skill.damage_rule_json, {})
        dynamic = rule.get("dynamic_power_rule") if isinstance(rule, dict) else None
        old_power = self._fixed_burst_power(dynamic)
        from app.services import threat_service, trait_profile_service

        profile_unknown = []
        for owner in active_states(self.db, battle).values():
            profile_unknown.extend(trait_profile_service.unknown_factors(
                self.db, owner, battle.turn_number,
                fields={"power", "energy", "hits", "physical_attack", "magic_attack",
                        "physical_defense", "magic_defense"},
            ))
        if actor := active_states(self.db, battle).get(side):
            if actor.elf_id == elf_id:
                profile_unknown.extend(threat_service.unknown_factors(
                    self.db, actor, battle.turn_number, field="attack", before=event,
                ))
        return {
            "profile_unknown": list(dict.fromkeys(profile_unknown)),
            **trait_service.previous_element_bonus(
                self.db, battle, ability.get("description") or "", skill,
            ),
            "flags": {
                "burst_active": bool(specs),
                "burst_triggered": bool(specs),
                "is_entry_turn": bool(entry and entry.within()),
            },
            "attack_up": attack_up,
            "power_add": sum(
                item["value"] for item in specs if item["field"] == "power"
                and not (old_power and item["source_kind"] == "skill")
            ),
            "energy_delta": sum(item["value"] for item in specs if item["field"] == "energy"),
            "use_count_delta": sum(item["value"] for item in specs if item["field"] == "use_count")
            + bonus.get("next_use_count", 0),
            "inheritance": self._burst_inheritance(
                battle.battle_id, side, elf_id, skill, active, battle.turn_number, specs, event,
                bonus=bonus,
            ),
        }

    @staticmethod
    def _fixed_burst_power(rule: object) -> bool:
        return (
            isinstance(rule, dict)
            and rule.get("condition") in {"burst_active", "burst_triggered"}
            and type(rule.get("power_add")) is int
        )

    @staticmethod
    def _dynamic_power_rule_for_skill(skill: SkillDefinition) -> dict[str, Any] | None:
        """返回动态威力接口，不为尚未确认的魔能爆公式填入伪数值。"""
        from app.services.live_rule_service import match

        if (group := match(skill)) and group[0] in {"condition_followup", "situation"}:
            return None
        rule = loads_json(skill.damage_rule_json, {})
        if tactical.cost_power(skill.raw_description or ""):
            return None
        candidate = rule.get("dynamic_power_rule") if isinstance(rule, dict) else None
        if isinstance(candidate, dict) and not BattleService._fixed_burst_power(candidate):
            return candidate
        if skill.skill_id == "rocom_skill_377fbddc9e":
            return {
                "type": "all_energy_spent",
                "status": "pending_manual_formula",
                "unknown_factors": [
                    "每点能量对应威力",
                    "能量扣除与威力读取的先后",
                    "外部能耗修正是否参与",
                ],
            }
        return None

    def _skill_power_modifier_from_effects(
        self,
        context: DamageFormulaContext,
        snapshot_payload: list[dict[str, Any]],
        slot_id: str,
    ) -> dict[str, Any]:
        """从快照状态解析技能威力、连击和费用修正。"""
        return self._skill_effect_modifiers_from_snapshot(context, snapshot_payload, slot_id)

    def _skill_effect_modifiers_for_event(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
        slot: BattleSkillSlot | None,
    ) -> dict[str, Any]:
        """技能扣能前按当前 active 状态解析费用修正。"""
        snapshot_payload = self._active_effect_snapshot_payload(event.battle_id)
        base_power = (
            slot.current_power
            if slot is not None and slot.current_power is not None
            else skill.base_power
        )
        context = DamageFormulaContext(
            battle_id=event.battle_id,
            attacker_side=str(event.actor_side or ""),
            attacker_elf_id=str(event.actor_elf_id or ""),
            defender_side=EffectOperationExecutor._opposite_side(event.actor_side),
            skill_id=skill.skill_id,
            skill_element_type=skill.element_type,
            skill_category=skill.battle_category,
            base_power=base_power,
            snapshot_payload=snapshot_payload,
        )
        payload = loads_json(event.payload_json, {})
        condition_flags = payload.get("condition_flags") if isinstance(payload, dict) else None
        if isinstance(condition_flags, dict):
            context.rule_resolution_details["condition_flags"] = {
                str(key): value is True
                for key, value in condition_flags.items()
            }
        return self._skill_effect_modifiers_from_snapshot(
            context,
            snapshot_payload,
            slot.slot_id if slot is not None else "",
        )

    def _trait_skill_cost_modifier(
        self, battle_id: str, side: str, elf_id: str, skill: SkillDefinition,
    ) -> dict[str, Any]:
        """解析持有者与当前对手在场特性带来的技能费用变化。"""
        owner = self.db.scalar(select(BattleElfState).where(
            BattleElfState.battle_id == battle_id,
            BattleElfState.side == side,
            BattleElfState.elf_id == elf_id,
            BattleElfState.deleted_at.is_(None),
        ))
        own_ability = current_ability(self.db, owner) if owner is not None else {}
        battle = self.db.get(Battle, battle_id)
        opposing_ability: dict = {}
        if battle is not None:
            active = active_states(self.db, battle).get("enemy" if side == "self" else "self")
            if active is not None:
                opposing_ability = current_ability(self.db, active)
        types = None
        if owner and battle and own_ability.get("description") in tactical.CARRY:
            types = formation_service.frozen_elements(self.db, owner, battle.turn_number)
        result = trait_service.skill_cost_modifier(own_ability, opposing_ability, skill, types)
        if owner and battle:
            from app.services import trait_profile_service

            result["items"].extend(dict(
                source="稀兽花宝", status="unknown", reason=reason, energy_cost_delta=0,
            ) for reason in trait_profile_service.unknown_factors(
                self.db, owner, battle.turn_number, fields={"energy"},
            ))
        return result

    def _trait_fixed_hit_count(self, battle_id: str) -> dict[str, Any]:
        """读取双方当前在场过滤特性，返回唯一固定连击数或显式冲突。"""
        battle = self.db.get(Battle, battle_id)
        if battle is None:
            return {"status": "unknown", "hit_count": None, "items": []}
        active = active_states(self.db, battle)
        abilities = [current_ability(self.db, state) for state in active.values()]
        return trait_service.fixed_hit_count(abilities)

    def _dedication_rules(
        self, context: DamageFormulaContext, snapshot_payload: list[dict[str, Any]],
    ) -> dict[str, dict[str, int]]:
        skill = self.db.get(SkillDefinition, context.skill_id) if context.skill_id else None
        if not skill or not affected_by_dedication(skill.raw_description):
            return {}
        team = snapshot_from_effects(snapshot_payload, owner_side=context.attacker_side)
        return DedicationBonus.from_snapshot(team).skill_modifiers() if team else {}

    def _skill_effect_modifiers_from_snapshot(
        self,
        context: DamageFormulaContext,
        snapshot_payload: list[dict[str, Any]],
        slot_id: str,
    ) -> dict[str, Any]:
        multiplier = Decimal("1")
        flat_power_bonus = Decimal("0")
        hit_count_delta = 0
        hit_count_multiplier = Decimal("1")
        use_count_delta = 0
        energy_cost_delta = 0
        items: list[dict[str, Any]] = []
        dedication_rules: dict[str, dict[str, int]] | None = None
        for item in snapshot_payload:
            if not isinstance(item, dict):
                continue
            definition = self.db.get(EffectDefinition, str(item.get("effect_id") or ""))
            if definition is None or definition.deleted_at is not None:
                continue
            if definition.category == "weather":
                continue
            remaining_uses = item.get("remaining_uses")
            if isinstance(remaining_uses, int | float) and int(remaining_uses) <= 0:
                continue
            if not self._skill_modifier_snapshot_item_applies(context, item, slot_id):
                continue
            # 奉献是队伍共享状态。只读取传入的快照，每类只计一次，不再叠旧 JSON。
            kind = DEDICATION_KIND_BY_EFFECT_ID.get(definition.effect_id)
            if kind:
                if item.get("owner_scope") != "side" or item.get("deleted_at"):
                    continue
                if item.get("is_active") in (False, 0) or self._snapshot_layers(item) <= 0:
                    continue
                if dedication_rules is None:
                    dedication_rules = self._dedication_rules(context, snapshot_payload)
                rule = dedication_rules.pop(kind, {})
                remaining_uses = None
            else:
                rule = loads_json(definition.skill_modifier_json, {})
            if not isinstance(rule, dict) or not rule:
                continue
            if not self._skill_modifier_rule_matches(context, rule):
                continue
            layers = self._snapshot_layers(item)
            item_power_add = Decimal("0")
            if rule.get("power_add") is not None:
                item_power_add += Decimal(str(rule["power_add"]))
            if rule.get("power_add_per_layer") is not None:
                item_power_add += Decimal(str(rule["power_add_per_layer"])) * layers
            flat_power_bonus += item_power_add

            item_hit_count_delta = 0
            if rule.get("hit_count_delta") is not None:
                item_hit_count_delta += int(rule["hit_count_delta"])
            if rule.get("hit_count_delta_per_layer") is not None:
                item_hit_count_delta += int(
                    Decimal(str(rule["hit_count_delta_per_layer"])) * layers
                )
            hit_count_delta += item_hit_count_delta

            item_hit_count_multiplier = Decimal("1")
            if rule.get("hit_count_multiplier") is not None:
                item_hit_count_multiplier *= Decimal(str(rule["hit_count_multiplier"]))
            if rule.get("hit_count_multiplier_add_per_layer") is not None:
                item_hit_count_multiplier *= (
                    Decimal("1")
                    + Decimal(str(rule["hit_count_multiplier_add_per_layer"])) * layers
                )
            if item_hit_count_multiplier < 0:
                item_hit_count_multiplier = Decimal("0")
            hit_count_multiplier *= item_hit_count_multiplier

            item_use_count_delta = 0
            if rule.get("use_count_delta") is not None:
                item_use_count_delta += int(rule["use_count_delta"])
            if rule.get("use_count_delta_per_layer") is not None:
                item_use_count_delta += int(
                    Decimal(str(rule["use_count_delta_per_layer"])) * layers
                )
            use_count_delta += item_use_count_delta

            item_energy_cost_delta = 0
            if rule.get("energy_cost_delta") is not None:
                item_energy_cost_delta += int(rule["energy_cost_delta"])
            if rule.get("energy_cost_delta_per_layer") is not None:
                item_energy_cost_delta += int(
                    Decimal(str(rule["energy_cost_delta_per_layer"])) * layers
                )
            energy_cost_delta += item_energy_cost_delta

            rule_multiplier = self._skill_modifier_multiplier(rule, layers)
            if (
                rule_multiplier is None
                and item_power_add == 0
                and item_hit_count_delta == 0
                and item_hit_count_multiplier == 1
                and item_use_count_delta == 0
                and item_energy_cost_delta == 0
                and not rule.get("ignore_resistance")
                and not rule.get("poison_on_attack")
            ):
                continue
            if rule_multiplier is not None:
                multiplier *= rule_multiplier
            items.append(
                {
                    "effect_id": definition.effect_id,
                    "effect_instance_id": item.get("instance_id"),
                    "effect_name": definition.effect_name,
                    "modifier_type": rule.get("modifier_type"),
                    "remaining_uses": remaining_uses,
                    "layers": str(layers),
                    "multiplier": str(rule_multiplier or Decimal("1")),
                    "power_add": str(item_power_add),
                    "hit_count_delta": item_hit_count_delta,
                    "hit_count_multiplier": str(item_hit_count_multiplier),
                    "use_count_delta": item_use_count_delta,
                    "energy_cost_delta": item_energy_cost_delta,
                    **({"ignore_resistance": True} if rule.get("ignore_resistance") else {}),
                    "requires_burst": rule.get("requires_burst") is True,
                }
            )
        return {
            "multiplier": multiplier,
            "flat_power_bonus": flat_power_bonus,
            "hit_count_delta": hit_count_delta,
            "hit_count_multiplier": hit_count_multiplier,
            "use_count_delta": use_count_delta,
            "energy_cost_delta": energy_cost_delta,
            "items": items,
        }

    def _active_effect_snapshot_payload(self, battle_id: str) -> list[dict[str, Any]]:
        """把当前 active 状态转成与快照相同的轻量结构。"""
        return [
            model_to_dict(item)
            for item in self.db.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == battle_id,
                    BattleEffectInstance.is_active.is_(True),
                    BattleEffectInstance.deleted_at.is_(None),
                )
            ).all()
        ]

    @staticmethod
    def _snapshot_layers(item: dict[str, Any]) -> Decimal:
        try:
            return Decimal(str(item.get("layers", 1)))
        except Exception:
            return Decimal("1")

    @staticmethod
    def _skill_modifier_snapshot_item_applies(
        context: DamageFormulaContext,
        item: dict[str, Any],
        slot_id: str,
    ) -> bool:
        owner_scope = item.get("owner_scope")
        owner_side = item.get("owner_side")
        owner_elf_id = item.get("owner_elf_id")
        if owner_scope == "field":
            return True
        if owner_scope == "side":
            return owner_side == context.attacker_side
        if owner_scope == "elf":
            return owner_side == context.attacker_side and (
                context.attacker_elf_id is None or owner_elf_id == context.attacker_elf_id
            )
        if owner_scope == "skill_slot":
            return item.get("owner_skill_slot_id") == slot_id
        return False

    @staticmethod
    def _skill_modifier_rule_matches(
        context: DamageFormulaContext,
        rule: dict[str, Any],
    ) -> bool:
        element_type = rule.get("element_type")
        if element_type is not None and not element_type_matches(
            element_type,
            context.skill_element_type,
        ):
            return False
        required_condition_flag = rule.get("required_condition_flag")
        if required_condition_flag is not None:
            condition_flags = context.rule_resolution_details.get("condition_flags", {})
            if not isinstance(condition_flags, dict) or condition_flags.get(
                str(required_condition_flag)
            ) is not True:
                return False
        if rule.get("requires_burst") is True:
            condition_flags = context.rule_resolution_details.get("condition_flags", {})
            if not isinstance(condition_flags, dict):
                return False
            if not (
                condition_flags.get("burst_triggered") is True
                or condition_flags.get("burst_active") is True
            ):
                return False
        skill_category = rule.get("skill_category")
        if skill_category is not None:
            if isinstance(skill_category, list):
                allowed_categories = {str(item) for item in skill_category}
            elif str(skill_category) in {"attack", "physical_or_magic"}:
                allowed_categories = {"physical", "magic"}
            else:
                allowed_categories = {str(skill_category)}
            if context.skill_category not in allowed_categories:
                return False
        return True

    @staticmethod
    def _skill_modifier_multiplier(
        rule: dict[str, Any],
        layers: Decimal | None = None,
    ) -> Decimal | None:
        """解析技能威力倍率，支持固定倍率和按层数叠加的百分比倍率。"""
        value = rule.get("value")
        if value is None:
            value = rule.get("power_multiplier")
        if value is None:
            value = rule.get("damage_multiplier")
        if value is None:
            value = rule.get("multiplier")
        per_layer_value = (
            rule.get("power_multiplier_add_per_layer")
            if rule.get("power_multiplier_add_per_layer") is not None
            else rule.get("multiplier_add_per_layer")
        )
        if per_layer_value is not None:
            layer_count = layers if layers is not None else Decimal("1")
            return Decimal("1") + Decimal(str(per_layer_value)) * layer_count
        if value is None:
            return None
        value_type = str(rule.get("value_type") or "")
        decimal_value = Decimal(str(value))
        if value_type in {"percent_add", "add_percent"}:
            return Decimal("1") + decimal_value
        return decimal_value

    def _active_charge_ready_instance(self, event: BattleEvent) -> BattleEffectInstance | None:
        return self._active_actor_effect_instance(event, "effect_charge_ready")

    def _active_next_charge_free_instance(self, event: BattleEvent) -> BattleEffectInstance | None:
        return self._active_actor_effect_instance(event, "effect_next_charge_free")

    def _active_actor_effect_instance(
        self,
        event: BattleEvent,
        effect_id: str,
    ) -> BattleEffectInstance | None:
        if event.actor_side is None or event.actor_elf_id is None:
            return None
        return self.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == event.battle_id,
                BattleEffectInstance.effect_id == effect_id,
                BattleEffectInstance.owner_scope == "elf",
                BattleEffectInstance.owner_side == event.actor_side,
                BattleEffectInstance.owner_elf_id == event.actor_elf_id,
                BattleEffectInstance.is_active.is_(True),
            )
        ).first()

    @staticmethod
    def _skill_requires_charge(skill: SkillDefinition) -> bool:
        from app.services.charge_service import requirement

        if requirement(skill) or s6.reviewed(skill) == "龙之传承":
            return True
        rule = loads_json(skill.damage_rule_json, {})
        if not isinstance(rule, dict):
            return False
        manual_review = rule.get("manual_review")
        hooks = manual_review.get("future_hooks") if isinstance(manual_review, dict) else None
        if not isinstance(hooks, list):
            return False
        charge_hook_types = {
            "charge_before_attack",
            "charge_turn_mechanic",
            "charge_then_apply_effects",
        }
        return any(
            isinstance(hook, dict) and hook.get("hook_type") in charge_hook_types
            for hook in hooks
        )

    def _effective_panel_stats_for_state(
        self,
        state: BattleElfState,
        estimate: EnemyPanelEstimate | None,
    ) -> tuple[PanelStats, str] | tuple[None, str]:
        state_panel = self._panel_stats_from_json(state.panel_stats_json)
        if state_panel is not None:
            return state_panel, "runtime_state"
        if state.side == Side.ENEMY.value and estimate is not None:
            estimated_panel = self._panel_stats_from_json(estimate.estimated_panel_json)
            if estimated_panel is not None:
                return estimated_panel, "enemy_estimated_panel"
            default_panel = self._panel_stats_from_json(estimate.default_panel_json)
            if default_panel is not None:
                return default_panel, "enemy_default_panel"
        return None, "missing"

    def _nature_for_state(
        self,
        state: BattleElfState,
        estimate: EnemyPanelEstimate | None,
    ) -> dict[str, str] | None:
        if state.nature_id:
            nature = self.db.get(NatureDefinition, state.nature_id)
            if nature is not None and nature.deleted_at is None:
                return {
                    "nature_id": nature.nature_id,
                    "nature_name": nature.nature_name,
                    "source": "runtime_state",
                }
        if state.side == Side.ENEMY.value and estimate is not None:
            config = loads_json(estimate.default_config_json, {})
            nature_id = config.get("nature_id") if isinstance(config, dict) else None
            nature = self.db.get(NatureDefinition, str(nature_id)) if nature_id else None
            if nature is not None and nature.deleted_at is None:
                return {
                    "nature_id": nature.nature_id,
                    "nature_name": nature.nature_name,
                    "source": "enemy_default_config",
                }

        if state.side == Side.SELF.value:
            build = self.db.scalars(
                select(PlayerElfBuild).where(
                    PlayerElfBuild.elf_id == state.elf_id,
                    PlayerElfBuild.final_stats_json == state.panel_stats_json,
                    PlayerElfBuild.deleted_at.is_(None),
                )
            ).first()
            if build is not None:
                nature = self.db.get(NatureDefinition, build.nature_id)
                if nature is not None and nature.deleted_at is None:
                    return {
                        "nature_id": nature.nature_id,
                        "nature_name": nature.nature_name,
                        "source": "matched_player_build",
                    }
        return None

    def _runtime_form_build_inputs(
        self,
        state: BattleElfState,
    ) -> tuple[NatureRule, IndividualTalentDistribution, str]:
        """读取形态切换时需要保留的性格与个体培养。"""
        nature_id = state.nature_id
        individual_payload = loads_json(state.individual_talent_distribution_json, None)
        source = "runtime_state"

        if not nature_id or not isinstance(individual_payload, dict):
            if state.side == Side.ENEMY.value:
                estimate = self.db.scalars(
                    select(EnemyPanelEstimate).where(
                        EnemyPanelEstimate.battle_id == state.battle_id,
                        EnemyPanelEstimate.elf_id == state.elf_id,
                        EnemyPanelEstimate.deleted_at.is_(None),
                    )
                ).first()
                config = loads_json(estimate.default_config_json, {}) if estimate else {}
                if isinstance(config, dict):
                    nature_id = nature_id or config.get("nature_id")
                    individual_payload = (
                        individual_payload
                        if isinstance(individual_payload, dict)
                        else config.get("individual_talent_distribution")
                    )
                    source = "enemy_default_config"
            elif state.side == Side.SELF.value:
                build = self.db.scalars(
                    select(PlayerElfBuild).where(
                        PlayerElfBuild.elf_id == state.elf_id,
                        PlayerElfBuild.deleted_at.is_(None),
                    )
                ).first()
                if build is not None:
                    nature_id = nature_id or build.nature_id
                    individual_payload = (
                        individual_payload
                        if isinstance(individual_payload, dict)
                        else loads_json(build.individual_talent_distribution_json, {})
                    )
                    source = "matched_player_build_fallback"

        if not nature_id or not isinstance(individual_payload, dict):
            raise ValueError("缺少性格或个体培养快照，无法在保留培养的前提下重算运行时形态")
        nature = self.db.get(NatureDefinition, str(nature_id))
        if nature is None or nature.deleted_at is not None:
            raise ValueError(f"性格不存在：{nature_id}")
        try:
            individual = IndividualTalentDistribution(**individual_payload)
        except ValueError as exc:
            raise ValueError("个体培养快照格式不正确，无法重算运行时形态") from exc
        state.nature_id = nature.nature_id
        state.individual_talent_distribution_json = dumps_json(individual)
        return self._nature_to_rule(nature), individual, source

    @staticmethod
    def _effective_elf_id_for_state(state: BattleElfState | None) -> str:
        if state is None:
            return ""
        return state.runtime_form_elf_id or state.elf_id

    @staticmethod
    def _panel_stats_from_json(raw_json: str | None) -> PanelStats | None:
        stats = loads_json(raw_json, {})
        if not isinstance(stats, dict):
            return None
        required = (
            "hp",
            "physical_attack",
            "physical_defense",
            "magic_attack",
            "magic_defense",
            "speed",
        )
        if any(stats.get(key) is None for key in required):
            return None
        try:
            return PanelStats(
                hp=int(stats["hp"]),
                physical_attack=int(stats["physical_attack"]),
                physical_defense=int(stats["physical_defense"]),
                magic_attack=int(stats["magic_attack"]),
                magic_defense=int(stats["magic_defense"]),
                speed=int(stats["speed"]),
            )
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _element_types_from_definition(definition: ElfDefinition | None) -> list[str]:
        if definition is None:
            return []
        value = loads_json(definition.element_types_json, [])
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if item is not None]

    @staticmethod
    def _elf_to_base_talent_block(elf: ElfDefinition) -> BaseTalentBlock:
        return BaseTalentBlock(
            hp=elf.base_hp_talent,
            physical_attack=elf.base_physical_attack_talent,
            physical_defense=elf.base_physical_defense_talent,
            magic_attack=elf.base_magic_attack_talent,
            magic_defense=elf.base_magic_defense_talent,
            speed=elf.base_speed_talent,
        )

    @staticmethod
    def _nature_to_rule(nature: NatureDefinition) -> NatureRule:
        return NatureRule(
            nature_id=nature.nature_id,
            positive_stat=StatKey(nature.positive_stat),
            negative_stat=StatKey(nature.negative_stat),
        )

    @staticmethod
    def _rule_detail_value(details: dict[str, Any], key: str) -> Any:
        value = details.get(key)
        if isinstance(value, dict):
            return value.get("value") or value.get("possible_multiplier")
        return None

    @staticmethod
    def _format_decimal(value: Decimal) -> str:
        normalized = value.quantize(Decimal("0.01")) if value != value.to_integral() else value
        return format(normalized.normalize(), "f")

    @staticmethod
    def _decimal_to_number(value: Decimal) -> int | float:
        if value == value.to_integral():
            return int(value)
        return float(value.quantize(Decimal("0.01")))

    def get_timeline(self, battle_id: str) -> list[BattleTimelineTurnOut]:
        """
        获取按回合聚合的战斗事件时间线。

        时间线以 battle_event 为主轴，并尝试挂载对应的子事件详情：
        - damage_event：伤害数值、连击信息、扣血百分比、公式上下文占位；
        - effect_change_event：状态施加、移除、切换清除或保留；
        - 其他事件：保留 payload_json 和通用字段，detail 为空。
        """
        self.require_battle(battle_id)
        events = list(
            self.db.scalars(
                select(BattleEvent)
                .where(BattleEvent.battle_id == battle_id, BattleEvent.is_voided.is_(False))
                .order_by(BattleEvent.turn_number, BattleEvent.action_order, BattleEvent.created_at)
            ).all()
        )
        invalid = EventDependencies.load(self.db, battle_id).invalid_ids()
        events = [event for event in events if event.event_id not in invalid]
        if not events:
            return []

        event_ids = [event.event_id for event in events]
        damage_by_event_id = {
            item.battle_event_id: item
            for item in self.db.scalars(
                select(DamageEvent).where(DamageEvent.battle_event_id.in_(event_ids))
            ).all()
        }
        effect_changes_by_event_id: dict[str, list[EffectChangeEvent]] = {}
        for item in self.db.scalars(
            select(EffectChangeEvent).where(EffectChangeEvent.battle_event_id.in_(event_ids))
        ).all():
            effect_changes_by_event_id.setdefault(item.battle_event_id, []).append(item)

        resource_by_event_id = {
            item.battle_event_id: item
            for item in self.db.scalars(
                select(ResourceChangeEvent).where(ResourceChangeEvent.battle_event_id.in_(event_ids))
            ).all()
        }

        grouped: dict[int, list[BattleTimelineEventOut]] = {}
        for event in events:
            detail_type: str | None = None
            detail: dict = {}
            if event.event_id in damage_by_event_id:
                detail_type = "damage"
                detail = model_to_dict(damage_by_event_id[event.event_id])
            elif event.event_id in effect_changes_by_event_id:
                detail_type = "effect_change"
                detail = {
                    "items": [
                        model_to_dict(item)
                        for item in effect_changes_by_event_id[event.event_id]
                    ]
                }
            elif event.event_id in resource_by_event_id:
                detail_type = "resource_change"
                detail = model_to_dict(resource_by_event_id[event.event_id])
            grouped.setdefault(event.turn_number, []).append(
                BattleTimelineEventOut(
                    event=event,
                    detail_type=detail_type,
                    detail=detail,
                )
            )

        return [
            BattleTimelineTurnOut(turn_number=turn_number, events=items)
            for turn_number, items in sorted(grouped.items(), key=lambda item: item[0])
        ]

    def create_event(self, battle_id: str, payload: BattleEventCreate) -> BattleEvent:
        """创建通用战斗事件。"""
        if payload.event_type == BattleEventType.LEVEL_CHANGE.value:
            raise ValueError("请通过等级接口调整本局等级")
        if payload.event_type == BattleEventType.SELF_BUILD_CHANGE.value:
            raise ValueError("请通过本局培养接口调整性格与资质")
        self.require_battle(battle_id)
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=payload.turn_number,
            action_order=payload.action_order,
            event_type=payload.event_type,
            actor_side=payload.actor_side,
            actor_elf_id=payload.actor_elf_id,
            target_side=payload.target_side,
            target_elf_id=payload.target_elf_id,
            skill_id=payload.skill_id,
            skill_confirmed=payload.skill_confirmed,
            snapshot_id=payload.snapshot_id,
            source=payload.source,
            recognition_confidence=payload.recognition_confidence,
            manual_override=payload.manual_override,
            corrected_event_id=payload.corrected_event_id,
            is_voided=payload.is_voided,
            payload_json=payload.payload_json,
            notes=payload.notes,
        )
        self.db.add(event)
        self.db.flush()
        effect_operation_results: list[dict] = []
        skill_runtime_result: dict | None = None
        event_payload = loads_json(event.payload_json, {})
        if not isinstance(event_payload, dict):
            event_payload = {"raw_payload": event.payload_json}
        event_payload.pop("mana_losses", None)
        event_payload.pop("entry_mana", None)
        event_payload.pop("entry_skill_elements", None)
        event_payload.pop("interrupt_cooldown", None)
        if event.event_type == BattleEventType.MANA_SET:
            battle = self.require_battle(battle_id)
            value = event_payload.get("mana")
            if (
                battle.phase != BattlePhase.BATTLE or battle.turn_number != event.turn_number
                or event.target_side not in ("self", "enemy") or type(value) is not int
                or not 0 <= value <= mana_service.MAX_MANA or event.is_voided
            ):
                raise ValueError("只能校正当前对战回合的己方或敌方魔力，范围为 0 到 4")
            event_payload = {"mana": value}
            event.manual_override = True
            event.notes = f"魔力校正为 {value} 点"
        event_payload.pop("resonance_used", None)
        event_payload.pop("leader_regression", None)
        if (event.skill_id or "").startswith(resonance_service.TEAM):
            event_payload.pop("skill_runtime", None)
            if event.event_type != BattleEventType.SKILL_USE.value:
                raise ValueError("普通愿力冲击请通过技能使用或伤害录入")
        event_payload.pop("completed_use", None)
        event_payload.pop("dedication_results", None)
        event_payload.pop("live_rule_results", None)
        event_payload.pop("dedication_drain_hit", None)
        event_payload.pop("rule_execution", None)
        event_payload.pop("self_leave_battlefield", None)
        event_payload.pop("mirror_power_results", None)
        event_payload.pop("slot_order_changes", None)
        event_payload.pop("effect_operation_results", None)
        event_payload.pop("post_damage_effect_operation_results", None)
        for key in ("level_changes", "wish_uses", "wish_sources"):
            event_payload.pop(key, None)
        event_payload.pop("entry_damage_bonus", None)
        event.payload_json = dumps_json(event_payload)
        if event.event_type == BattleEventType.EFFECT_TRIGGER and (
            event_payload.get("trigger_type") in ("step_choice", "threat_watch")
        ):
            raise ValueError("请通过对应的局内确认接口录入结果")
        if event.event_type == BattleEventType.SKILL_USE.value:
            event_payload = self._enrich_skill_event_condition_flags(event, event_payload)
            event.payload_json = dumps_json(event_payload)
            if event.skill_confirmed and event.skill_id:
                battle = self.db.get(Battle, battle_id)
                actor = active_states(self.db, battle).get(event.actor_side)
                skill = self.db.get(SkillDefinition, event.skill_id)
                if (actor and actor.elf_id == event.actor_elf_id and skill
                        and skill.battle_category in {"magic", "physical"}
                        and battle.turn_number == event.turn_number):
                    event_payload["entry_damage_bonus"] = self.entry_damage_bonus(
                        battle, actor, skill, event
                    )
                    if event_payload.get("hit_index") in (None, 1):
                        before = SnapshotService(self.db).create_effect_snapshot(
                            battle_id, event.turn_number, source_event_id=event.event_id,
                            commit=False,
                        )
                        event_payload["attack_snapshot_id"] = before.snapshot_id
            root = skill_segment_origin(self.db, event, event_payload)
            if root:
                prior = loads_json(root.payload_json, {})
                for key in ("entry_context", "entry_damage_bonus", "burst_eligibility"):
                    if key in prior:
                        event_payload[key] = prior[key]
                event_payload["condition_flags"] = {
                    **event_payload.get("condition_flags", {}),
                    **prior.get("condition_flags", {}),
                }
                event.payload_json = dumps_json(event_payload)
                first = prior.get("skill_runtime") or {}
                skill_runtime_result = {
                    key: first[key] for key in (
                        "slot_id", "skill_id", "status", "effective_use_count",
                        "effective_hit_count", "burst_modifier", "burst_inheritance",
                        "skill_modifier", "charge", "effective_energy_cost", "unit_energy_cost",
                        "dedication_bonus", "live_rule", "dragon_bite_before", "legacy_dragon_bite",
                        "previous_element_check", "multihit_operations", "s6_effects", "s6_uses",
                        "free_use_count",
                    ) if key in first
                }
                skill_runtime_result["continuation"] = True
                if live := first.get("live_rule"):
                    if event_payload.get("choices") and event_payload["choices"] != live["choices"]:
                        raise ValueError("同一行动不能更改首段已经确认的技能选择")
                    event_payload["choices"] = live["choices"]
                if first.get("rule_input"):
                    skill_runtime_result["rule_input"] = dict(
                        first["rule_input"], action_id=event.event_id
                    )
                self._finish_slot_hooks(event, skill_runtime_result)
            else:
                event.payload_json = dumps_json(event_payload)
                skill_runtime_result = self._process_skill_runtime(event)
            charge_phase = (
                skill_runtime_result.get("charge", {}).get("phase")
                if isinstance(skill_runtime_result, dict)
                and isinstance(skill_runtime_result.get("charge"), dict)
                else None
            )
            if event_payload.get("skill_completion") in {"unknown", "interrupted"} or (
                event_payload.get("charge_release_outcome") in {"interrupted", "defeated"}
            ):
                effect_operation_results.append({
                    "status": "skipped", "reason": "interrupted_before_skill_effects",
                })
            elif root:
                # 本段仅增加实测事实。技能使用操作、能耗和使用型印记均归首段。
                pass
            elif charge_phase in {"charge_started", "blocked_different_skill_charged"}:
                effect_operation_results.append(
                    {
                        "status": "skipped",
                        "reason": (
                            "charge_started_waiting_for_release"
                            if charge_phase == "charge_started"
                            else "different_charged_skill_waiting_for_manual_resolution"
                        ),
                        "operation": "skill_effect_operations",
                    }
                )
            else:
                if skill_runtime_result:
                    event_payload["skill_runtime"] = skill_runtime_result
                    event.payload_json = dumps_json(event_payload)
                handled = skill_runtime_result or {}
                if not any(handled.get(key) for key in (
                    "live_rule", "legacy_dragon_bite", "multihit_operations", "s6_effects",
                )):
                    effect_operation_results = EffectOperationExecutor(
                        self.db
                    ).execute_for_skill_event(event)
            if skill_runtime_result and event.skill_confirmed:
                self._record_dedication_hit(event, event_payload, skill_runtime_result, root)
            self.finish_skill_triggers(
                event, event_payload, skill_runtime_result, effect_operation_results
            )
        manual_operations = event_payload.get("manual_effect_operations")
        if isinstance(manual_operations, list):
            manual_results = EffectOperationExecutor(self.db).execute_operations_for_event(
                event,
                [item for item in manual_operations if isinstance(item, dict)],
            )
            effect_operation_results.extend(manual_results)
        if skill_runtime_result or effect_operation_results:
            latest_payload = loads_json(event.payload_json, {})
            if isinstance(latest_payload, dict):
                latest_payload.update(event_payload)
                event_payload = latest_payload
            if skill_runtime_result:
                event_payload["skill_runtime"] = skill_runtime_result
            event_payload["effect_operation_results"] = effect_operation_results
            event.payload_json = dumps_json(event_payload)
        # 泛用事件没有专用子表时仍创建快照，方便时间线解释和后续回放。
        if event.snapshot_id is None:
            snapshot = SnapshotService(self.db).create_effect_snapshot(
                battle_id,
                payload.turn_number,
                source_event_id=event.event_id,
                commit=False,
            )
            event.snapshot_id = snapshot.snapshot_id
        self.db.commit()
        self.db.refresh(event)
        return event

    def _record_dedication_hit(
        self, event: BattleEvent, payload: dict, runtime: dict, root: BattleEvent | None,
    ) -> None:
        """技能页已明确录入命中段伤害时结算一次，与后续伤害补录共享段号。"""
        rate = (runtime.get("dedication_bonus") or {}).get("lifesteal_percent") or 0
        skill_drain = (payload.get("entry_damage_bonus") or {}).get("skill_drain")
        damage = payload.get("hit_damage")
        if (not (rate or skill_drain) or type(damage) is not int or damage <= 0
                or payload.get("hit_result") != "connected" or not payload.get("hit_index")
                or payload.get("skill_completion") in ("interrupted", "unknown")
                or payload.get("charge_release_outcome") in ("interrupted", "defeated")
                or (runtime.get("charge") or {}).get("phase") in (
                    "charge_started", "blocked_different_skill_charged",
                )):
            return
        battle = self.require_battle(event.battle_id)
        actor = active_states(self.db, battle).get(event.actor_side)
        if (not actor or actor.elf_id != event.actor_elf_id
                or event.turn_number != battle.turn_number):
            return
        first = loads_json(root.payload_json, {}) if root else payload
        key = first.get("attack_snapshot_id")
        snapshot = self.db.get(BattleEffectSnapshot, key) if key else None
        if not snapshot or snapshot.source_event_id != (root or event).event_id:
            return
        frozen = first.get("entry_damage_bonus") or {}
        rewards = trait_service.drain(
            self.db, event, actor, damage, 1, snapshot=loads_json(snapshot.full_snapshot_json, []),
            rain_drain=frozen.get("rain_drain") is True, skill_drain=frozen.get("skill_drain", 0),
            dedication_drain=rate,
        )
        if rewards:
            payload.setdefault("trait_results", []).extend(rewards)
        payload["dedication_drain_hit"] = payload["hit_index"]

    def finish_skill_triggers(
        self, event: BattleEvent, payload: dict, runtime: dict | None, results: list[dict],
    ) -> None:
        """技能录入与独立伤害录入共用一次成功使用后的返场、特性和迸发历史。"""
        payload.pop("return_plan", None)
        payload.pop("completed_use", None)
        if not runtime or runtime.get("status") != "resolved" or not successful(
            event, payload, runtime
        ):
            return
        battle = self.db.get(Battle, event.battle_id)
        if not battle or battle.turn_number != event.turn_number:
            return
        actor = active_states(self.db, battle).get(event.actor_side)
        if not actor or actor.elf_id != event.actor_elf_id:
            return
        skill = self.db.get(SkillDefinition, event.skill_id)
        if runtime.get("unit_energy_cost") == 3:
            payload["wish_uses"] = runtime["effective_use_count"]
        payload["completed_use"] = dict(
            element=skill.element_type, count=runtime["effective_use_count"],
        )
        if (steps := runtime.get("s6_uses")) and steps[0]["source"] in s6.RESONANT:
            payload["completed_use"]["resonance_spent"] = sum(step["resonance"] for step in steps)
        from app.services.s6_defense_service import attack_effects

        results.extend(attack_effects(self, event, payload, runtime, skill, actor))
        live = runtime.get("live_rule")
        requests = live["operations"] if live and live["group"] != "dedication" else []
        for use_index in range(runtime["effective_use_count"]):
            # 先用本次释放前的印记，再发放本次新增的印记，额外使用可读到前一次新增层。
            layers = (runtime.get("dragon_bite_before", 0) if use_index == 0
                      else self._dragon_bite_layers(event))
            if layers and runtime.get("unit_energy_cost") == 3:
                results.extend(self._trigger_dragon_bite(event, layers))
            if frozen_effects := runtime.get("s6_effects"):
                results.extend(s6.execute(
                    EffectOperationExecutor(self.db), event, payload, frozen_effects[use_index],
                ))
            if operations := runtime.get("multihit_operations"):
                from app.services.live_rule_service import execute_with_immunity

                results.extend(execute_with_immunity(
                    EffectOperationExecutor(self.db), event, payload, operations,
                ))
            if runtime.get("legacy_dragon_bite"):
                results.extend(EffectOperationExecutor(self.db).execute_for_skill_event(event))
            if requests:
                from app.services.live_rule_service import execute_frozen

                rows = execute_frozen(EffectOperationExecutor(self.db), event, payload, live)
                payload.setdefault("live_rule_results", []).extend(rows)
                results.extend(rows)
        self._apply_mirror_power(event, actor, payload, runtime, results)
        slot_order_service.swap_after_use(self.db, event, actor, skill, runtime, payload)
        trait_service.interrupt_bonus(self.db, event, actor, payload, results)
        if cooldown := payload.get("interrupt_cooldown"):
            revealed = BattleEvent(
                battle_id=event.battle_id, actor_side=cooldown["side"],
                actor_elf_id=cooldown["elf_id"], skill_confirmed=True,
            )
            self._ensure_runtime_skill_slot(
                revealed, self.db.get(SkillDefinition, cooldown["skill_id"]),
            )
        if plan := plan_return(self.db, event, skill, payload):
            payload["return_plan"] = plan
        results.extend(self._apply_burst_cost_to_opponent(event, runtime))
        effects = self._burst_effects_from_results(event, runtime, results)
        if self._event_condition_flag(event, "burst_active") and effects:
            payload["condition_flags"]["burst_triggered"] = True
            burst_event = self._create_burst_trigger_event(event, effects, actor)
            payload["burst_trigger_event_id"] = burst_event.event_id
            payload["burst_effects"] = effects
        flags = payload.get("condition_flags") or {}
        text = (skill.raw_description or "").strip()
        from app.services.dedication_service import complete_dedication

        results.extend(complete_dedication(self.db, event, payload, runtime, text))
        if not live and (op := completed_operation(text, flags)):
            if op.get("status") == "unknown":
                results.append(op)
            elif not any(row.get("operation") == op["op_type"] for row in results):
                rows = EffectOperationExecutor(self.db).execute_operations_for_event(event, [op])
                results.extend(rows)
                if op["op_type"] == "self_leave_battlefield" and rows[0]["status"] == "executed":
                    payload["self_leave_battlefield"] = loads_json(event.payload_json, {})[
                        "self_leave_battlefield"
                    ]
        for _ in range(runtime["effective_use_count"]):
            if reward := cute_power_reward(text):
                results.extend(apply_cute_growth(
                    EffectOperationExecutor(self.db), event, reward,
                ))
            if not live:
                results.extend(group_skill_service.complete(
                    EffectOperationExecutor(self.db), event, text, payload,
                ))
        if text == tactical.MIST:
            target = active_states(self.db,battle).get("enemy" if actor.side=="self" else "self")
            costs = self._confirmed_costs(battle,target)
            if costs is None:
                results.append(dict(status="unknown",reason="目标四槽单次费用未确认"))
            else:
                payload["target_skill_costs"] = costs
                amount = sum(costs) // 2
                if amount:
                    for _ in range(runtime["effective_use_count"]):
                        results.extend(EffectOperationExecutor(self.db).execute_operations_for_event(
                            event,[dict(op_type="resource_change",target="actor_side",
                                        resource_type="energy",change_type="gain",value=amount)],
                        ))
        if live and runtime.get("previous_element_check"):
            payload["previous_element_check"] = runtime["previous_element_check"]
        if not live and (required := tactical.HISTORY.get(text)):
            history = trait_service.previous_use(self.db, battle, required)
            payload["previous_element_check"] = {"element": required, **history}
            if history.get("trait_unknown"):
                results.append(dict(status="unknown", reason=history["trait_unknown"][0]))
            ops = tactical.history_operations(required, bool(history.get("previous_use_event_id")))
            for _ in range(runtime["effective_use_count"]):
                if ops:
                    results.extend(EffectOperationExecutor(self.db).execute_operations_for_event(
                        event, ops,
                    ))
        if not live and text == ELECTRIFY:
            for _ in range(runtime["effective_use_count"]):
                results.extend(EffectOperationExecutor(self.db).execute_operations_for_event(
                    event, [dict(op_type="apply_effect", effect_id=INDUCTION,
                                 target="enemy_side", layers=1)],
                ))
        for index in range(runtime["effective_use_count"]):
            changes = trait_service.trigger(
                self.db, event, actor, "after_use", element=skill.element_type,
                category=skill.battle_category,
                unit_cost=runtime.get("unit_energy_cost"),
                response=index == 0 and any(
                    flags.get(f"response_{kind}_success") is True
                    for kind in ("attack", "defense", "status")
                ),
                defeated_opponent=index == 0 and flags.get("post_damage_defeat_condition") is True,
            )
            if not changes:
                break
            payload.setdefault("trait_results", []).extend(changes)
        from app.services import s6_morph_service, threat_service

        if s6.reviewed(skill) == "风隐":
            for state in active_states(self.db, battle).values():
                entry = resolve_entry(self.db, state, battle.turn_number)
                locked = self._switch_rule_conflicts(
                    battle_id=event.battle_id, side=state.side, leaving_elf_id=state.elf_id,
                )
                status = ("unknown" if not entry else "protected" if locked or entry.within()
                          else "ready_for_resolution")
                results.append(dict(operation="wind_exit", status=status,
                                    side=state.side, elf_id=state.elf_id))
        results.extend(s6_morph_service.complete(self, event, actor, skill, runtime, payload))
        threat_service.action_finished(self.db, event, actor, payload)

    def _enrich_skill_event_condition_flags(
        self,
        event: BattleEvent,
        event_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """补齐技能事件可由当前战斗状态安全判断的条件旗标。"""
        from app.services.live_rule_service import match

        skill = self.db.get(SkillDefinition, event.skill_id) if event.skill_id else None
        condition_flags = event_payload.get("condition_flags")
        if not isinstance(condition_flags, dict):
            condition_flags = {}
        elif skill and (match(skill) or s6.reviewed(skill)):
            # 正式分组保留未知应对，避免提前判负而无法补录。未切换技能保留旧对照语义。
            condition_flags = {
                str(key): value for key, value in condition_flags.items() if type(value) is bool
            }
        else:
            condition_flags = {str(key): value is True for key, value in condition_flags.items()}
        burst_window = self._burst_window_context(
            battle_id=event.battle_id,
            actor_side=str(event.actor_side or ""),
            actor_elf_id=str(event.actor_elf_id or ""),
            turn_number=event.turn_number,
            action_order=event.action_order,
            created=event.created_at,
        ) if event.actor_side and event.actor_elf_id else {"active": False}
        burst_eligible = bool(
            skill is not None
            and burst_window.get("active") is True
            and (s6.reviewed(skill) == "感应起电" or self._burst_effect_specs_for_actor(
                battle_id=event.battle_id,
                actor_side=event.actor_side,
                actor_elf_id=event.actor_elf_id,
                skill=skill,
            ))
        )
        event_payload.pop("return_plan", None)
        event_payload.pop("burst_eligibility", None)
        event_payload.pop("entry_context", None)
        event_payload.pop("attack_snapshot_id", None)
        event_payload.pop("skill_runtime", None)
        event_payload.pop("burst_trigger_event_id", None)
        event_payload.pop("burst_effects", None)
        if burst_window.get("known"):
            event_payload["entry_context"] = {
                key: burst_window[key]
                for key in ("entry_turn", "entry_event_id", "entry_reason", "elapsed_turns")
            }
        condition_flags["is_entry_turn"] = burst_window.get("is_entry_turn") is True
        condition_flags["burst_active"] = burst_eligible
        condition_flags["burst_triggered"] = False
        if burst_eligible:
            event_payload["burst_eligibility"] = {
                **event_payload["entry_context"],
                "status": "eligible",
                "reason": burst_window["reason"],
                "duration_turns": burst_window["duration_turns"],
                "extended_by": burst_window["extended_by"],
            }
        if condition_flags:
            event_payload["condition_flags"] = condition_flags
        return event_payload

    def _burst_effect_specs_for_actor(
        self,
        *,
        battle_id: str,
        actor_side: str | None,
        actor_elf_id: str | None,
        skill: SkillDefinition,
    ) -> list[dict[str, Any]]:
        """把技能原文和当前精灵特性中的明确迸发效果转成稳定效果键。"""
        if not actor_side or not actor_elf_id:
            return []
        specs: list[dict[str, Any]] = []
        active_modifiers = self.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == battle_id,
                BattleEffectInstance.owner_side == actor_side,
                BattleEffectInstance.is_active.is_(True),
                BattleEffectInstance.deleted_at.is_(None),
            )
        ).all()
        for instance in active_modifiers:
            if instance.remaining_uses is not None and instance.remaining_uses <= 0:
                continue
            if instance.owner_scope not in {"elf", "side"}:
                continue
            if instance.owner_scope == "elf" and instance.owner_elf_id != actor_elf_id:
                continue
            definition = self.db.get(EffectDefinition, instance.effect_id)
            if not definition or definition.deleted_at:
                continue
            modifier = loads_json(definition.skill_modifier_json, {})
            if not isinstance(modifier, dict) or modifier.get("requires_burst") is not True:
                continue
            category = modifier.get("skill_category")
            if isinstance(category, list):
                if skill.battle_category not in category:
                    continue
            elif category in ("physical_or_magic", "attack"):
                if skill.battle_category not in {"physical", "magic"}:
                    continue
            elif category and category != skill.battle_category:
                continue
            if modifier.get("element_type") and not element_type_matches(
                modifier["element_type"], skill.element_type
            ):
                continue
            specs.append(
                {
                    "effect_key": (
                        f"effect:{definition.effect_id}:"
                        f"{modifier.get('modifier_type') or 'burst'}"
                    ),
                    "source_kind": "effect",
                    "source_id": definition.effect_id,
                    "modifier_type": modifier.get("modifier_type") or "burst_effect_modifier",
                    "field": "effect_modifier",
                    "value": int(instance.layers or 1),
                    "power_add": modifier.get("power_add"),
                    "power_add_per_layer": modifier.get("power_add_per_layer"),
                    "energy_cost_delta": modifier.get("energy_cost_delta"),
                    "use_count_delta": modifier.get("use_count_delta"),
                }
            )
        from app.services.live_rule_service import burst_description

        description = burst_description(skill)
        if not description:
            damage_rule = loads_json(skill.damage_rule_json, {})
            description = str(damage_rule.get("raw_description") or "") if isinstance(
                damage_rule, dict
            ) else ""
        rule = loads_json(skill.damage_rule_json, {})
        if (isinstance(rule, dict) and isinstance(rule.get("burst_inheritance_rule"), dict)) or (
            skill.skill_id == "rocom_skill_a6bfdb6f16"
        ):
            specs.append({
                "effect_key": f"skill:{skill.skill_id}:inherit_all_burst",
                "source_kind": "skill", "source_id": skill.skill_id,
                "modifier_type": "burst_inheritance", "field": "inherit_all",
                "value": 1, "status": "history_inheritance",
            })
        burst_clause = re.search(r"迸发：([^。]+)", description)
        if burst_clause:
            clause = burst_clause.group(1)
            for pattern, field, _sign in (
                (r"本次技能威力([+-])(\d+)", "power", "add"),
                (r"本技能能耗([+-])(\d+)", "energy", "add"),
                (r"本技能使用次数([+-])(\d+)", "use_count", "add"),
            ):
                match = re.fullmatch(pattern, clause)
                if match:
                    amount = int(match.group(2)) * (-1 if match.group(1) == "-" else 1)
                    specs.append(
                        {
                            "effect_key": f"skill:{skill.skill_id}:{field}:{amount}",
                            "source_kind": "skill",
                            "source_id": skill.skill_id,
                            "modifier_type": f"burst_{field}",
                            "field": field,
                            "value": amount,
                            "status": "implemented_for_current_skill",
                        }
                    )

        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_id,
                BattleElfState.side == actor_side,
                BattleElfState.elf_id == actor_elf_id,
            )
        ).first()
        if state is None:
            return specs
        ability = current_ability(self.db, state)
        ability_name = str(ability.get("name") or "") if isinstance(ability, dict) else ""
        ability_description = (
            str(ability.get("description") or "") if isinstance(ability, dict) else ""
        )
        if not ability_description:
            return specs
        ability_matchers = (
            (r"(?:携带的)?攻击技能获得迸发：威力\+(\d+)", "power", None),
            (r"攻击技能获得迸发：敌方获得全技能能耗\+(\d+)", "opponent_energy_cost", None),
            (r"携带的电系技能获得迸发：能耗-(\d+)", "energy", "electric"),
        )
        for pattern, field, required_element in ability_matchers:
            match = re.search(pattern, ability_description)
            if not match:
                continue
            if not required_element and skill.battle_category not in {"physical", "magic"}:
                continue
            if required_element and not element_type_matches(required_element, skill.element_type):
                continue
            amount = int(match.group(1))
            value = -amount if field == "energy" else amount
            specs.append(
                {
                    "effect_key": f"trait:{ability_name}:{field}:{value}",
                    "source_kind": "trait",
                    "source_id": ability_name,
                    "modifier_type": f"burst_{field}",
                    "field": field,
                    "value": value,
                    "status": "implemented_for_current_skill",
                }
            )
        return list({item["effect_key"]: item for item in specs}.values())



    def _burst_window_context(
        self,
        *,
        battle_id: str,
        actor_side: str,
        actor_elf_id: str,
        turn_number: int,
        action_order: int | None = None,
        created: datetime | None = None,
    ) -> dict[str, Any]:
        """技能录入只采集当前回合，旧事件重演不使用当前场上的特性。"""
        battle = self.db.get(Battle, battle_id)
        inactive = {"known": False, "active": False, "duration_turns": 1}
        if not battle or turn_number != battle.turn_number:
            return inactive
        state = self.db.scalar(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_id,
                BattleElfState.side == actor_side,
                BattleElfState.elf_id == actor_elf_id,
                BattleElfState.deleted_at.is_(None),
            )
        )
        if not state:
            return inactive
        timing = entry_timing(self.db, state, turn_number, order=action_order, created=created)
        if not timing:
            return inactive
        return {
            "known": True,
            **timing.entry.model_dump(),
            "is_entry_turn": timing.entry.within(),
            "active": timing.burst_active,
            "duration_turns": timing.burst_turns,
            "reason": "continuous_burden" if timing.extensions else "entry_turn",
            "extended_by": list(timing.extensions),
        }

    @staticmethod
    def _event_condition_flag(event: BattleEvent, key: str) -> bool:
        payload = loads_json(event.payload_json, {})
        if not isinstance(payload, dict):
            return False
        flags = payload.get("condition_flags")
        return isinstance(flags, dict) and flags.get(key) is True

    def _burst_source_name(self, item: dict) -> str | None:
        if item.get("source_kind") == "trait":
            return item["source_id"]
        if item.get("source_kind") == "skill":
            skill = self.db.get(SkillDefinition, item["source_id"])
            return skill.skill_name if skill else None
        return item.get("effect_name")

    def _burst_effects_from_results(
        self,
        event: BattleEvent,
        skill_runtime_result: dict | None,
        effect_operation_results: list[dict],
    ) -> list[dict]:
        """提取本次迸发实际带来的具体附加效果。"""
        burst_effects: list[dict] = []
        if isinstance(skill_runtime_result, dict):
            for item in skill_runtime_result.get("skill_modifier", []):
                if not isinstance(item, dict):
                    continue
                modifier_type = str(item.get("modifier_type") or "")
                if modifier_type in {"burst_history_inheritance", "burst_inheritance"}:
                    continue
                if item.get("requires_burst") is True or "burst" in modifier_type:
                    burst_effects.append(
                        {
                            "effect_id": item.get("effect_id"),
                            "effect_name": item.get("effect_name"),
                            "modifier_type": modifier_type,
                            "label": self._burst_source_name(item),
                            "source_kind": item.get("source_kind"),
                            "source_id": item.get("source_id"),
                            "field": item.get("field"),
                            "value": item.get("value"),
                            "opponent_cost": item.get("value")
                            if modifier_type == "burst_opponent_energy_cost" else None,
                            "layers": item.get("layers"),
                            "multiplier": item.get("multiplier"),
                            "power_add": item.get("power_add"),
                            "energy_cost_delta": item.get("energy_cost_delta"),
                            "use_count_delta": item.get("use_count_delta"),
                            "effect_key": item.get("effect_key") or (
                                f"effect:{item.get('effect_id')}:{modifier_type}"
                                if item.get("effect_id")
                                else None
                            ),
                            "source": "skill_modifier",
                        }
                    )
        # 只记录行动前已解析的修正，不能将行动后才获得的印记倒算为本招效果。
        for item in effect_operation_results:
            if not isinstance(item, dict):
                continue
            if item.get("status") != "executed":
                continue
            if item.get("condition") not in {"burst_active", "burst_triggered"}:
                continue
            burst_effects.append(
                {
                    "effect_id": item.get("effect_id"),
                    "effect_name": item.get("effect_name"),
                    "operation": item.get("operation"),
                    "layers_after": item.get("layers_after"),
                    "effect_key": item.get("effect_key"),
                    "source": "effect_operation",
                }
            )
        return self._dedupe_burst_effects(burst_effects)

    def _create_burst_trigger_event(
        self,
        source_event: BattleEvent,
        burst_effects: list[dict],
        actor: BattleElfState,
    ) -> BattleEvent:
        """记录一次已发生的迸发及其具体附加效果。"""
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=source_event.battle_id,
            turn_number=source_event.turn_number,
            action_order=source_event.action_order,
            event_type=BattleEventType.EFFECT_TRIGGER.value,
            actor_side=source_event.actor_side,
            actor_elf_id=source_event.actor_elf_id,
            target_side=source_event.target_side,
            target_elf_id=source_event.target_elf_id,
            skill_id=source_event.skill_id,
            skill_confirmed=source_event.skill_confirmed,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "trigger_type": "burst",
                    "source_event_id": source_event.event_id,
                    "source_skill_id": source_event.skill_id,
                    "source_actor_id": actor.state_id,
                    "source_form_id": actor.leader_form_id or actor.runtime_form_elf_id
                    or actor.elf_id,
                    "burst_effects": burst_effects,
                }
            ),
            notes="迸发触发记录",
        )
        self.db.add(event)
        self.db.flush()
        return event

    def _process_skill_runtime(self, event: BattleEvent) -> dict | None:
        """处理技能槽运行时状态：扣能、回显当前槽值，并保留未来钩子入口。"""
        if event.skill_id is None or event.actor_side is None or event.actor_elf_id is None:
            return None
        skill = self.db.get(SkillDefinition, event.skill_id)
        if skill is None or skill.deleted_at is not None:
            return {"status": "skill_definition_missing", "skill_id": event.skill_id}
        battle = self.require_battle(event.battle_id)
        if skill.skill_id.startswith((resonance_service.TEAM, resonance_service.SLOT)):
            resonance_service.check_wish(self.db, battle, event)
            category = (loads_json(event.payload_json, {}).get("entry_damage_bonus") or {}).get(
                "wish_category"
            )
            if category:
                skill = SkillDefinition(**{**model_to_dict(skill), "skill_category": category})
        if event.actor_side in ("self", "enemy"):
            resonance_service.check_action(self.db, battle, event)
        slot, slot_created = self._ensure_runtime_skill_slot(event, skill)
        from app.services.live_rule_service import match

        group = match(skill)
        situational = group and group[0] == "situation"
        rule_input = (
            freeze_skill_input(self.db, event, slot.slot_id)
            if slot and (event.event_type == BattleEventType.SKILL_USE.value or situational)
            else None
        )
        situation = situation_service.evaluate(group, rule_input or {}) if situational else None
        # 自动补槽按发现顺序排列，不能据此推断敌方或临时技能在游戏中的真实位置。
        position = (slot.slot_index + 1 if slot and not slot_created and slot.manual_override
                    and event.actor_side == "self" and 0 <= slot.slot_index < 4 else 0)
        if rule_input and "unavailable" not in rule_input:
            rule_input["used_slot_position"] = position
        static_energy_cost = max(skill.base_energy_cost or 0, 0)
        base_runtime_energy_cost = (
            max(slot.current_energy_cost, 0)
            if slot is not None and slot.current_energy_cost is not None
            else static_energy_cost
        )
        energy_modifier = self._skill_effect_modifiers_for_event(event, skill, slot)
        trait_cost_modifier = self._trait_skill_cost_modifier(
            event.battle_id, str(event.actor_side), str(event.actor_elf_id), skill,
        )
        dynamic_energy_modifier = self._skill_dynamic_energy_cost_modifier(event, skill, situation)
        dynamic_use_count_modifier = self._skill_dynamic_use_count_modifier(event, skill)
        burst_modifier = self._burst_modifier_for_event(event, skill)
        bonus = return_bonuses(self.db, battle, event).get(event.actor_side, {})
        if bonus.get("elf_id") != event.actor_elf_id:
            bonus = {}
        extra_uses = bonus.get("next_use_count", 0)
        burst_inheritance = self._burst_inheritance(
            event.battle_id, event.actor_side, event.actor_elf_id, skill,
            self._event_condition_flag(event, "burst_active"), event.turn_number,
            burst_modifier["effects"], event, bonus=bonus,
        )
        if (s6.reviewed(skill) in {"高能脉冲", "虫鸣"}
                and (loads_json(event.payload_json, {}) or {}).get("combo_count_source")
                == "auto_effect_prefill"):
            # 界面只预填第一发；过载的后续发必须按各次剩余共鸣重算。
            without_prefill = loads_json(event.payload_json, {})
            without_prefill.pop("hit_count", None)
            hit_rule_result = self._resolve_skill_hit_count_for_event(
                event, situation, payload=without_prefill,
            )
        else:
            hit_rule_result = self._resolve_skill_hit_count_for_event(event, situation)
        combined_energy_cost_delta = (
            int(energy_modifier["energy_cost_delta"])
            + int(trait_cost_modifier["energy_cost_delta"])
            + int(dynamic_energy_modifier["energy_cost_delta"])
            + int(burst_modifier["energy_cost_delta"])
            + int(burst_inheritance["energy_cost_delta"])
        )
        combined_modifier_items = [
            *energy_modifier["items"],
            *trait_cost_modifier["items"],
            *dynamic_energy_modifier["items"],
            *dynamic_use_count_modifier["items"],
            *burst_modifier["items"],
            *burst_inheritance["items"],
        ]
        effective_use_count = max(
            1
            + int(energy_modifier.get("use_count_delta") or 0)
            + int(dynamic_use_count_modifier.get("use_count_delta") or 0)
            + int(burst_modifier.get("use_count_delta") or 0)
            + int(burst_inheritance.get("use_count_delta") or 0)
            + extra_uses,
            1,
        )
        special = s6.reviewed(skill)
        paid_uses = effective_use_count
        if special == "占星术" and (not slot or slot.current_energy_cost is None):
            unknown_cost = dict(status="unknown", reason="请填写占星术本次实际能耗")
            dynamic_energy_modifier["items"].append(unknown_cost)
            combined_modifier_items.append(unknown_cost)
        if special == "玫瑰斩" and self._event_condition_flag(event, "response_status_success"):
            effective_use_count *= 2
        steps = s6.steps(
            self.db, battle, event, special, effective_use_count,
        ) if special in s6.POWER and event.skill_confirmed else []
        if special == "玫瑰斩" and effective_use_count > 1:
            steps = [dict(
                use_index=i + 1, source=special, conditions={}, unknown=[], resonance=False,
                hit_delta=0, current_attack=None,
                free=paid_uses < effective_use_count and i % 2 == 1,
            ) for i in range(effective_use_count)]
        hit_count_modifier_delta = 0
        hit_count_modifier_multiplier = Decimal("1")
        if hit_rule_result["source"] not in {"manual_payload", "auto_effect_prefill"}:
            hit_count_modifier_delta = int(energy_modifier.get("hit_count_delta") or 0)
            bonus_data = loads_json(event.payload_json, {}).get("entry_damage_bonus") or {}
            hit_count_modifier_delta += bonus_data.get("trait_hits", 0)
            hit_count_modifier_multiplier = Decimal(
                str(energy_modifier.get("hit_count_multiplier") or "1")
            )
        effective_hit_count = max(
            int(
                (Decimal(str(int(hit_rule_result["hit_count"]) + hit_count_modifier_delta)))
                * hit_count_modifier_multiplier
            ),
            1,
        )
        trait_fixed_hit_count = self._trait_fixed_hit_count(event.battle_id)
        if trait_fixed_hit_count["status"] == "resolved":
            effective_hit_count = int(trait_fixed_hit_count["hit_count"])
        if steps:
            for step in steps:
                if special == "虫鸣" and (hit_rule_result["source"] == "manual_payload"
                                      or trait_fixed_hit_count["status"] == "resolved"):
                    step["unknown"] = []
                hits = effective_hit_count
                if (step["hit_delta"] and trait_fixed_hit_count["status"] != "resolved"
                        and hit_rule_result["source"] not in {
                            "manual_payload", "auto_effect_prefill",
                        }):
                    hits = max(1, int((hit_rule_result["hit_count"] + hit_count_modifier_delta
                                       + step["hit_delta"]) * hit_count_modifier_multiplier))
                step["hits"] = hits
            effective_hit_count = steps[0]["hits"]
        from app.services import charge_service

        charge_state = charge_service.resolve(
            self.db, event, skill, self._skill_requires_charge(skill),
            self._active_charge_ready_instance(event),
            self._active_next_charge_free_instance(event),
        )
        if charge_state["phase"] == "charge_source_unknown":
            return dict(status="unknown", charge=charge_state, skill_id=skill.skill_id,
                        slot_id=slot.slot_id if slot else None, slot_created=slot_created)
        if rule_input and "unavailable" not in rule_input and charge_state.get("facts"):
            rule_input["rule_facts"] = charge_state["facts"]
        fixed_situation_cost = dynamic_energy_modifier.get("fixed_cost")
        unit_cost = max(
            int(fixed_situation_cost)
            if fixed_situation_cost is not None
            else int(base_runtime_energy_cost + combined_energy_cost_delta),
            0,
        )
        cost_unknown = any(i.get("status") == "unknown"
                           for i in trait_cost_modifier["items"] + dynamic_energy_modifier["items"])
        if rule_input and rule_input.get("conditions") is not None and not cost_unknown:
            rule_input["conditions"]["unit_energy_cost"] = unit_cost
        effective_energy_cost = unit_cost * paid_uses
        if charge_state["phase"] in {
            "charge_released",
            "blocked_different_skill_charged",
        }:
            effective_energy_cost = 0
        summary: dict = {
            "status": "resolved",
            "skill_id": skill.skill_id,
            "slot_id": slot.slot_id if slot is not None else None,
            "slot_created": slot_created,
            "rule_input": rule_input,
            "static_energy_cost": static_energy_cost,
            "base_runtime_energy_cost": base_runtime_energy_cost,
            "unit_energy_cost": unit_cost,
            "effective_energy_cost": effective_energy_cost,
            "effective_use_count": effective_use_count,
            "energy_cost_modifier": combined_modifier_items,
            "skill_modifier": combined_modifier_items,
            "burst_inheritance": burst_inheritance,
            "burst_modifier": burst_modifier,
            "return_use_count": extra_uses,
            "current_power": slot.current_power if slot is not None else None,
            "cooldown_remaining": slot.cooldown_remaining if slot is not None else None,
            "base_hit_count": hit_rule_result["hit_count"],
            "effective_hit_count": effective_hit_count,
            "trait_fixed_hit_count": trait_fixed_hit_count,
            "hit_count_source": hit_rule_result["source"],
            "hit_count_modifier_delta": hit_count_modifier_delta,
            "hit_count_modifier_multiplier": str(hit_count_modifier_multiplier),
            "hit_rule": hit_rule_result.get("hit_rule"),
        }
        if paid_uses != effective_use_count:
            summary["free_use_count"] = effective_use_count - paid_uses
        if steps:
            summary["s6_uses"] = steps
        if event.skill_confirmed and slot:
            if effects := s6.freeze_effects(
                self.db, battle, event, skill, None if cost_unknown else unit_cost,
                effective_use_count,
            ):
                if special == "万毒鸩羽":
                    from app.services.s6_defense_service import venom

                    levels = venom(self, event, skill, slot, energy_modifier)
                    for record in effects:
                        record.update(levels)
                summary["s6_effects"] = effects
            from app.services.live_rule_service import freeze_group, multihit_operations

            if situation:
                summary["live_rule"] = situation
            elif group := charge_service.prepared_group(self.db, event, charge_state) or group:
                opponent = active_states(self.db, battle).get(
                    "enemy" if event.actor_side == "self" else "self"
                )
                if (group[0] in (
                    "ailment", "condition", "history", "switch_reaction", "condition_followup",
                )
                        and rule_input is None):
                    # 直接录伤害没有 skill_use 事件，也要在扣能、加层前取一次状态。
                    rule_input = freeze_skill_input(self.db, event, slot.slot_id)
                    if rule_input.get("conditions") is not None and not cost_unknown:
                        rule_input["conditions"]["unit_energy_cost"] = unit_cost
                    summary["rule_input"] = rule_input
                if group[0] == "history" and (rule_input or {}).get("conditions"):
                    required = tactical.HISTORY[skill.raw_description.strip()]
                    history = trait_service.previous_use(self.db, battle, required)
                    summary["previous_element_check"] = {"element": required, **history}
                    # 已知出招已满足条件时，另一方未录入的行动不影响肯定结论。
                    if (history.get("previous_use_event_id")
                            and rule_input["conditions"].get("previous_elements") is None):
                        from app.core.element_aliases import canonical_element_type

                        rule_input["conditions"]["previous_elements"] = [
                            canonical_element_type(required),
                        ]
                if group[0] == "switch_reaction" and (rule_input or {}).get("conditions"):
                    from app.calculation.switch_events import opponent_switched

                    rule_input["conditions"]["opponent_switched"] = opponent_switched(
                        self.db, event,
                    )
                followup = None
                if group[0] == "condition_followup":
                    from app.services.live_rule_service import followup_facts

                    facts = (rule_input or {}).get("conditions") or {}
                    followup = followup_facts(
                        self.db, event.battle_id, event.turn_number, event.actor_side,
                        event.actor_elf_id, group[2], facts.get("actor_energy"),
                        None if cost_unknown or (
                            skill.base_energy_cost is None and slot.current_energy_cost is None
                        ) else unit_cost, effective_use_count,
                    )
                    facts.update(followup[0])
                summary["live_rule"] = freeze_group(
                    event, group, slot, position, opponent, charge_state, rule_input, followup,
                )
            elif operations := multihit_operations(skill, effective_hit_count):
                summary["multihit_operations"] = operations
            elif skill.raw_description == "自己获得1层龙噬印记 。":
                # 回退组也在每次使用时执行旧印记操作，避免首发提前触发双攻。
                summary["legacy_dragon_bite"] = True
        if event.skill_confirmed and unit_cost == 3 and not cost_unknown:
            summary["dragon_bite_before"] = self._dragon_bite_layers(event)
        if affected_by_dedication(skill.raw_description):
            team = snapshot_from_effects(
                self._active_effect_snapshot_payload(event.battle_id), owner_side=event.actor_side,
            )
            summary["dedication_bonus"] = (
                DedicationBonus.from_snapshot(team).model_dump() if team else None
            )
        if cost_unknown:
            summary.update(unit_energy_cost=None, effective_energy_cost=None)
            consume_result = dict(status="unknown", reason="技能费用所需事实未确认，未自动扣能")
        else:
            consume_result = self._consume_runtime_skill_energy_cost(
                event,
                effective_energy_cost=effective_energy_cost,
            )
        if consume_result:
            summary["energy_consumption"] = consume_result
        if charge_state != {"phase": "not_required"}:
            summary["charge"] = charge_state
            charge_service.apply(self.db, event, charge_state)
            if (
                charge_state["phase"] == "charge_started" and event.skill_confirmed
                and not event.is_voided and battle.turn_number == event.turn_number
                and any(row.get("status") == "executed"
                        for row in charge_state.get("state_operation_results", []))
            ):
                actor = active_states(self.db, battle).get(event.actor_side)
                if actor and actor.elf_id == event.actor_elf_id:
                    slots = self._listener_slots(event.battle_id, actor.side, actor.elf_id)
                    changes = trait_service.charge_started(self.db, actor, slots)
                    if changes:
                        summary["charge_trait_results"] = changes
        self._finish_slot_hooks(event, summary)
        return summary

    def _finish_slot_hooks(self, event: BattleEvent, summary: dict) -> None:
        """单次出招的槽位变化只在整招成功时执行，分段补录复用首段槽位。"""
        if not successful(event, loads_json(event.payload_json, {}), summary):
            return
        # 先消费出招时冻结的修正，再发放本次应对的新奖励。准备蓄力不算释放。
        consumed = self.consume_skill_modifier_effect_uses(
            event, summary.get("skill_modifier", []), reason="skill_use_cost_modifier_consumed",
        )
        if consumed:
            summary["consumed_skill_modifier_effects"] = consumed
        if not summary.get("slot_id"):
            return
        slot = self.db.get(BattleSkillSlot, summary["slot_id"])
        skill = self.db.get(SkillDefinition, event.skill_id)
        if slot and slot.skill_id == event.skill_id and not slot.deleted_at and skill:
            response_listener_results = self._apply_response_success_runtime_listeners(event)
            if response_listener_results:
                summary["response_success_listener_results"] = response_listener_results
            hook_results = ([] if summary.get("live_rule") else
                            self._apply_executable_skill_runtime_hooks(event, skill, slot))
            special = s6.reviewed(skill)
            if special == "占星术":
                # 这次的随机值已经冻结在本次出招记录，下一次需重新确认。
                for field in ("current_power", "current_energy_cost"):
                    before = getattr(slot, field)
                    if before is not None:
                        setattr(slot, field, None)
                        hook_results.append(dict(
                            status="executed", field=field, before=before, after=None,
                        ))
            if special == "全力撞击" or (
                special == "复燃" and self._event_condition_flag(event, "response_status_success")
            ):
                field, base, delta = (
                    ("current_energy_cost", skill.base_energy_cost, 2) if special == "全力撞击"
                    else ("current_power", skill.base_power, 50)
                )
                before = getattr(slot, field)
                growth = delta * summary["effective_use_count"]
                after = (base if before is None else before) + growth
                setattr(slot, field, after)
                hook_results.append(dict(
                    status="executed", field=field, before=before, after=after,
                ))
            if hook_results:
                summary["hook_results"] = hook_results
            listener_results = self._apply_other_skill_use_runtime_listeners(
                event, skill, summary,
            )
            if listener_results:
                summary["other_skill_use_listener_results"] = listener_results

    def _resolve_skill_hit_count_for_event(
        self, event: BattleEvent, situation: dict | None = None, *, payload: dict | None = None,
    ) -> dict[str, Any]:
        """解析技能使用事件的当前连击数，供状态技能按连击数施加效果。"""
        if payload is None:
            payload = loads_json(event.payload_json, {})
        if not isinstance(payload, dict):
            payload = {}
        context = DamageFormulaContext(
            battle_id=event.battle_id,
            attacker_side=str(event.actor_side or ""),
            attacker_elf_id=str(event.actor_elf_id or ""),
            defender_side=str(
                event.target_side
                or EffectOperationExecutor._opposite_side(event.actor_side)
                or ""
            ),
            defender_elf_id=str(event.target_elf_id or ""),
            skill_id=event.skill_id,
            formula_type="attack",
            snapshot_payload=self._active_effect_snapshot_payload(event.battle_id),
        )
        if situation and situation["field"] == "hits":
            context.rule_resolution_details["situation"] = situation
        details = HitRuleResolver(self.db).resolve_hit_rule(context, payload)
        hit_rule = details.get("hit_rule") if isinstance(details, dict) else None
        source = (
            hit_rule.get("source")
            if isinstance(hit_rule, dict) and isinstance(hit_rule.get("source"), str)
            else "context_default"
        )
        return {
            "hit_count": max(int(context.hit_count or 1), 1),
            "source": source,
            "hit_rule": hit_rule,
        }

    def consume_skill_modifier_effect_uses(
        self,
        event: BattleEvent,
        modifier_items: list[dict],
        *,
        reason: str,
    ) -> list[dict]:
        """消耗本次实际参与结算的一次性技能修正状态。"""
        results: list[dict] = []
        consumed_instance_ids: set[str] = set()
        for item in modifier_items:
            if not isinstance(item, dict):
                continue
            remaining_uses = item.get("remaining_uses")
            if remaining_uses is None:
                continue
            try:
                remaining_uses_int = int(remaining_uses)
            except (TypeError, ValueError):
                continue
            if remaining_uses_int <= 0:
                continue
            instance_id = item.get("effect_instance_id")
            if not isinstance(instance_id, str) or not instance_id:
                continue
            if instance_id in consumed_instance_ids:
                continue
            instance = self.db.get(BattleEffectInstance, instance_id)
            if (
                instance is None
                or instance.battle_id != event.battle_id
                or not instance.is_active
            ):
                continue
            definition = self.db.get(EffectDefinition, instance.effect_id)
            if definition is None or definition.deleted_at is not None:
                continue

            layers_before = instance.layers
            uses_before = instance.remaining_uses
            next_uses = max(int(instance.remaining_uses or remaining_uses_int) - 1, 0)
            instance.remaining_uses = next_uses
            instance.last_updated_turn = event.turn_number
            if next_uses <= 0:
                instance.is_active = False
                instance.layers = 0
            self.db.add(
                EffectChangeEvent(
                    event_id=f"effect_change_{uuid4().hex}",
                    battle_id=event.battle_id,
                    battle_event_id=event.event_id,
                    turn_number=event.turn_number,
                    change_type="consume_use" if next_uses > 0 else "clear",
                    effect_instance_id=instance.instance_id,
                    effect_id=definition.effect_id,
                    effect_name=definition.effect_name,
                    category=definition.category,
                    target_side=instance.owner_side,
                    target_elf_id=instance.owner_elf_id,
                    target_skill_slot_id=instance.owner_skill_slot_id,
                    owner_scope=instance.owner_scope,
                    layers_before=layers_before,
                    layers_after=instance.layers,
                    duration_before=uses_before,
                    duration_after=next_uses,
                    source_skill_id=event.skill_id,
                    source_elf_id=event.actor_elf_id,
                    condition_branch=None,
                    reason=reason,
                    source=EventSource.SYSTEM_CALCULATED.value,
                    recognition_confidence=1.0,
                    manual_override=False,
                )
            )
            consumed_instance_ids.add(instance_id)
            results.append(
                {
                    "status": "consumed",
                    "effect_id": definition.effect_id,
                    "effect_instance_id": instance.instance_id,
                    "remaining_uses_before": uses_before,
                    "remaining_uses_after": next_uses,
                    "layers_before": layers_before,
                    "layers_after": instance.layers,
                }
            )
        return results

    def _skill_dynamic_energy_cost_modifier(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
        situation: dict | None = None,
    ) -> dict[str, Any]:
        """解析技能自身按目标状态层数变化的能耗分支。"""
        from app.services.live_rule_service import match

        if s6.reviewed(skill) == "巴掌":
            return s6.slap_cost(self.db, event)
        if s6.reviewed(skill) == "超声波":
            option = s6.selection(loads_json(event.payload_json, {}) or {}, "ultrasound")
            return dict(energy_cost_delta=-1 if option == "discount" else 0, items=[])
        if s6.reviewed(skill) == "怨灵":
            target = s6.opponent(self.db, self.require_battle(event.battle_id), event.actor_side)
            if not target or target.energy is None:
                return dict(energy_cost_delta=0, items=[dict(status="unknown", source="敌方能量")])
            delta = max(0, target.energy - 3)
            return dict(energy_cost_delta=delta, items=[
                dict(source="怨灵", enemy_energy=target.energy, energy_cost_delta=delta),
            ])
        if (item := match(skill)) and item[0] == "situation":
            if item[2].branches[0].operation == "current_cost":
                if situation is None:
                    situation = situation_service.evaluate(item, {})
                return situation_service.cost_modifier(situation)
            if item[2].branches[0].params["field"] != "energy":
                return dict(energy_cost_delta=0, items=[])
            if situation is None:
                rows = BattleStateQueryService(self.db).load(event.battle_id)
                situation = situation_service.prepare(
                    self.db, event, item, rows.elves, rows.effects,
                )
            return situation_service.cost_modifier(situation)
        rule = loads_json(skill.damage_rule_json, {})
        if not isinstance(rule, dict):
            return {"energy_cost_delta": 0, "items": []}
        cost_rule = rule.get("dynamic_energy_cost_rule")
        if not isinstance(cost_rule, dict):
            return {"energy_cost_delta": 0, "items": []}

        if cost_rule.get("missing_hp_percent_step") is not None:
            return self._dynamic_energy_cost_from_missing_hp(event, skill, cost_rule)

        effect_ids = self._dynamic_cost_effect_ids(cost_rule)
        categories = self._dynamic_cost_categories(cost_rule)
        if not effect_ids and not categories:
            return {"energy_cost_delta": 0, "items": []}
        target_side = self._dynamic_cost_target_side(event, cost_rule)
        if target_side is None:
            return {"energy_cost_delta": 0, "items": []}
        battle = self.db.get(Battle, event.battle_id)
        if battle is None or battle.deleted_at is not None:
            return {"energy_cost_delta": 0, "items": []}
        target_elf_id = (
            battle.self_active_elf_id
            if target_side == Side.SELF.value
            else battle.enemy_active_elf_id
        )

        stmt = select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == event.battle_id,
            BattleEffectInstance.owner_side == target_side,
            BattleEffectInstance.is_active.is_(True),
        )
        if effect_ids:
            stmt = stmt.where(BattleEffectInstance.effect_id.in_(effect_ids))
        if categories:
            stmt = stmt.where(BattleEffectInstance.category.in_(categories))
        instances = self.db.scalars(stmt).all()
        total_layers = 0
        matched: list[dict[str, Any]] = []
        for instance in instances:
            if instance.owner_scope == "elf" and target_elf_id:
                if instance.owner_elf_id != target_elf_id:
                    continue
            layers = max(int(instance.layers or 0), 0)
            if layers <= 0:
                continue
            total_layers += layers
            matched.append(
                {
                    "effect_id": instance.effect_id,
                    "effect_instance_id": instance.instance_id,
                    "owner_scope": instance.owner_scope,
                    "owner_side": instance.owner_side,
                    "owner_elf_id": instance.owner_elf_id,
                    "layers": layers,
                }
            )
        if total_layers <= 0:
            return {"energy_cost_delta": 0, "items": []}

        delta_per_layer = int(cost_rule.get("energy_cost_delta_per_layer") or 0)
        delta = total_layers * delta_per_layer
        return {
            "energy_cost_delta": delta,
            "items": [
                {
                    "modifier_type": "dynamic_energy_cost_from_effect_layers",
                    "source": "skill_definition.damage_rule_json",
                    "skill_id": skill.skill_id,
                    "source_effect_ids": sorted(effect_ids),
                    "source_categories": sorted(categories),
                    "source_target": cost_rule.get("source_target"),
                    "layers": total_layers,
                    "energy_cost_delta": delta,
                    "matched_instances": matched,
                }
            ],
        }

    def _dynamic_energy_cost_from_missing_hp(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
        cost_rule: dict[str, Any],
    ) -> dict[str, Any]:
        """按自身已损生命百分比动态修正本技能能耗。"""
        if event.actor_side is None or event.actor_elf_id is None:
            return {"energy_cost_delta": 0, "items": []}
        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.elf_id == event.actor_elf_id,
            )
        ).first()
        if state is None or state.current_hp_percent is None:
            return {"energy_cost_delta": 0, "items": []}
        step = Decimal(str(cost_rule.get("missing_hp_percent_step") or 0))
        if step <= 0:
            return {"energy_cost_delta": 0, "items": []}
        missing = max(Decimal("100") - Decimal(str(state.current_hp_percent)), Decimal("0"))
        steps = int(missing // step)
        delta_per_step = int(cost_rule.get("energy_cost_delta_per_step") or 0)
        delta = steps * delta_per_step
        return {
            "energy_cost_delta": delta,
            "items": [
                {
                    "modifier_type": "dynamic_energy_cost_from_missing_hp_percent",
                    "source": "skill_definition.damage_rule_json",
                    "skill_id": skill.skill_id,
                    "hp_percent": str(state.current_hp_percent),
                    "missing_hp_percent": str(missing),
                    "step": str(step),
                    "steps": steps,
                    "energy_cost_delta": delta,
                }
            ],
        }

    @staticmethod
    def _dynamic_cost_effect_ids(cost_rule: dict[str, Any]) -> set[str]:
        source_effect_ids = cost_rule.get("source_effect_ids")
        if isinstance(source_effect_ids, str):
            return {source_effect_ids}
        if isinstance(source_effect_ids, list):
            return {str(item) for item in source_effect_ids if item is not None}
        effect_id = cost_rule.get("source_effect_id")
        return {str(effect_id)} if effect_id else set()

    @staticmethod
    def _dynamic_cost_categories(cost_rule: dict[str, Any]) -> set[str]:
        source_categories = cost_rule.get("source_categories")
        if isinstance(source_categories, str):
            return {source_categories}
        if isinstance(source_categories, list):
            return {str(item) for item in source_categories if item is not None}
        category = cost_rule.get("source_category")
        return {str(category)} if category else set()

    @staticmethod
    def _dynamic_cost_target_side(
        event: BattleEvent,
        cost_rule: dict[str, Any],
    ) -> str | None:
        source_target = str(cost_rule.get("source_target") or "enemy_side")
        if source_target in {"enemy_side", "opponent_side", "defender_side", "target_side"}:
            return event.target_side or EffectOperationExecutor._opposite_side(event.actor_side)
        if source_target in {"actor_side", "self_side", "attacker_side"}:
            return event.actor_side
        if source_target in {Side.SELF.value, Side.ENEMY.value}:
            return source_target
        return None

    def _skill_dynamic_use_count_modifier(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
    ) -> dict[str, Any]:
        """解析技能自身的一回合多次使用分支；不同于连击段数。"""
        rule = loads_json(skill.damage_rule_json, {})
        if not isinstance(rule, dict):
            return {"use_count_delta": 0, "items": []}
        use_rule = rule.get("dynamic_use_count_rule")
        if isinstance(use_rule, dict) and use_rule.get("condition") in {
            "burst_active", "burst_triggered"
        } and "本技能使用次数" in (skill.raw_description or "") and "迸发：" in (
            skill.raw_description or ""
        ):
            # 同一条双联脉冲在旧库已有 dynamic_use_count_rule，只执行一次。
            return {"use_count_delta": 0, "items": []}
        if not isinstance(use_rule, dict):
            return {"use_count_delta": 0, "items": []}
        condition = use_rule.get("condition")
        if isinstance(condition, str) and condition:
            payload = loads_json(event.payload_json, {})
            if not isinstance(payload, dict) or not self._payload_condition_is_true(
                payload,
                condition,
            ):
                return {"use_count_delta": 0, "items": []}
        delta = int(use_rule.get("use_count_delta") or use_rule.get("use_count_bonus") or 0)
        if delta == 0:
            return {"use_count_delta": 0, "items": []}
        return {
            "use_count_delta": delta,
            "items": [
                {
                    "modifier_type": "dynamic_use_count",
                    "source": "skill_definition.damage_rule_json",
                    "skill_id": skill.skill_id,
                    "condition": condition,
                    "use_count_delta": delta,
                    "requires_burst": condition in {"burst_active", "burst_triggered"},
                    "effect_key": use_rule.get(
                        "effect_key", f"skill:{skill.skill_id}:use_count:1"
                    ),
                }
            ],
        }

    def _burst_inheritance(
        self, battle_id: str, side: str, elf_id: str, skill: SkillDefinition, active: bool,
        turn: int, direct: list[dict], event: BattleEvent | None = None,
        step: list[dict] | None = None, *, bonus: dict | None = None,
    ) -> dict[str, Any]:
        """读取雷暴类技能在行动前已经触发的迸发种类。

        迸发历史按稳定 ``effect_key`` 去重。重复使用同一带迸发技能时，
        只保留该效果的第一次记录，避免把“本技能使用次数 +1”错误累计成 +2。
        规则包可以通过 ``burst_inheritance_rule`` 调整数值，未知公式不会被猜测。
        """
        rule = loads_json(skill.damage_rule_json, {})
        if not isinstance(rule, dict):
            rule = {}
        inheritance = rule.get("burst_inheritance_rule")
        applicable = isinstance(inheritance, dict) or skill.skill_id == "rocom_skill_a6bfdb6f16"
        thunder = applicable and active
        selection = step_inheritance(bonus or {}, skill)
        if selection:
            step = [item for item in bonus["effects"]
                    if item["effect_key"] in selection["effect_keys"]]
        metadata = {"step": selection} if selection else {}
        if not thunder and not step:
            return {
                **metadata,
                "status": "not_triggered" if applicable else "not_applicable",
                "unique_effect_count": 0, "power_add": 0, "energy_cost_delta": 0,
                "use_count_delta": 0, "items": [],
            }
        if not isinstance(inheritance, dict):
            inheritance = {
                "unique_by": "effect_key",
                "power_add_per_effect": 10,
                "energy_cost_add_per_effect": 1,
            }
        effects = self._collect_triggered_burst_effects(
            battle_id=battle_id, actor_side=side, actor_elf_id=elf_id, turn=turn, before=event
        ) if thunder else []
        if thunder:
            metadata["thunder_effect_keys"] = [item["effect_key"] for item in effects]
        power_add = int(inheritance.get("power_add_per_effect") or 0) * len(effects)
        energy_delta = int(inheritance.get("energy_cost_add_per_effect") or 0) * len(effects)
        use_delta = int(inheritance.get("use_count_add_per_effect") or 0) * len(effects)
        # 已确认的单次技能数值按去重后的效果继承。旧事件缺少明细时只保留计数。
        # 踏雷只授予实际效果。每种额外 +10 威力和 +1 费用仅属于雷暴。
        effects = self._dedupe_burst_effects([*effects, *(step or [])])
        direct_keys = {effect["effect_key"] for effect in direct}
        opponent_cost = 0
        for effect in effects:
            if effect["effect_key"] in direct_keys:
                continue
            if effect.get("modifier_type") in {"burst_use_count", "dynamic_use_count"}:
                use_delta += int(effect.get("use_count_delta") or 0)
            elif effect.get("modifier_type") in {"burst_power", "burst_power_add"}:
                power_add += int(Decimal(str(effect.get("power_add") or 0)))
            elif effect.get("modifier_type") == "burst_energy":
                energy_delta += int(effect.get("energy_cost_delta") or 0)
            elif effect.get("modifier_type") == "burst_opponent_energy_cost":
                opponent_cost += int(effect.get("opponent_cost") or 0)
        return {
            **metadata,
            "opponent_cost": opponent_cost,
            "status": "resolved",
            "unique_effect_count": len(effects),
            "effects": effects,
            "power_add": power_add,
            "energy_cost_delta": energy_delta,
            "use_count_delta": use_delta,
            "items": [
                {
                    "modifier_type": "burst_history_inheritance",
                    "source": "battle_event.effect_trigger",
                    "unique_by": inheritance.get("unique_by", "effect_key"),
                    "unique_effect_count": len(effects),
                    "power_add": power_add,
                    "energy_cost_delta": energy_delta,
                    "use_count_delta": use_delta,
                    "effects": effects,
                }
            ] if effects else [],
        }

    def _apply_burst_cost_to_opponent(self, event: BattleEvent, runtime: dict) -> list[dict]:
        """超负荷直接触发与继承共用一个效果键。只对当前对手叠层。"""
        effects = self._dedupe_burst_effects([
            *runtime["burst_modifier"]["effects"],
            *runtime["burst_inheritance"].get("effects", []),
        ])
        layers = sum(
            int(item.get("value") or item.get("opponent_cost") or 0)
            for item in effects if item.get("modifier_type") == "burst_opponent_energy_cost"
        )
        if layers <= 0:
            return []
        battle = self.db.get(Battle, event.battle_id)
        states = active_states(self.db, battle)
        opponent = states.get("enemy" if event.actor_side == "self" else "self")
        if not opponent or (
            event.target_side == opponent.side and event.target_elf_id
            and event.target_elf_id != opponent.elf_id
        ):
            return [{"status": "skipped", "reason": "迸发加费缺少在场目标"}]
        results = EffectOperationExecutor(self.db).execute_operations_for_event(event, [{
            "op_type": "apply_effect", "target": "enemy_side",
            "effect_id": "effect_energy_cost_up_layered", "layers": layers,
        }])
        if len(results) == 1 and results[0].get("status") == "executed":
            runtime["burst_opponent_cost"] = layers
        return results

    def _burst_modifier_for_event(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
    ) -> dict[str, Any]:
        """按入场资格结算本次威力、费用或使用次数变化。"""
        if not self._event_condition_flag(event, "burst_active"):
            return {"status": "not_triggered", "power_add": 0, "energy_cost_delta": 0,
                    "use_count_delta": 0, "items": [], "effects": []}
        effects = self._burst_effect_specs_for_actor(
            battle_id=event.battle_id,
            actor_side=event.actor_side,
            actor_elf_id=event.actor_elf_id,
            skill=skill,
        )
        power_add = sum(
            int(item.get("value") or 0)
            for item in effects
            if item.get("field") == "power"
        )
        energy_delta = sum(
            int(item.get("value") or 0)
            for item in effects
            if item.get("field") == "energy"
        )
        use_delta = sum(
            int(item.get("value") or 0)
            for item in effects
            if item.get("field") == "use_count"
        )
        return {
            "status": "resolved",
            "power_add": power_add,
            "energy_cost_delta": energy_delta,
            "use_count_delta": use_delta,
            "effects": effects,
            "items": [
                {
                    **item,
                    "requires_burst": True,
                    "power_add": item.get("value") if item.get("field") == "power" else 0,
                    "energy_cost_delta": (
                        item.get("value") if item.get("field") == "energy" else 0
                    ),
                    "use_count_delta": (
                        item.get("value") if item.get("field") == "use_count" else 0
                    ),
                }
                for item in effects
                if item["field"] not in {"inherit_all", "effect_modifier"}
            ],
        }

    def _collect_triggered_burst_effects(
        self,
        *,
        battle_id: str,
        actor_side: str | None,
        actor_elf_id: str | None,
        turn: int | None = None,
        before: BattleEvent | None = None,
    ) -> list[dict[str, Any]]:
        """按己方阵营读取共享迸发效果，并按效果键稳定去重。"""
        if not actor_side or not actor_elf_id:
            return []
        rows = self.db.scalars(
            select(BattleEvent)
            .where(
                BattleEvent.battle_id == battle_id,
                BattleEvent.event_type == BattleEventType.EFFECT_TRIGGER.value,
                BattleEvent.actor_side == actor_side,
                BattleEvent.is_voided.is_(False),
            )
            .order_by(BattleEvent.turn_number, BattleEvent.action_order, BattleEvent.created_at)
        ).all()
        unique: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row.deleted_at is not None or (turn is not None and row.turn_number > turn):
                continue
            if before and not precedes(
                row, before.turn_number, before.action_order, before.created_at
            ):
                continue
            payload = loads_json(row.payload_json, {})
            if not isinstance(payload, dict) or payload.get("trigger_type") != "burst":
                continue
            if source_id := payload.get("source_event_id"):
                if not isinstance(source_id, str):
                    continue
                source = self.db.get(BattleEvent, source_id)
                if (
                    not source or source.is_voided or source.deleted_at
                    or source.battle_id != battle_id or source.actor_side != actor_side
                ):
                    continue
            effects = payload.get("burst_effects")
            if not isinstance(effects, list):
                continue
            for effect in effects:
                if not isinstance(effect, dict):
                    continue
                effect_key = str(effect.get("effect_key") or "").strip()
                if not effect_key:
                    effect_key = self._burst_effect_key(effect)
                if effect_key in unique:
                    continue
                unique[effect_key] = {
                    **effect,
                    "effect_key": effect_key,
                    "source_event_id": row.event_id,
                    "origin": {
                        "battle_id": row.battle_id, "side": row.actor_side,
                        "action_id": payload.get("source_event_id"), "turn": row.turn_number,
                        "actor_id": payload.get("source_actor_id"),
                        "form_id": payload.get("source_form_id"), "skill_id": row.skill_id,
                    },
                }
        return self._dedupe_burst_effects(list(unique.values()))

    @classmethod
    def _dedupe_burst_effects(cls, effects: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """按实际迸发效果去重，并排除“继承所有迸发”这种监听规则本身。"""
        unique: dict[str, dict[str, Any]] = {}
        for effect in effects:
            if (
                not isinstance(effect, dict)
                or effect.get("field") == "inherit_all"
                or effect.get("modifier_type") in {"burst_inheritance", "burst_history_inheritance"}
            ):
                continue
            effect_key = str(effect.get("effect_key") or "").strip()
            # 旧解析器会把雷暴的每种加费误记为一条独立的迸发。
            if effect_key == "skill:rocom_skill_a6bfdb6f16:energy:1":
                continue
            if not effect_key:
                effect_key = cls._burst_effect_key(effect)
            if effect_key not in unique:
                unique[effect_key] = {**effect, "effect_key": effect_key}
        return list(unique.values())

    @staticmethod
    def _burst_effect_key(effect: dict[str, Any]) -> str:
        modifier = str(effect.get("modifier_type") or effect.get("operation") or "unknown")
        effect_id = str(effect.get("effect_id") or "")
        return f"{modifier}:{effect_id}"

    @staticmethod
    def _payload_condition_is_true(payload: dict[str, Any], condition: str) -> bool:
        """从事件 payload/condition_flags/manual_flags 判断条件是否为真。"""
        manual_flags = payload.get("manual_flags")
        condition_flags = payload.get("condition_flags")
        for value in (
            payload.get(condition),
            manual_flags.get(condition) if isinstance(manual_flags, dict) else None,
            condition_flags.get(condition) if isinstance(condition_flags, dict) else None,
        ):
            if value is True:
                return True
        return False

    def _dragon_bite_layers(self, event: BattleEvent) -> int:
        """冻结使用前的有效龙噬印记。不能在旧操作增加印记后再取首次层数。"""
        return sum(self.db.scalars(
            select(BattleEffectInstance.layers).join(
                EffectDefinition, EffectDefinition.effect_id == BattleEffectInstance.effect_id,
            ).where(
                BattleEffectInstance.battle_id == event.battle_id,
                BattleEffectInstance.owner_scope == "side",
                BattleEffectInstance.owner_side == event.actor_side,
                BattleEffectInstance.is_active.is_(True),
                EffectDefinition.deleted_at.is_(None),
                EffectDefinition.special_rule_id == "dragon_bite_mark",
            )
        ))

    def _trigger_dragon_bite(self, event: BattleEvent, layers: int) -> list[dict]:
        return EffectOperationExecutor(self.db).execute_operations_for_event(event, [
            dict(op_type="apply_effect", effect_id="effect_dual_attack_up_layered",
                 target="actor_side", layers=layers * 3, condition="always",
                 timing="on_skill_use", notes=f"释放 3 费技能前已有 {layers} 层龙噬印记"),
        ])

    def _listener_slots(
        self, battle_id: str, side: str, elf_id: str,
    ) -> list[BattleSkillSlot]:
        """技能被动只能来自真实技能槽，不能从敌方热门推荐推断。"""
        rows = self.db.scalars(
            select(BattleSkillSlot).where(
                BattleSkillSlot.battle_id == battle_id,
                BattleSkillSlot.side == side,
                BattleSkillSlot.elf_id == elf_id,
                BattleSkillSlot.deleted_at.is_(None),
            )
        ).all()
        if not any(row.slot_id.startswith("recommended_skill_slot:") for row in rows):
            return list(rows)
        known = loads_json(self.db.scalar(select(BattleElfState.confirmed_skill_ids_json).where(
            BattleElfState.battle_id == battle_id,
            BattleElfState.side == side,
            BattleElfState.elf_id == elf_id,
        )), [])
        return [
            row for row in rows if not row.slot_id.startswith("recommended_skill_slot:")
            or isinstance(known, list) and row.skill_id in known
        ]

    def _apply_end_turn_skill_runtime_hooks(
        self,
        *,
        battle: Battle,
        turn_number: int,
        repeats: int = 1,
    ) -> list[dict]:
        """执行“在场回合末”技能槽持久钩子。"""
        results: list[dict] = []
        for side, state in active_states(self.db, battle).items():
            elf_id = state.elf_id
            for slot in self._listener_slots(battle.battle_id, side, elf_id):
                skill = self.db.get(SkillDefinition, slot.skill_id)
                if skill is None or skill.deleted_at is not None:
                    continue
                rule = loads_json(skill.damage_rule_json, {})
                manual_review = rule.get("manual_review") if isinstance(rule, dict) else None
                hooks = (
                    manual_review.get("future_hooks")
                    if isinstance(manual_review, dict)
                    else None
                )
                if not isinstance(hooks, list):
                    continue
                for hook in (item for item in hooks for _ in range(repeats)):
                    if (
                        not isinstance(hook, dict)
                        or hook.get("status") != "executable"
                        or hook.get("trigger") != "end_turn_in_field"
                    ):
                        continue
                    if (
                        hook.get("hook_type") == "persistent_skill_cost_modifier"
                        and hook.get("target") == "source_skill"
                    ):
                        before = (
                            slot.current_energy_cost
                            if slot.current_energy_cost is not None
                            else skill.base_energy_cost
                        )
                        delta = int(hook.get("cost_delta") or 0)
                        slot.current_energy_cost = max(int(before or 0) + delta, 0)
                        results.append(
                            {
                                "status": "executed",
                                "hook_type": hook.get("hook_type"),
                                "trigger": "end_turn_in_field",
                                "turn_number": turn_number,
                                "side": side,
                                "elf_id": elf_id,
                                "skill_id": skill.skill_id,
                                "slot_id": slot.slot_id,
                                "field": "current_energy_cost",
                                "before": before,
                                "after": slot.current_energy_cost,
                                "cost_delta": delta,
                            }
                        )
                    elif (
                        hook.get("hook_type") == "persistent_skill_power_modifier"
                        and hook.get("target") == "source_skill"
                    ):
                        before = (
                            slot.current_power
                            if slot.current_power is not None
                            else skill.base_power
                        )
                        delta = int(hook.get("power_add") or 0)
                        multiplier = hook.get("power_multiplier")
                        if multiplier is not None:
                            slot.current_power = max(
                                int(Decimal(str(before or 0)) * Decimal(str(multiplier))),
                                0,
                            )
                        else:
                            slot.current_power = max(int(before or 0) + delta, 0)
                        results.append(
                            {
                                "status": "executed",
                                "hook_type": hook.get("hook_type"),
                                "trigger": "end_turn_in_field",
                                "turn_number": turn_number,
                                "side": side,
                                "elf_id": elf_id,
                                "skill_id": skill.skill_id,
                                "slot_id": slot.slot_id,
                                "field": "current_power",
                                "before": before,
                                "after": slot.current_power,
                                "power_add": delta,
                                "power_multiplier": multiplier,
                            }
                        )
        return results

    def ensure_observed_skill_slot(self, event: BattleEvent) -> dict | None:
        """记录伤害事件中已确认出现的技能槽，不执行扣能或结构化技能效果。"""
        if event.skill_id is None or event.actor_side is None or event.actor_elf_id is None:
            return None
        if not event.skill_confirmed:
            return None
        skill = self.db.get(SkillDefinition, event.skill_id)
        if skill is None or skill.deleted_at is not None:
            return {"status": "skill_definition_missing", "skill_id": event.skill_id}
        slot, slot_created = self._ensure_runtime_skill_slot(event, skill)
        rule_input = (
            freeze_skill_input(self.db, event, slot.slot_id)
            if slot and event.event_type == BattleEventType.SKILL_USE.value else None
        )
        if slot is None:
            return {"status": "slot_not_recorded", "skill_id": skill.skill_id}
        return {
            "status": "recorded",
            "record_source": "damage_event",
            "skill_id": skill.skill_id,
            "slot_id": slot.slot_id,
            "slot_created": slot_created,
            "rule_input": rule_input,
            "static_energy_cost": max(skill.base_energy_cost or 0, 0),
            "current_power": slot.current_power,
            "cooldown_remaining": slot.cooldown_remaining,
        }

    def _consume_runtime_skill_energy_cost(
        self,
        event: BattleEvent,
        *,
        effective_energy_cost: int,
    ) -> dict | None:
        """技能使用时按运行时费用扣能，并写入资源变化事件。"""
        if effective_energy_cost <= 0:
            return {"status": "skipped", "reason": "zero_energy_cost"}
        if event.actor_side is None or event.actor_elf_id is None:
            return None
        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.elf_id == event.actor_elf_id,
            )
        ).first()
        if state is None or state.energy is None:
            return {"status": "skipped", "reason": "state_or_energy_missing"}

        before_value = state.energy
        after_value = max(before_value - effective_energy_cost, 0)
        state.energy = after_value
        self.db.add(
            ResourceChangeEvent(
                event_id=f"resource_event_{uuid4().hex}",
                battle_id=event.battle_id,
                battle_event_id=event.event_id,
                resource_type="energy",
                change_type="consume",
                source_side=event.actor_side,
                source_elf_id=event.actor_elf_id,
                target_side=event.actor_side,
                target_elf_id=event.actor_elf_id,
                value_type="value",
                value=float(effective_energy_cost),
                before_value=float(before_value),
                after_value=float(after_value),
                confidence=1.0,
                manual_override=False,
            )
        )
        return {
            "status": "consumed",
            "before_value": before_value,
            "after_value": after_value,
            "value": effective_energy_cost,
        }

    def _ensure_runtime_skill_slot(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
    ) -> tuple[BattleSkillSlot | None, bool]:
        """确保已确认使用的技能有运行时技能槽，敌方未知技能会按发现顺序补槽。"""
        if (event.actor_side is None or event.actor_elf_id is None
                or skill.skill_id.startswith(resonance_service.TEAM)):
            return None, False
        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.elf_id == event.actor_elf_id,
            )
        ).first()
        if state is None:
            return None, False
        slot = self.db.scalars(
            select(BattleSkillSlot).where(
                BattleSkillSlot.battle_id == event.battle_id,
                BattleSkillSlot.side == event.actor_side,
                BattleSkillSlot.elf_id == event.actor_elf_id,
                BattleSkillSlot.skill_id == skill.skill_id,
                BattleSkillSlot.deleted_at.is_(None),
            )
        ).first()
        if slot is not None:
            self._append_skill_to_state_lists(
                state,
                skill.skill_id,
                confirmed=event.skill_confirmed,
            )
            return slot, False
        if skill.skill_id.startswith(resonance_service.SLOT):
            raise ValueError("该精灵尚未获得首槽愿力冲击")
        if not event.skill_confirmed:
            return None, False

        existing_indexes = list(
            self.db.scalars(
                select(BattleSkillSlot.slot_index).where(
                    BattleSkillSlot.battle_id == event.battle_id,
                    BattleSkillSlot.side == event.actor_side,
                    BattleSkillSlot.elf_id == event.actor_elf_id,
                )
            ).all()
        )
        next_index = max(existing_indexes) + 1 if existing_indexes else 0
        slot = BattleSkillSlot(
            slot_id=f"battle_skill_slot_{uuid4().hex}",
            battle_id=event.battle_id,
            side=event.actor_side,
            elf_id=event.actor_elf_id,
            slot_index=next_index,
            skill_id=skill.skill_id,
            active_effect_instance_ids_json=dumps_json([]),
            manual_override=False,
        )
        self.db.add(slot)
        self.db.flush()
        self._append_skill_to_state_lists(state, skill.skill_id, confirmed=event.skill_confirmed)
        return slot, True

    def _append_skill_to_state_lists(
        self,
        state: BattleElfState,
        skill_id: str,
        *,
        confirmed: bool,
    ) -> None:
        skill_ids = self._append_unique(loads_json(state.skill_ids_json, []), skill_id)
        state.skill_ids_json = dumps_json(skill_ids)
        if confirmed:
            confirmed_skill_ids = self._append_unique(
                loads_json(state.confirmed_skill_ids_json, []),
                skill_id,
            )
            state.confirmed_skill_ids_json = dumps_json(confirmed_skill_ids)

    def _apply_executable_skill_runtime_hooks(
        self,
        event: BattleEvent,
        skill: SkillDefinition,
        slot: BattleSkillSlot,
    ) -> list[dict]:
        """执行显式标记 executable 的简单技能槽钩子；reserved 只回显不执行。"""
        rule = loads_json(skill.damage_rule_json, {})
        if not isinstance(rule, dict):
            rule = {}
        manual_review = rule.get("manual_review")
        hooks = manual_review.get("future_hooks") if isinstance(manual_review, dict) else None
        if (skill.raw_description or "").strip() == FEARLESS:
            # 一次防御只加费一次，实际减免治疗则按每个伤害段分别执行。
            hooks = [dict(hook_type="persistent_skill_cost_modifier", target="source_skill",
                          cost_delta=2, trigger="response_attack_success", status="executable")]
        if (skill.raw_description or "").strip() == SUN_GROWTH:
            # 击败成长整条替代旧钩子，不能在每次使用或每段伤害后无条件翻倍。
            hooks = [dict(hook_type="persistent_skill_power_modifier", target="source_skill",
                          power_multiplier=2, trigger="post_damage_defeat_condition",
                          status="executable")]
        if s6.reviewed(skill) == s6.DEFEAT_GROWTH:
            hooks = [dict(hook_type="persistent_skill_power_modifier", target="source_skill",
                          power_add=85, trigger="post_damage_defeat_condition",
                          status="executable")]
        if not isinstance(hooks, list):
            return []
        payload = loads_json(event.payload_json, {})
        condition_flags = payload.get("condition_flags") if isinstance(payload, dict) else None
        if not isinstance(condition_flags, dict):
            condition_flags = {}

        if ((skill.raw_description or "").strip() == SUN_GROWTH
                or s6.reviewed(skill) == s6.DEFEAT_GROWTH) and payload.get(
            "hit_result"
        ) in ("missed", "blocked", "unknown"):
            return [dict(status="skipped", reason="defeat_growth_hit_unconfirmed")]
        results: list[dict] = []
        for hook in hooks:
            if not isinstance(hook, dict):
                continue
            hook_type = hook.get("hook_type")
            if hook_type == "response_success_skill_cost_listener":
                continue
            hook_is_confirmed_executable = hook_type in {
                "next_skill_charge_requirement_override",
            }
            if hook.get("status") != "executable" and not hook_is_confirmed_executable:
                results.append(
                    {
                        "status": "reserved",
                        "hook_type": hook_type,
                        "reason": "future_hook_not_executable",
                    }
                )
                continue
            if not self._skill_runtime_hook_triggered(hook, condition_flags):
                results.append(
                    {"status": "skipped", "hook_type": hook_type, "reason": "condition_false"}
                )
                continue
            if (
                hook_type == "persistent_skill_cost_modifier"
                and hook.get("target") == "source_skill"
            ):
                before = (
                    slot.current_energy_cost
                    if slot.current_energy_cost is not None
                    else skill.base_energy_cost
                )
                delta = int(hook.get("cost_delta") or 0)
                slot.current_energy_cost = max(int(before or 0) + delta, 0)
                results.append(
                    {
                        "status": "executed",
                        "hook_type": hook_type,
                        "field": "current_energy_cost",
                        "before": before,
                        "after": slot.current_energy_cost,
                    }
                )
            elif (
                hook_type == "persistent_skill_hit_count_modifier"
                and hook.get("target") == "source_skill"
            ):
                delta = int(hook.get("hit_count_delta") or hook.get("hit_count_bonus") or 0)
                if delta == 0:
                    results.append(
                        {"status": "skipped", "hook_type": hook_type, "reason": "zero_delta"}
                    )
                    continue
                effect_id = (
                    "effect_skill_slot_hit_count_up_persistent"
                    if delta > 0
                    else "effect_skill_slot_hit_count_down_persistent"
                )
                operation_results = EffectOperationExecutor(self.db).execute_operations_for_event(
                    event,
                    [
                        {
                            "op_type": "apply_effect",
                            "effect_id": effect_id,
                            "target": "source_skill",
                            "layers": abs(delta),
                            "condition": "always",
                            "timing": "on_skill_use",
                        }
                    ],
                )
                results.append(
                    {
                        "status": "executed",
                        "hook_type": hook_type,
                        "effect_id": effect_id,
                        "hit_count_delta": delta,
                        "operation_results": operation_results,
                    }
                )
            elif (
                hook_type == "persistent_skill_power_modifier"
                and hook.get("target") == "source_skill"
            ):
                before = slot.current_power if slot.current_power is not None else skill.base_power
                delta = int(hook.get("power_add") or 0)
                multiplier = hook.get("power_multiplier")
                if multiplier is not None:
                    slot.current_power = max(
                        int(Decimal(str(before or 0)) * Decimal(str(multiplier))),
                        0,
                    )
                else:
                    slot.current_power = max(int(before or 0) + delta, 0)
                results.append(
                    {
                        "status": "executed",
                        "hook_type": hook_type,
                        "field": "current_power",
                        "before": before,
                        "after": slot.current_power,
                        "power_multiplier": multiplier,
                    }
                )
            elif (
                hook_type == "reset_skill_cost_modifier"
                and hook.get("target") == "source_skill"
            ):
                before = (
                    slot.current_energy_cost
                    if slot.current_energy_cost is not None
                    else skill.base_energy_cost
                )
                slot.current_energy_cost = max(int(skill.base_energy_cost or 0), 0)
                results.append(
                    {
                        "status": "executed",
                        "hook_type": hook_type,
                        "field": "current_energy_cost",
                        "before": before,
                        "after": slot.current_energy_cost,
                    }
                )
            elif hook_type == "next_skill_charge_requirement_override":
                if hook.get("require_charge") is not False:
                    results.append(
                        {
                            "status": "skipped",
                            "hook_type": hook_type,
                            "reason": "unsupported_charge_override",
                        }
                    )
                    continue
                operation_results = EffectOperationExecutor(self.db).execute_operations_for_event(
                    event,
                    [
                        {
                            "op_type": "apply_effect",
                            "effect_id": "effect_next_charge_free",
                            "target": "actor_side",
                            "layers": 1,
                            "condition": "always",
                            "timing": "on_skill_use",
                        }
                    ],
                )
                results.append(
                    {
                        "status": "executed",
                        "hook_type": hook_type,
                        "effect_id": "effect_next_charge_free",
                        "operation_results": operation_results,
                    }
                )
            else:
                results.append(
                    {"status": "skipped", "hook_type": hook_type, "reason": "unsupported_hook"}
                )
        return results

    def _apply_response_success_runtime_listeners(self, event: BattleEvent) -> list[dict]:
        """处理“本精灵应对成功后，指定技能槽费用变化”的监听。"""
        if event.actor_side is None or event.actor_elf_id is None:
            return []
        payload = loads_json(event.payload_json, {})
        condition_flags = payload.get("condition_flags") if isinstance(payload, dict) else None
        if not isinstance(condition_flags, dict):
            condition_flags = {}
        if not any(
            condition_flags.get(key) is True
            for key in (
                "response_attack_success",
                "response_defense_success",
                "response_status_success",
            )
        ):
            return []
        slots = self._listener_slots(event.battle_id, event.actor_side, event.actor_elf_id)
        results: list[dict] = []
        for slot in slots:
            skill = self.db.get(SkillDefinition, slot.skill_id)
            if skill is None or skill.deleted_at is not None:
                continue
            rule = loads_json(skill.damage_rule_json, {})
            manual_review = rule.get("manual_review") if isinstance(rule, dict) else None
            hooks = manual_review.get("future_hooks") if isinstance(manual_review, dict) else None
            if not isinstance(hooks, list):
                continue
            for hook in hooks:
                if not isinstance(hook, dict) or hook.get("status") != "executable":
                    continue
                if hook.get("hook_type") != "response_success_skill_cost_listener":
                    continue
                if not self._skill_runtime_hook_triggered(hook, condition_flags):
                    continue
                before = (
                    slot.current_energy_cost
                    if slot.current_energy_cost is not None
                    else skill.base_energy_cost
                )
                delta = int(hook.get("cost_delta") or 0)
                slot.current_energy_cost = max(int(before or 0) + delta, 0)
                results.append(
                    {
                        "status": "executed",
                        "hook_type": hook.get("hook_type"),
                        "trigger": hook.get("trigger"),
                        "listener_skill_id": skill.skill_id,
                        "slot_id": slot.slot_id,
                        "field": "current_energy_cost",
                        "before": before,
                        "after": slot.current_energy_cost,
                        "cost_delta": delta,
                    }
                )
        return results

    def _apply_other_skill_use_runtime_listeners(
        self,
        event: BattleEvent,
        used_skill: SkillDefinition,
        summary: dict,
    ) -> list[dict]:
        """处理“使用其他指定系别技能后，本技能槽获得永久修正”的监听。"""
        if event.actor_side is None or event.actor_elf_id is None:
            return []
        slots = [
            slot for slot in self._listener_slots(
                event.battle_id, event.actor_side, event.actor_elf_id
            ) if slot.skill_id != used_skill.skill_id
        ]
        results: list[dict] = []
        for slot in slots:
            listener_skill = self.db.get(SkillDefinition, slot.skill_id)
            if listener_skill is None or listener_skill.deleted_at is not None:
                continue
            name = s6.reviewed(listener_skill)
            if name in {"嗅迹", "跳水", "蓄能轰击"}:
                if name == "嗅迹":
                    cost = summary.get("unit_energy_cost")
                    if cost is None or cost > 1:
                        continue
                    field, base, delta = "current_power", listener_skill.base_power, 30
                else:
                    element, delta = ("water", -1) if name == "跳水" else ("normal", -2)
                    if not element_type_matches(element, used_skill.element_type):
                        continue
                    field, base = "current_energy_cost", listener_skill.base_energy_cost
                before = getattr(slot, field)
                after = max(0, (base if before is None else before)
                            + delta * summary["effective_use_count"])
                setattr(slot, field, after)
                results.append(dict(status="executed", field=field, slot_id=slot.slot_id,
                                    listener_skill_id=slot.skill_id, before=before, after=after))
                continue
            rule = loads_json(listener_skill.damage_rule_json, {})
            manual_review = rule.get("manual_review") if isinstance(rule, dict) else None
            hooks = manual_review.get("future_hooks") if isinstance(manual_review, dict) else None
            if not isinstance(hooks, list):
                continue
            for hook in hooks:
                if not isinstance(hook, dict):
                    continue
                if hook.get("status") != "executable":
                    continue
                if hook.get("trigger") != "other_element_skill_use":
                    continue
                if hook.get("element_type") is not None and not element_type_matches(
                    hook["element_type"],
                    used_skill.element_type,
                ):
                    continue
                if hook.get("hook_type") == "persistent_skill_power_modifier":
                    before = (
                        slot.current_power
                        if slot.current_power is not None
                        else listener_skill.base_power
                    )
                    multiplier = hook.get("power_multiplier")
                    power_add = int(hook.get("power_add") or 0)
                    if multiplier is not None:
                        multiplier_decimal = Decimal(str(multiplier))
                        slot.current_power = max(
                            int(Decimal(str(before or 0)) * multiplier_decimal),
                            0,
                        )
                    else:
                        multiplier_decimal = Decimal("1")
                        slot.current_power = max(int(before or 0) + power_add, 0)
                    results.append(
                        {
                            "status": "executed",
                            "hook_type": hook.get("hook_type"),
                            "trigger": "other_element_skill_use",
                            "used_skill_id": used_skill.skill_id,
                            "listener_skill_id": listener_skill.skill_id,
                            "slot_id": slot.slot_id,
                            "field": "current_power",
                            "before": before,
                            "after": slot.current_power,
                            "power_multiplier": str(multiplier),
                            "power_add": power_add,
                        }
                    )
        return results

    def apply_damage_taken_runtime_listeners(
        self,
        *,
        battle_event: BattleEvent,
        defender_side: str | None,
        defender_elf_id: str | None,
        damage_value: int | None,
    ) -> list[dict]:
        """处理“本精灵受伤后，本技能槽获得永久修正”的监听。"""
        if (
            defender_side is None
            or defender_elf_id is None
            or not damage_value
            or damage_value <= 0
        ):
            return []
        payload = loads_json(battle_event.payload_json, {})
        if not isinstance(payload, dict):
            payload = {}
        condition_flags = payload.get("condition_flags") if isinstance(payload, dict) else None
        if not isinstance(condition_flags, dict):
            condition_flags = {}
        for key in (
            "response_attack_success",
            "response_defense_success",
            "response_status_success",
        ):
            if payload.get(key) is True:
                condition_flags[key] = True
            elif payload.get(key) is False:
                condition_flags.setdefault(key, False)
        if (
            payload.get("formula_type") != "attack" or not battle_event.skill_confirmed
            or payload.get("hit_result") in {"missed", "blocked", "unknown"}
            or payload.get("skill_completion") in {"interrupted", "unknown"}
        ):
            return []
        damage_hit_count = 1 if payload.get("hit_index") else max(
            int(payload.get("hit_count") or 1), 1
        )
        slots = self._listener_slots(battle_event.battle_id, defender_side, defender_elf_id)
        results: list[dict] = []
        for slot in slots:
            skill = self.db.get(SkillDefinition, slot.skill_id)
            if skill is None or skill.deleted_at is not None:
                continue
            rule = loads_json(skill.damage_rule_json, {})
            manual_review = rule.get("manual_review") if isinstance(rule, dict) else None
            hooks = manual_review.get("future_hooks") if isinstance(manual_review, dict) else None
            if not isinstance(hooks, list):
                continue
            for hook in hooks:
                if not isinstance(hook, dict) or hook.get("status") != "executable":
                    continue
                trigger = hook.get("trigger")
                if trigger == "damage_taken_resisted":
                    if condition_flags.get("damage_resisted") is not True:
                        continue
                elif trigger != "damage_taken":
                    continue
                # 受击时机已匹配，另行校验应对等条件，不能再次按出招时机过滤。
                if not self._skill_runtime_hook_triggered(
                    {"condition": hook.get("condition")}, condition_flags
                ):
                    continue
                once = "不含连击" in (skill.raw_description or "")
                if once and payload.get("previous_hit_connected"):
                    continue
                count = 1 if once else damage_hit_count
                if (
                    hook.get("requires_defense_skill_used") is True
                    and payload.get("defense_skill_id") != skill.skill_id
                ):
                    continue
                if hook.get("hook_type") == "persistent_skill_cost_modifier":
                    before = slot.current_energy_cost if slot.current_energy_cost is not None else (
                        skill.base_energy_cost
                    )
                    delta = int(hook.get("cost_delta") or 0) * count
                    slot.current_energy_cost = max(int(before or 0) + delta, 0)
                    results.append(
                        {
                            "status": "executed",
                            "hook_type": hook.get("hook_type"),
                            "trigger": "damage_taken",
                            "listener_skill_id": skill.skill_id,
                            "slot_id": slot.slot_id,
                            "field": "current_energy_cost",
                            "before": before,
                            "after": slot.current_energy_cost,
                            "cost_delta": delta,
                        }
                    )
                elif hook.get("hook_type") == "persistent_skill_power_modifier":
                    before = (
                        slot.current_power
                        if slot.current_power is not None
                        else skill.base_power
                    )
                    per_hit = hook.get("per_damage_hit") is True
                    delta = int(hook.get("power_add") or 0)
                    total_delta = delta * count if per_hit else delta
                    slot.current_power = max(int(before or 0) + total_delta, 0)
                    results.append(
                        {
                            "status": "executed",
                            "hook_type": hook.get("hook_type"),
                            "trigger": trigger,
                            "listener_skill_id": skill.skill_id,
                            "slot_id": slot.slot_id,
                            "field": "current_power",
                            "before": before,
                            "after": slot.current_power,
                            "power_add": total_delta,
                            "damage_hit_count": damage_hit_count,
                        }
                    )
                elif hook.get("hook_type") == "apply_effect":
                    layers = int(hook.get("layers") or 0)
                    layers += count * int(hook.get("layers_per_damage_hit") or 0)
                    if layers <= 0:
                        results.append(
                            {
                                "status": "skipped",
                                "hook_type": hook.get("hook_type"),
                                "reason": "zero_layers",
                                "listener_skill_id": skill.skill_id,
                            }
                        )
                        continue
                    operation_results = EffectOperationExecutor(
                        self.db
                    ).execute_operations_for_event(
                        battle_event,
                        [
                            {
                                "op_type": "apply_effect",
                                "effect_id": hook.get("effect_id"),
                                "target": hook.get("target") or "target_side",
                                "layers": layers,
                                "condition": "always",
                                "timing": "after_damage",
                            }
                        ],
                    )
                    results.append(
                        {
                            "status": "executed",
                            "hook_type": hook.get("hook_type"),
                            "trigger": "damage_taken",
                            "listener_skill_id": skill.skill_id,
                            "damage_hit_count": damage_hit_count,
                            "layers": layers,
                            "operation_results": operation_results,
                        }
                    )
        return results

    @staticmethod
    def _skill_runtime_hook_triggered(hook: dict, condition_flags: dict) -> bool:
        trigger = hook.get("trigger") or hook.get("condition") or "after_skill_use"
        if trigger in {None, "after_skill_use"}:
            return True
        if isinstance(trigger, str) and (
            trigger.startswith("response_")
            or trigger in {"burst_active", "burst_triggered", "post_damage_defeat_condition"}
        ):
            return condition_flags.get(trigger) is True
        if trigger == "any_response_success":
            return any(
                condition_flags.get(key) is True
                for key in (
                    "response_attack_success",
                    "response_defense_success",
                    "response_status_success",
                )
            )
        return False

    @staticmethod
    def _append_unique(value: object, item: str) -> list[str]:
        items = [str(existing) for existing in value] if isinstance(value, list) else []
        if item not in items:
            items.append(item)
        return items

    def _consume_skill_energy_cost(self, event: BattleEvent) -> None:
        """技能使用时先扣除技能定义里的基础能耗，并写入资源变化事件。"""
        if event.skill_id is None or event.actor_side is None or event.actor_elf_id is None:
            return
        skill = self.db.get(SkillDefinition, event.skill_id)
        if skill is None or skill.deleted_at is not None or skill.base_energy_cost <= 0:
            return
        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.elf_id == event.actor_elf_id,
            )
        ).first()
        if state is None or state.energy is None:
            return

        before_value = state.energy
        after_value = max(before_value - skill.base_energy_cost, 0)
        state.energy = after_value
        self.db.add(
            ResourceChangeEvent(
                event_id=f"resource_event_{uuid4().hex}",
                battle_id=event.battle_id,
                battle_event_id=event.event_id,
                resource_type="energy",
                change_type="consume",
                source_side=event.actor_side,
                source_elf_id=event.actor_elf_id,
                target_side=event.actor_side,
                target_elf_id=event.actor_elf_id,
                value_type="value",
                value=float(skill.base_energy_cost),
                before_value=float(before_value),
                after_value=float(after_value),
                confidence=1.0,
                manual_override=False,
            )
        )

    def void_event(
        self,
        battle_id: str,
        event_id: str,
        payload: BattleEventVoidInput,
    ) -> BattleEvent:
        """作废历史事件，并可追加一条审计事件。"""
        self.require_battle(battle_id)
        target = self._require_event(battle_id, event_id)
        was_voided = target.is_voided
        affected = EventDependencies.load(self.db, battle_id).cascade_void(target, payload.reason)
        if was_voided and not affected:
            return target
        target.is_voided = True
        target.notes = self._append_note(target.notes, f"作废原因：{payload.reason or '未填写'}")
        if payload.create_audit_event:
            audit_event = BattleEvent(
                event_id=f"event_{uuid4().hex}",
                battle_id=battle_id,
                turn_number=target.turn_number,
                action_order=target.action_order,
                event_type="event_voided",
                actor_side=target.actor_side,
                actor_elf_id=target.actor_elf_id,
                target_side=target.target_side,
                target_elf_id=target.target_elf_id,
                source=EventSource.MANUAL_INPUT.value,
                manual_override=True,
                corrected_event_id=target.event_id,
                payload_json=dumps_json(
                    {"voided_event_id": target.event_id, "reason": payload.reason,
                     "dependent_event_ids": affected}
                ),
                notes=payload.reason,
            )
            self.db.add(audit_event)
            self.db.flush()
            snapshot = SnapshotService(self.db).create_effect_snapshot(
                battle_id,
                audit_event.turn_number,
                source_event_id=audit_event.event_id,
                commit=False,
            )
            audit_event.snapshot_id = snapshot.snapshot_id
        self.db.commit()
        self.db.refresh(target)
        return target

    def correct_event(
        self,
        battle_id: str,
        event_id: str,
        payload: BattleEventCorrectInput,
    ) -> BattleEvent:
        """创建一条修正事件，并按需作废原事件。"""
        self.require_battle(battle_id)
        original = self._require_event(battle_id, event_id)
        if payload.void_original:
            EventDependencies.load(self.db, battle_id).cascade_void(original, payload.reason)
            original.is_voided = True
            original.notes = self._append_note(
                original.notes,
                f"被修正：{payload.reason or '未填写'}",
            )
        replacement = payload.replacement_event
        replacement.corrected_event_id = event_id
        replacement.manual_override = True
        if payload.reason and replacement.notes:
            replacement.notes = f"{replacement.notes}；修正原因：{payload.reason}"
        elif payload.reason:
            replacement.notes = f"修正原因：{payload.reason}"
        return self.create_event(battle_id, replacement)

    def replay_from_event(self, battle_id: str, event_id: str) -> BattleReplayResult:
        """从事件流重建战斗派生状态。"""
        return BattleReplayResult(
            **EventReplayService(self.db).replay_from_event(battle_id, event_id)
        )

    def require_battle(self, battle_id: str) -> Battle:
        """读取战斗并统一校验软删除。"""
        battle = self.db.get(Battle, battle_id)
        if battle is None or battle.deleted_at is not None:
            raise LookupError(f"战斗不存在：{battle_id}")
        return battle

    def _require_event(self, battle_id: str, event_id: str) -> BattleEvent:
        """读取某场战斗内的事件。"""
        event = self.db.get(BattleEvent, event_id)
        if event is None or event.battle_id != battle_id:
            raise LookupError(f"事件不存在：{event_id}")
        return event

    @staticmethod
    def _append_note(old_note: str | None, extra_note: str) -> str:
        """追加备注，避免覆盖历史人工说明。"""
        if old_note:
            return f"{old_note}；{extra_note}"
        return extra_note

    @staticmethod
    def _settlement_status(settlement_events: list[dict]) -> str:
        """根据自动结算结果汇总本次结束回合状态。"""
        if not settlement_events:
            return "settled"
        statuses = {str(item.get("status")) for item in settlement_events}
        if statuses <= {"settled", "checked"}:
            return "settled"
        if "settled" in statuses or "checked" in statuses:
            return "partial"
        return "partial"

    def _clear_runtime_data(self, battle_id: str) -> None:
        """重录阵容前清理第一阶段运行时数据。"""
        self.db.execute(delete(BattleSkillSlot).where(BattleSkillSlot.battle_id == battle_id))
        self.db.execute(
            delete(EnemyPanelEstimateEvidence).where(
                EnemyPanelEstimateEvidence.battle_id == battle_id
            )
        )
        self.db.execute(delete(EnemyPanelEstimate).where(EnemyPanelEstimate.battle_id == battle_id))
        self.db.execute(delete(BattleElfState).where(BattleElfState.battle_id == battle_id))

    def _create_self_elf_state(self, battle_id: str, item, elf: ElfDefinition) -> BattleElfState:
        """根据己方配置创建 BattleElfState 和技能槽。"""
        if item.build_id is None:
            raise ValueError(f"己方精灵必须指定 build_id：{item.elf_id}")
        build = self.db.get(PlayerElfBuild, item.build_id)
        if build is None or (
            build.deleted_at is not None
            and not TeamPresetService(self.db).references_build(
                item.source_preset_id, item.elf_id, item.build_id
            )
        ):
            raise ValueError(f"己方配置不存在：{item.build_id}")
        if build.elf_id != item.elf_id:
            raise ValueError("build_id 对应精灵与 lineup.elf_id 不一致")

        panel_json = PlayerElfBuildService(self.db).current_panel_json(build, elf)
        final_stats = loads_json(panel_json, {})
        build_skill_ids = self._load_build_skill_ids(build.build_id)
        skill_ids = self._with_available_default_skill_ids(build_skill_ids)
        self._create_battle_skill_slots(battle_id, item.side, item.elf_id, build_skill_ids)

        return BattleElfState(
            state_id=f"battle_elf_state_{uuid4().hex}",
            battle_id=battle_id,
            side=item.side,
            elf_id=item.elf_id,
            elf_name=elf.elf_name,
            avatar=elf.avatar,
            level=build.level,
            source_build_id=build.build_id,
            bloodline=build.bloodline or PlayerElfBuildService.default_bloodline(elf),
            nature_id=build.nature_id,
            individual_talent_distribution_json=build.individual_talent_distribution_json,
            panel_stats_json=panel_json,
            current_hp_value=final_stats.get("hp") if isinstance(final_stats, dict) else None,
            current_hp_percent=100.0,
            energy=DEFAULT_INITIAL_ENERGY,
            skill_ids_json=dumps_json(skill_ids),
            confirmed_skill_ids_json=dumps_json(skill_ids),
            active_effect_instance_ids_json=dumps_json([]),
            is_active_elf=item.is_active_elf,
            is_defeated=False,
            last_switch_turn=0 if item.is_active_elf else None,
            manual_override=True,
        )

    def _create_enemy_elf_state(self, battle_id: str, item, elf: ElfDefinition) -> BattleElfState:
        """根据敌方精灵 ID 创建未知配置运行时状态。"""
        possible_skill_ids = self._with_available_default_skill_ids(list(
            self.db.scalars(
                select(ElfLearnableSkill.skill_id)
                .where(ElfLearnableSkill.elf_id == item.elf_id)
                .order_by(ElfLearnableSkill.skill_id)
            ).all()
        ))
        return BattleElfState(
            state_id=f"battle_elf_state_{uuid4().hex}",
            battle_id=battle_id,
            side=item.side,
            elf_id=item.elf_id,
            elf_name=elf.elf_name,
            avatar=elf.avatar,
            level=initial_level(elf.ability),
            nature_id=None,
            individual_talent_distribution_json=None,
            panel_stats_json=dumps_json(
                {
                    "hp": None,
                    "physical_attack": None,
                    "physical_defense": None,
                    "magic_attack": None,
                    "magic_defense": None,
                    "speed": None,
                }
            ),
            current_hp_value=None,
            current_hp_percent=100.0,
            energy=DEFAULT_INITIAL_ENERGY,
            skill_ids_json=dumps_json(possible_skill_ids),
            confirmed_skill_ids_json=dumps_json([]),
            active_effect_instance_ids_json=dumps_json([]),
            is_active_elf=item.is_active_elf,
            is_defeated=False,
            last_switch_turn=0 if item.is_active_elf else None,
            manual_override=True,
        )

    def _create_battle_skill_slots(
        self,
        battle_id: str,
        side: str,
        elf_id: str,
        skill_ids: list[str],
    ) -> None:
        """为己方确定技能创建战斗技能槽。"""
        for slot_index, skill_id in enumerate(skill_ids):
            if skill_id.startswith((resonance_service.SLOT, resonance_service.TEAM)):
                raise ValueError("共鸣技能不能预先装入普通技能槽")
            self.db.add(
                BattleSkillSlot(
                    slot_id=f"battle_skill_slot_{uuid4().hex}",
                    battle_id=battle_id,
                    side=side,
                    elf_id=elf_id,
                    slot_index=slot_index,
                    skill_id=skill_id,
                    active_effect_instance_ids_json=dumps_json([]),
                    manual_override=True,
                )
            )

    def _switch_rule_conflicts(
        self,
        *,
        battle_id: str,
        side: str,
        leaving_elf_id: str | None,
    ) -> list[dict[str, Any]]:
        """检测换宠锁定，仅返回规则冲突提示，不阻止切换。"""
        conflicts: list[dict[str, Any]] = []
        instances = self.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == battle_id,
                BattleEffectInstance.is_active.is_(True),
            )
        ).all()
        for instance in instances:
            if instance.owner_scope == "side" and instance.owner_side != side:
                continue
            if instance.owner_scope == "elf" and (
                instance.owner_side != side or instance.owner_elf_id != leaving_elf_id
            ):
                continue
            if instance.owner_scope not in {"field", "side", "elf"}:
                continue
            definition = self.db.get(EffectDefinition, instance.effect_id)
            if definition is None or definition.deleted_at is not None:
                continue
            action_rule = loads_json(definition.action_modifier_json, {})
            if not isinstance(action_rule, dict):
                action_rule = {}
            switch_lock = action_rule.get("switch_lock") or action_rule.get("lock_switch")
            if not switch_lock and definition.special_rule_id not in {"switch_lock", "lock_switch"}:
                continue
            conflicts.append(
                {
                    "conflict_type": "switch_lock",
                    "severity": "warning",
                    "message": "当前存在换宠锁定状态；本系统只提示冲突，不拦截手动切换。",
                    "effect_id": definition.effect_id,
                    "effect_name": definition.effect_name,
                    "effect_instance_id": instance.instance_id,
                    "owner_scope": instance.owner_scope,
                    "owner_side": instance.owner_side,
                    "owner_elf_id": instance.owner_elf_id,
                }
            )
        return conflicts

    def _set_active_elf(self, battle_id: str, side: str, elf_id: str, turn_number: int) -> None:
        """设置某阵营当前上场精灵，并取消同阵营其他精灵的上场标记。"""
        states = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_id,
                BattleElfState.side == side,
            )
        ).all()
        if not any(state.elf_id == elf_id for state in states):
            raise ValueError(f"该战斗中不存在 {side} 精灵：{elf_id}")
        for state in states:
            state.is_active_elf = state.elf_id == elf_id
            if state.is_active_elf:
                state.last_switch_turn = turn_number

    def _load_build_skill_ids(self, build_id: str) -> list[str]:
        """读取己方配置技能槽。"""
        return list(
            self.db.scalars(
                select(PlayerElfBuildSkill.skill_id)
                .where(PlayerElfBuildSkill.build_id == build_id)
                .order_by(PlayerElfBuildSkill.slot_index)
            ).all()
        )

    def _with_available_default_skill_ids(self, skill_ids: list[str]) -> list[str]:
        """只在核心默认技能已入库时，把它加入运行时可用技能列表。"""
        skill = self.db.get(SkillDefinition, DEFAULT_COMMON_SKILL_ID)
        if skill is None or skill.deleted_at is not None:
            return skill_ids
        return append_default_common_skill_ids(skill_ids)

    def _require_elf(self, elf_id: str) -> ElfDefinition:
        """读取精灵定义。"""
        elf = self.db.get(ElfDefinition, elf_id)
        if elf is None or elf.deleted_at is not None:
            raise ValueError(f"精灵不存在：{elf_id}")
        return elf

    @staticmethod
    def _validate_lineup(payload: LineupInput) -> None:
        """校验阵容输入，确保每方最多一个首发。"""
        active_by_side = {Side.SELF.value: 0, Side.ENEMY.value: 0}
        count_by_side = {Side.SELF.value: 0, Side.ENEMY.value: 0}
        seen: set[tuple[str, str]] = set()
        for item in payload.elves:
            if item.side not in count_by_side:
                raise ValueError(f"未知阵营：{item.side}")
            count_by_side[item.side] += 1
            key = (item.side, item.elf_id)
            if key in seen:
                raise ValueError(f"阵容中重复出现精灵：{item.side}/{item.elf_id}")
            seen.add(key)
            if item.is_active_elf:
                active_by_side[item.side] = active_by_side.get(item.side, 0) + 1
        if count_by_side[Side.SELF.value] > 6 or count_by_side[Side.ENEMY.value] > 6:
            raise ValueError("每个阵营最多只能录入 6 只精灵")
        if active_by_side[Side.SELF.value] > 1 or active_by_side[Side.ENEMY.value] > 1:
            raise ValueError("每个阵营最多只能设置一个首发精灵")
