"""战斗事件重放服务。

当前服务先落地完整重放的骨架和最小运行时状态重建能力：
- 实时估计/evidence 由 EstimateService 从事件流重建；
- BattleElfState 的首发/切换、HP、能量按非作废事件流重算；
- BattleEffectInstance 按 EffectChangeEvent 重建最终状态；
- 按非作废事件流重建事件后 BattleEffectSnapshot 链；
- 自动结算副作用暂不重演。
"""

from collections import defaultdict
from typing import Any

from sqlalchemy import case, delete, literal_column, select
from sqlalchemy.orm import Session

from app.calculation.energy import recover_energy
from app.calculation.levels import DRAGON, WISH
from app.core.default_skills import DEFAULT_INITIAL_ENERGY
from app.core.enums import BattleEventType, Side
from app.db.base import utc_now
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, DamageEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import ElfDefinition
from app.services import slot_order_service
from app.services.entry_service import valid_return_sources
from app.services.estimate_service import EstimateService
from app.services.event_dependency_service import EventDependencies
from app.services.level_service import change as change_level
from app.services.level_service import refresh_estimate
from app.services.snapshot_service import SnapshotService
from app.utils.json import dumps_json, loads_json


class EventReplayService:
    """按事件流重建战斗派生状态。"""

    def __init__(self, db: Session) -> None:
        self.db = db

    def replay_from_event(
        self,
        battle_id: str,
        event_id: str,
        *,
        commit: bool = True,
    ) -> dict[str, Any]:
        """从指定事件触发整场派生状态重建。

        现阶段为了避免半段事件重放导致状态不可逆，实际执行的是整场非作废事件流重建。
        `event_id` 用作触发点和审计标识。
        """
        battle = self._require_battle(battle_id)
        self._require_event(battle_id, event_id)

        invalid = EventDependencies.load(self.db, battle_id).invalid_ids()
        events = [e for e in self._ordered_events(battle_id)
                  if e.event_id not in invalid and valid_return_sources(self.db, e)]
        valid_ids = {event.event_id for event in events}
        events = [
            row for row in events if row.event_type != "heal"
            or not isinstance(data := loads_json(row.payload_json, {}), dict)
            or not data.get("photosynthesis_source")
            or data["photosynthesis_source"] in valid_ids
        ]
        events = [
            row for row in events if row.event_type != BattleEventType.DAMAGE
            or not isinstance(data := loads_json(row.payload_json, {}), dict)
            or not data.get("induction_source") or data["induction_source"] in valid_ids
        ]
        runtime_result = self._rebuild_runtime_state(battle, events)
        estimate_result = EstimateService(self.db).rebuild_battle_estimates_from_events(
            battle_id,
            from_event_id=event_id,
            commit=False,
        )

        if commit:
            self.db.commit()

        status = (
            "runtime_and_estimate_rebuilt"
            if runtime_result["runtime_replay_status"] == "partial_runtime_rebuilt"
            else "estimate_rebuilt"
        )
        return {
            **estimate_result,
            **runtime_result,
            "status": status,
            "message": (
                "已重建实时估计/evidence，并按非作废事件流重算基础运行时状态、"
                "状态实例和事件后快照链；自动结算副作用仍待后续阶段接入。"
            ),
        }

    def _rebuild_runtime_state(
        self,
        battle: Battle,
        events: list[BattleEvent],
    ) -> dict[str, Any]:
        states = list(
            self.db.scalars(
                select(BattleElfState)
                .where(BattleElfState.battle_id == battle.battle_id)
                .order_by(BattleElfState.side, BattleElfState.created_at)
            ).all()
        )
        state_by_key = {(state.side, state.elf_id): state for state in states}
        initial_active = self._initial_active_elf_ids(battle)
        levels = self._restore_panel_baseline(battle.battle_id, states)
        self._reset_runtime_states(battle, states, initial_active)
        skill_slots = list(
            self.db.scalars(
                select(BattleSkillSlot)
                .where(BattleSkillSlot.battle_id == battle.battle_id)
                .order_by(BattleSkillSlot.side, BattleSkillSlot.elf_id, BattleSkillSlot.slot_index)
            ).all()
        )
        from app.services import s6_morph_service as morph

        slots_before = {slot.slot_id:slot for slot in skill_slots}
        for previous in reversed(self._ordered_events(battle.battle_id, include_invalid=True)):
            for row in reversed(morph.reports(previous)):
                morph.replay(slots_before.get(row["slot_id"]),
                             state_by_key.get((row["side"], row["elf_id"])), row, reverse=True)
        self._reset_skill_slots(skill_slots)
        self._undo_voided_replacements(battle.battle_id, state_by_key, skill_slots)
        skill_slot_by_id = {slot.slot_id: slot for slot in skill_slots}
        slot_order_service.restore_baseline(
            skill_slot_by_id, self._ordered_events(battle.battle_id, include_invalid=True),
        )

        event_ids = [event.event_id for event in events]
        valid_ids = set(event_ids)
        sources = self._retire_event_snapshots(battle.battle_id, event_ids)
        resources_by_event_id: dict[str, list[ResourceChangeEvent]] = defaultdict(list)
        effect_changes_by_event_id: dict[str, list[EffectChangeEvent]] = defaultdict(list)
        damage_by_event_id: dict[str, DamageEvent] = {}
        self.db.execute(
            delete(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == battle.battle_id
            )
        )
        if event_ids:
            for item in self.db.scalars(
                select(ResourceChangeEvent).where(
                    ResourceChangeEvent.battle_event_id.in_(event_ids)
                ).order_by(ResourceChangeEvent.created_at, literal_column("rowid"))
            ).all():
                resources_by_event_id[item.battle_event_id].append(item)
            for item in self.db.scalars(
                select(EffectChangeEvent).where(EffectChangeEvent.battle_event_id.in_(event_ids))
                .order_by(EffectChangeEvent.created_at, literal_column("rowid"))
            ).all():
                effect_changes_by_event_id[item.battle_event_id].append(item)
            damage_by_event_id = {
                item.battle_event_id: item
                for item in self.db.scalars(
                    select(DamageEvent).where(DamageEvent.battle_event_id.in_(event_ids))
                ).all()
            }

        switch_event_count = 0
        resource_event_count = 0
        effect_change_event_count = 0
        skill_slot_runtime_event_count = 0
        damage_fallback_count = 0
        skipped_runtime_event_count = 0
        unsupported_event_types: set[str] = set()
        replayed_turn_number = battle.turn_number
        effect_instances_by_id: dict[str, BattleEffectInstance] = {}
        snapshot_rebuilt_count = 0
        runtime_snapshot_id: str | None = None

        for event in events:
            if self._apply_switch_event(battle, state_by_key, event):
                switch_event_count += 1
            self._apply_panel_event(state_by_key, event)
            for change in self._level_changes(event):
                target = state_by_key.get((change["side"], change["elf_id"]))
                if target and target.state_id == change["state_id"]:
                    # 撤销三费出招不应一并撤销入场，只重算仍有效的增量。
                    level = change["after"]
                    if change["reason"] == WISH:
                        sources = loads_json(event.payload_json, {})["wish_sources"]
                        uses = sum(n for key, n in sources.items() if key in valid_ids)
                        level = min(99, target.level + 2 * uses)
                    elif change["reason"] == DRAGON:
                        level = max(1, target.level - 10)
                    if target.level != change["before"] or level != change["after"]:
                        if level != target.level:
                            change_level(self.db, target, level, change["reason"])
                        continue
                    target.level = change["after"]
                    target.panel_stats_json = dumps_json(change["panel_after"])
                    target.current_hp_value = change["hp_after"]
                    target.current_hp_percent = change["percent_after"]
                    target.is_defeated = change["defeated_after"]
            if event.event_type == BattleEventType.TURN_END.value:
                replayed_turn_number = self._turn_number_after_event(event, replayed_turn_number)
            self._apply_turn_start_slot_order(skill_slot_by_id, event)
            for report in slot_order_service.reports(event):
                if report.get("operation") == "swap_adjacent_slots":
                    slot_order_service.replay_report(skill_slot_by_id, report)
            if self._apply_skill_slot_runtime_event(skill_slot_by_id, event):
                skill_slot_runtime_event_count += 1

            for row in morph.reports(event):
                morph.replay(skill_slot_by_id.get(row["slot_id"]),
                             state_by_key.get((row["side"], row["elf_id"])), row)
            effect_changes = effect_changes_by_event_id.get(event.event_id, [])
            for change in effect_changes:
                # 反击、天气等实际来源可能与触发事件的行动方不同。仅旧施加事件可回退。
                source = sources.get(
                    change.effect_instance_id,
                    event.actor_side if change.change_type == "apply" else None,
                )
                if self._apply_effect_change_event(effect_instances_by_id, change, source):
                    effect_change_event_count += 1
                else:
                    skipped_runtime_event_count += 1

            resources = resources_by_event_id.get(event.event_id, [])
            if resources:
                for resource in resources:
                    if self._apply_resource_event(state_by_key, resource):
                        resource_event_count += 1
                    else:
                        skipped_runtime_event_count += 1
            else:
                damage_event = damage_by_event_id.get(event.event_id)
                if damage_event is not None and self._apply_damage_fallback(
                    state_by_key,
                    damage_event,
                ):
                    damage_fallback_count += 1

            if (
                not resources
                and event.event_id not in damage_by_event_id
                and not self._event_has_runtime_handler(event)
            ):
                unsupported_event_types.add(event.event_type)

            # 会话关闭 autoflush，快照查询前须写入本事件重建的实例与活跃标志。
            # 否则新建或重新激活的状态会延迟到下一事件才进入历史快照。
            self.db.flush()
            snapshot = SnapshotService(self.db).create_effect_snapshot(
                battle.battle_id,
                event.turn_number,
                source_event_id=event.event_id,
                commit=False,
            )
            event.snapshot_id = snapshot.snapshot_id
            runtime_snapshot_id = snapshot.snapshot_id
            snapshot_rebuilt_count += 1

        if runtime_snapshot_id is None:
            snapshot = SnapshotService(self.db).create_effect_snapshot(
                battle.battle_id,
                replayed_turn_number,
                commit=False,
            )
            runtime_snapshot_id = snapshot.snapshot_id
            snapshot_rebuilt_count = 1

        for state in states:
            if state.state_id in levels:
                refresh_estimate(self.db, state)
        self.db.flush()
        battle.turn_number = replayed_turn_number
        active_effect_count = sum(
            1 for instance in effect_instances_by_id.values() if instance.is_active
        )
        return {
            "runtime_replay_status": "partial_runtime_rebuilt",
            "runtime_state_updated_count": len(states),
            "runtime_switch_event_count": switch_event_count,
            "runtime_resource_event_count": resource_event_count,
            "runtime_effect_change_event_count": effect_change_event_count,
            "runtime_skill_slot_event_count": skill_slot_runtime_event_count,
            "runtime_active_effect_count": active_effect_count,
            "runtime_snapshot_id": runtime_snapshot_id,
            "runtime_snapshot_rebuilt_count": snapshot_rebuilt_count,
            "runtime_snapshot_effect_count": active_effect_count,
            "runtime_damage_fallback_count": damage_fallback_count,
            "runtime_skipped_event_count": skipped_runtime_event_count,
            "runtime_unsupported_event_types": sorted(unsupported_event_types),
        }
    def _retire_event_snapshots(
        self, battle_id: str, event_ids: list[str],
    ) -> dict[str, str | None]:
        """替换旧快照前提取状态初次施加时的阵营。来源未知也保留，不借用当前对手。"""
        sources = {}
        if not event_ids:
            return sources
        deleted_at = utc_now()
        snapshots = self.db.scalars(
            select(BattleEffectSnapshot).where(
                BattleEffectSnapshot.battle_id == battle_id,
                BattleEffectSnapshot.source_event_id.in_(event_ids),
                BattleEffectSnapshot.deleted_at.is_(None),
            )
        ).all()
        for snapshot in snapshots:
            effects = loads_json(snapshot.full_snapshot_json, [])
            if isinstance(effects, list):
                for effect in effects:
                    if (
                        isinstance(effect, dict) and effect.get("instance_id")
                        and effect.get("source_event_id") == snapshot.source_event_id
                        and "source_side" in effect
                    ):
                        sources[effect["instance_id"]] = effect["source_side"]
            snapshot.deleted_at = deleted_at
        return sources

    def _reset_runtime_states(
        self,
        battle: Battle,
        states: list[BattleElfState],
        initial_active: dict[str, str | None],
    ) -> None:
        for state in states:
            max_hp = self._max_hp_from_state(state)
            if state.side == Side.SELF.value and max_hp is not None:
                state.current_hp_value = max_hp
            elif state.side == Side.ENEMY.value:
                state.current_hp_value = None
            state.current_hp_percent = 100.0
            state.energy = DEFAULT_INITIAL_ENERGY
            state.is_defeated = False
            active_elf_id = initial_active.get(state.side)
            state.is_active_elf = active_elf_id == state.elf_id
            state.last_switch_turn = 0 if state.is_active_elf else None

        battle.self_active_elf_id = initial_active.get(Side.SELF.value)
        battle.enemy_active_elf_id = initial_active.get(Side.ENEMY.value)

    @staticmethod
    def _reset_skill_slots(skill_slots: list[BattleSkillSlot]) -> None:
        """重放前清空可由事件恢复的技能槽运行时覆盖值。"""
        for slot in skill_slots:
            slot.current_power = None
            slot.current_energy_cost = None
            slot.cooldown_remaining = None
            slot.manual_override = False

    def _undo_voided_replacements(
        self, battle_id: str, states: dict[tuple[str, str], BattleElfState],
        slots: list[BattleSkillSlot],
    ) -> None:
        """仅撤销仍指向同一新槽的替换。旧记录无槽位凭据时不推断原招。"""
        for event in self.db.scalars(select(BattleEvent).where(
            BattleEvent.battle_id == battle_id,
            BattleEvent.event_type == BattleEventType.RUNTIME_FORM_CHANGE,
            BattleEvent.is_voided.is_(True) | BattleEvent.deleted_at.is_not(None),
        )):
            data = loads_json(event.payload_json, {})
            saved = data.get("leader_replacement") if isinstance(data, dict) else None
            actor = states.get((event.actor_side, event.actor_elf_id))
            if not actor or not isinstance(saved, dict) or data.get("reason") != "leader_resonance":
                continue
            owned = {s.slot_id: s for s in slots if s.side == actor.side
                     and s.elf_id == actor.elf_id and s.deleted_at is None}
            slot = owned.get(saved.get("slot_id"))
            if not slot or slot.skill_id != saved.get("skill_id"):
                continue
            previous = saved.get("previous")
            if previous:
                slot.slot_id, slot.skill_id = previous["slot_id"], previous["skill_id"]
                slot.current_power = previous["power"]
                slot.current_energy_cost = previous["cost"]
                slot.cooldown_remaining = previous["cooldown"]
                slot.manual_override = previous["manual_override"]
                slot.active_effect_instance_ids_json = dumps_json(previous["effects"])
            else:
                slots.remove(slot)
                self.db.delete(slot)
                self.db.flush()
                if moved := owned.get(saved.get("moved_slot_id")):
                    moved.slot_index = 0
            for field in ("skill_ids_json", "confirmed_skill_ids_json"):
                original = saved["original_lists"][field]
                observed = loads_json(getattr(actor, field), []) or []
                extra = [v for v in observed if v != saved["skill_id"] and v not in original]
                setattr(actor, field, dumps_json(original + extra))
            self.db.flush()

    @staticmethod
    def _level_changes(event: BattleEvent) -> list[dict]:
        if event.event_type not in {
            BattleEventType.LEVEL_CHANGE, BattleEventType.TURN_END, BattleEventType.SWITCH_ELF,
        }:
            return []
        payload = loads_json(event.payload_json, {})
        return payload.get("level_changes", []) if isinstance(payload, dict) else []

    def _restore_panel_baseline(self, battle_id: str, states: list[BattleElfState]) -> set[str]:
        """包括已作废的首次变更。形态、培养和等级可在不同事件首次变化。"""
        events = self._ordered_events(battle_id, include_invalid=True)
        state_by_id = {state.state_id: state for state in states}
        seen_state_ids: set[str] = set()
        reset_forms: set[str] = set()
        first_panels = set()
        levels = set()
        for event in events:
            for change in self._level_changes(event):
                key = change["state_id"]
                if key in state_by_id and key not in levels:
                    state_by_id[key].level = change["before"]
                    levels.add(key)
                    if key not in first_panels:
                        state_by_id[key].panel_stats_json = dumps_json(change["panel_before"])
                        first_panels.add(key)
            if event.event_type not in {
                BattleEventType.RUNTIME_FORM_CHANGE, BattleEventType.SELF_BUILD_CHANGE,
            }:
                continue
            payload = loads_json(event.payload_json, {}) or {}
            if not isinstance(payload, dict):
                continue
            state_id = payload.get("state_id")
            state = state_by_id.get(str(state_id))
            if state is None:
                continue
            # 只有发生形态事件时才重置形态，单独调整培养不应重置旧对局的形态。
            if event.event_type == BattleEventType.RUNTIME_FORM_CHANGE.value:
                reset_forms.add(state.state_id)
                if payload.get("reason") == "leader_resonance":
                    state.leader_form_id = None
            if state.state_id in seen_state_ids:
                continue
            if event.event_type == BattleEventType.SELF_BUILD_CHANGE.value:
                state.nature_id = payload.get("previous_nature_id")
                original = payload.get("previous_individual_talent_distribution")
                state.individual_talent_distribution_json = (
                    dumps_json(original) if isinstance(original, dict) else None
                )
            else:
                # 形态事件沿用当时的培养，可能发生在首次手动修正之前。
                if payload.get("nature_id"):
                    state.nature_id = payload["nature_id"]
                if isinstance(payload.get("individual_talent_distribution"), dict):
                    state.individual_talent_distribution_json = dumps_json(
                        payload["individual_talent_distribution"]
                    )
            panel_before = payload.get("panel_before")
            if isinstance(panel_before, dict) and state_id not in first_panels:
                first_panels.add(state_id)
                state.panel_stats_json = dumps_json(panel_before)
            seen_state_ids.add(state.state_id)
        for state_id in reset_forms:
            state = state_by_id[state_id]
            state.runtime_form_elf_id = None
            state.runtime_form_elf_name = None
            state.runtime_form_avatar = None
            state.runtime_form_reason = None
        return levels

    def _initial_active_elf_ids(self, battle: Battle) -> dict[str, str | None]:
        snapshot = self.db.scalars(
            select(BattleEffectSnapshot)
            .where(BattleEffectSnapshot.battle_id == battle.battle_id)
            .order_by(BattleEffectSnapshot.turn_number, BattleEffectSnapshot.created_at)
        ).first()
        if snapshot is not None:
            return {
                Side.SELF.value: snapshot.self_active_elf_id,
                Side.ENEMY.value: snapshot.enemy_active_elf_id,
            }
        return {
            Side.SELF.value: battle.self_active_elf_id,
            Side.ENEMY.value: battle.enemy_active_elf_id,
        }

    def _apply_skill_slot_runtime_event(
        self,
        skill_slot_by_id: dict[str, BattleSkillSlot],
        event: BattleEvent,
    ) -> bool:
        """按事件负载恢复技能槽运行时威力/能耗覆盖。"""
        payload = loads_json(event.payload_json, {}) or {}
        if not isinstance(payload, dict):
            return False
        if event.event_type == BattleEventType.SKILL_SLOT_RUNTIME_CHANGE.value:
            slot_id = payload.get("slot_id")
            after = payload.get("after")
            if not slot_id or not isinstance(after, dict):
                return False
            slot = skill_slot_by_id.get(str(slot_id))
            if slot is None:
                return False
            if "current_power" in after:
                slot.current_power = self._optional_int(after.get("current_power"))
            if "current_energy_cost" in after:
                slot.current_energy_cost = self._optional_int(after.get("current_energy_cost"))
            slot.manual_override = bool(after.get("manual_override", True))
            return True

        if event.event_type in (BattleEventType.SWITCH_ELF, BattleEventType.TURN_START):
            changed = False
            for item in payload.get("trait_results", []):
                if item.get("field") != "current_power" or item.get("phase") != "entry":
                    continue
                slot = skill_slot_by_id.get(item.get("slot_id"))
                if slot and slot.skill_id == item.get("skill_id"):
                    slot.current_power = self._optional_int(item.get("after"))
                    changed = True
            return changed
        # 按原执行顺序读取已结算的值。只恢复原技能，避免串到借用或交换后的槽位。
        changed = False
        groups = []
        if event.event_type == BattleEventType.TURN_END:
            groups.append((payload.get("end_turn_skill_runtime_results"), None, None))
        if event.event_type in (
            BattleEventType.SKILL_USE, BattleEventType.DAMAGE, BattleEventType.COMBO_DAMAGE,
        ):
            runtime = payload.get("completion_runtime") or payload.get("skill_runtime")
            if isinstance(runtime, dict):
                groups.extend([
                    (runtime.get("response_success_listener_results"), None, None),
                    (runtime.get("hook_results"), runtime.get("slot_id"), event.skill_id),
                    (runtime.get("other_skill_use_listener_results"), None, None),
                    (runtime.get("charge_trait_results"), None, None),
                ])
            source_id = payload.get("action_event_id")
            source = self.db.get(BattleEvent, source_id) if source_id else event
            if (
                source and not source.is_voided and not source.deleted_at
                and source.battle_id == event.battle_id and source.skill_id == event.skill_id
                and source.actor_side == event.actor_side
                and source.actor_elf_id == event.actor_elf_id
            ):
                groups.append((payload.get("confirmed_defeat_growth"), None, None))
            groups.append((payload.get("damage_taken_runtime_listener_results"), None, None))
            # 奉献、正式分组与显式执行的技能槽变化只按当时结果恢复，不能再次运行规则。
            for result in [
                *payload.get("dedication_results", []),
                *payload.get("live_rule_results", []),
                *(payload.get("rule_execution") or {}).get("results", []),
            ]:
                if result.get("operation") != "modify_skill_slots":
                    continue
                for change in result.get("changed", []):
                    slot = skill_slot_by_id.get(change["slot_id"])
                    if not slot or slot.skill_id != change["skill_id"]:
                        continue
                    for name, field in (("energy", "current_energy_cost"),
                                        ("power", "current_power"),
                                        ("cooldown", "cooldown_remaining")):
                        if change.get(name + "_before") != change.get(name + "_after"):
                            setattr(slot, field, change[name + "_after"])
                            changed = True
            groups.append(([
                item for item in payload.get("post_damage_effect_operation_results") or []
                if isinstance(item, dict) and item.get("defense_response_event_id")
            ], None, None))
        for items, source_slot, source_skill in groups:
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or item.get("status") != "executed":
                    continue
                slot = skill_slot_by_id.get(source_slot or item.get("slot_id"))
                skill_id = source_skill or item.get("listener_skill_id") or item.get("skill_id")
                if not slot or not skill_id or slot.skill_id != skill_id or "after" not in item:
                    continue
                field = item.get("field")
                if field in ("current_power", "current_energy_cost"):
                    setattr(slot, field, self._optional_int(item["after"]))
                    changed = True
        return changed

    @staticmethod
    def _apply_turn_start_slot_order(
        skill_slot_by_id: dict[str, BattleSkillSlot], event: BattleEvent
    ) -> bool:
        """按回合开始事件恢复传动后的槽位顺序。"""
        if event.event_type not in {
            BattleEventType.TURN_START.value,
            BattleEventType.TURN_END.value,
        }:
            return False
        payload = loads_json(event.payload_json, {}) or {}
        reports = payload.get("turn_start_transmission") if isinstance(payload, dict) else None
        if not isinstance(reports, list):
            return False
        changed = False
        for report in reports:
            if not isinstance(report, dict) or report.get("status") != "applied":
                continue
            if "input_slots" in report:
                changed |= slot_order_service.replay_report(skill_slot_by_id, report)
                continue
            order = report.get("final_order")
            if not isinstance(order, list):
                continue
            slots = [skill_slot_by_id.get(str(slot_id)) for slot_id in order]
            if any(slot is None for slot in slots):
                continue
            for position, slot in enumerate(slots):
                if slot is not None:
                    slot.slot_index = position
                    changed = True
        return changed

    def _apply_switch_event(
        self,
        battle: Battle,
        state_by_key: dict[tuple[str | None, str | None], BattleElfState],
        event: BattleEvent,
    ) -> bool:
        if event.event_type != BattleEventType.SWITCH_ELF.value:
            return False
        payload = loads_json(event.payload_json, {}) or {}
        side = event.target_side or event.actor_side
        elf_id = event.target_elf_id
        if isinstance(payload, dict):
            side = side or payload.get("side")
            elf_id = elf_id or payload.get("to_elf_id")
        if side not in {Side.SELF.value, Side.ENEMY.value} or not elf_id:
            return False

        found = False
        for (state_side, _), state in state_by_key.items():
            if state_side != side:
                continue
            state.is_active_elf = state.elf_id == elf_id
            if state.is_active_elf:
                state.last_switch_turn = event.turn_number
                found = True
            elif state.last_switch_turn == event.turn_number:
                state.last_switch_turn = None
        if not found:
            return False
        if side == Side.SELF.value:
            battle.self_active_elf_id = elf_id
        else:
            battle.enemy_active_elf_id = elf_id
        return True

    def _apply_panel_event(
        self,
        state_by_key: dict[tuple[str | None, str | None], BattleElfState],
        event: BattleEvent,
    ) -> bool:
        payload = loads_json(event.payload_json, {}) or {}
        if not isinstance(payload, dict):
            return False
        if event.event_type in (
            BattleEventType.RUNTIME_FORM_CHANGE.value,
            BattleEventType.SELF_BUILD_CHANGE.value,
        ):
            side = event.actor_side or payload.get("side")
            original_elf_id = event.actor_elf_id or payload.get("original_elf_id")
        else:
            # 萌化记录附在实际施加事件中，行动方不一定是退化目标。
            changes = [payload.get("leader_regression")]
            for key in ("effect_operation_results", "post_damage_effect_operation_results"):
                rows = payload.get(key)
                if isinstance(rows, list):
                    changes.extend(r.get("leader_regression") for r in rows if isinstance(r, dict))
            changed = False
            for change in changes:
                if not isinstance(change, dict) or change.get("reason") != "cute_after_leader":
                    continue
                target = state_by_key.get((change.get("side"), change.get("original_elf_id")))
                if (target and target.leader_form_id
                        and target.leader_form_id == change.get("leader_form_id")
                        and target.state_id == change.get("state_id")):
                    self._restore_form(target, change)
                    changed = True
            return changed
        state = state_by_key.get((side, original_elf_id))
        if state is None:
            return False

        if (event.event_type == BattleEventType.RUNTIME_FORM_CHANGE.value
                and payload.get("reason") == "leader_resonance"
                and payload.get("leader_form_id") == payload.get("effective_elf_id")):
            state.leader_form_id = payload.get("leader_form_id")
        return self._restore_form(
            state, payload, build_only=event.event_type == BattleEventType.SELF_BUILD_CHANGE.value
        )

    def _restore_form(
        self, state: BattleElfState, payload: dict, *, build_only: bool = False,
    ) -> bool:
        panel_after = payload.get("panel_after")
        if isinstance(panel_after, dict):
            state.panel_stats_json = dumps_json(panel_after)
        hp_after = payload.get("hp_after")
        if isinstance(hp_after, dict):
            current_hp_value = hp_after.get("current_hp_value")
            current_hp_percent = hp_after.get("current_hp_percent")
            state.current_hp_value = int(current_hp_value) if current_hp_value is not None else None
            state.current_hp_percent = (
                float(current_hp_percent) if current_hp_percent is not None else None
            )
        nature_id = payload.get("nature_id")
        if nature_id:
            state.nature_id = str(nature_id)
        individual = payload.get("individual_talent_distribution")
        if isinstance(individual, dict):
            state.individual_talent_distribution_json = dumps_json(individual)

        if build_only:
            return True
        effective_elf_id = payload.get("effective_elf_id")
        if effective_elf_id and str(effective_elf_id) != state.elf_id:
            elf = self.db.get(ElfDefinition, str(effective_elf_id))
            state.runtime_form_elf_id = str(effective_elf_id)
            state.runtime_form_elf_name = elf.elf_name if elf is not None else None
            state.runtime_form_avatar = elf.avatar if elf is not None else None
            state.runtime_form_reason = payload.get("reason")
        else:
            state.runtime_form_elf_id = None
            state.runtime_form_elf_name = None
            state.runtime_form_avatar = None
            state.runtime_form_reason = None
        return True

    def _apply_resource_event(
        self,
        state_by_key: dict[tuple[str | None, str | None], BattleElfState],
        resource: ResourceChangeEvent,
    ) -> bool:
        state = state_by_key.get((resource.target_side, resource.target_elf_id))
        if state is None:
            return False
        if resource.resource_type == "hp":
            return self._apply_hp_resource_event(state, resource)
        if resource.resource_type == "energy":
            return self._apply_energy_resource_event(state, resource)
        return False

    def _apply_hp_resource_event(
        self,
        state: BattleElfState,
        resource: ResourceChangeEvent,
    ) -> bool:
        if resource.value_type == "percent":
            if resource.after_value is not None:
                if (
                    not resource.manual_override
                    and resource.before_value is not None
                    and (max_hp := self._max_hp_from_state(state))
                ):
                    # 自动执行的百分比治疗/伤害把 after_value 记录为实际 HP，
                    # 而人工百分比校正的 after_value 表示百分比。不能混作同一单位。
                    state.current_hp_value = max(int(resource.after_value), 0)
                    state.current_hp_percent = self._clamp_percent(
                        state.current_hp_value / max_hp * 100
                    )
                else:
                    state.current_hp_percent = self._clamp_percent(resource.after_value)
            elif resource.change_type in {"damage", "consume"}:
                state.current_hp_percent = self._clamp_percent(
                    (state.current_hp_percent or 0) - resource.value
                )
            elif resource.change_type in {"heal", "gain", "add"}:
                state.current_hp_percent = self._clamp_percent(
                    (state.current_hp_percent or 0) + resource.value
                )
            else:
                return False
        else:
            if resource.after_value is not None:
                state.current_hp_value = max(int(resource.after_value), 0)
            elif state.current_hp_value is not None:
                value = int(resource.value)
                if resource.change_type in {"damage", "consume"}:
                    state.current_hp_value = max(state.current_hp_value - value, 0)
                elif resource.change_type in {"heal", "gain", "add"}:
                    state.current_hp_value = state.current_hp_value + value
                else:
                    return False
            else:
                return False
            max_hp = self._max_hp_from_state(state)
            if state.current_hp_value == 0:
                state.current_hp_percent = 0.0
            elif max_hp is not None:
                state.current_hp_percent = self._clamp_percent(
                    state.current_hp_value / max_hp * 100
                )
        state.is_defeated = state.current_hp_value == 0 or state.current_hp_percent == 0
        return True

    @staticmethod
    def _apply_energy_resource_event(
        state: BattleElfState,
        resource: ResourceChangeEvent,
    ) -> bool:
        if resource.after_value is not None:
            state.energy = max(int(resource.after_value), 0)
            return True
        value = int(resource.value)
        if resource.change_type in {"consume", "spend", "remove", "lose", "damage"}:
            state.energy = max((state.energy or 0) - value, 0)
            return True
        if resource.change_type in {"gain", "heal", "add"}:
            state.energy = recover_energy(state.energy or 0, value)
            return True
        return False

    def _apply_damage_fallback(
        self,
        state_by_key: dict[tuple[str | None, str | None], BattleElfState],
        damage_event: DamageEvent,
    ) -> bool:
        state = state_by_key.get((damage_event.defender_side, damage_event.defender_elf_id))
        if state is None or damage_event.hp_percent_after is None:
            return False
        state.current_hp_percent = self._clamp_percent(damage_event.hp_percent_after)
        state.is_defeated = state.current_hp_percent == 0
        return True

    def _apply_effect_change_event(
        self,
        effect_instances_by_id: dict[str, BattleEffectInstance],
        change: EffectChangeEvent,
        source_side: str | None,
    ) -> bool:
        if not change.effect_instance_id:
            return False
        instance = effect_instances_by_id.get(change.effect_instance_id)
        # 技能执行器的 stack 明确表示加层。保留当时实际增加量，不能把包含
        # 已作废来源的 layers_after 当作本次新层数。上限截断后为零仍是零，
        # 不读当前静态规则重算当时未实际获得的收益。其它变化继续保留事实语义。
        added_layers = (
            change.layers_after - change.layers_before
            if change.change_type == "stack" and change.reason == "skill_effect_operation"
            and change.layers_before is not None and change.layers_after is not None
            and change.layers_after >= change.layers_before else None
        )
        replayed_layers = (
            (instance.layers if instance and instance.is_active else 0) + added_layers
            if added_layers is not None else None
        )
        if instance is None and change.change_type in {
            "apply",
            "stack",
            "refresh",
            "switch_keep",
            "inherit",
            "weather_change",
            "weather_refresh",
            "settlement_apply",
        }:
            instance = self._create_replayed_effect_instance(change, source_side)
            if replayed_layers is not None:
                instance.layers = replayed_layers
            effect_instances_by_id[instance.instance_id] = instance
        if instance is None:
            return False

        if (change.effect_id or "").startswith((
            "effect_skill_next_attack_power_", "effect_trait_next_attack_power",
            "effect_web_ignore_resistance", "effect_force_field_once",
        )):
            instance.remaining_uses = 0 if self._effect_change_removes_instance(change) else 1
        if change.change_type in {
            "weather_tick", "weather_expire", "duration_tick", "duration_expire",
        }:
            if change.duration_after is None or not instance.is_active:
                return False
            instance.remaining_turns = change.duration_after
            instance.expire_turn = change.turn_number + 1 + change.duration_after
            instance.last_updated_turn = change.turn_number
            if not change.duration_after:
                instance.is_active = False
                instance.layers = 0
            return True
        if self._effect_change_removes_instance(change):
            instance.is_active = False
            instance.layers = max(int(change.layers_after or 0), 0)
            instance.last_updated_turn = change.turn_number
            return True

        instance.is_active = replayed_layers != 0
        if replayed_layers is not None:
            instance.layers = replayed_layers
        elif change.layers_after is not None:
            instance.layers = max(int(change.layers_after), 0)
        if change.duration_after is not None:
            instance.remaining_turns = change.duration_after
            instance.expire_turn = change.turn_number + change.duration_after
        instance.last_updated_turn = change.turn_number
        return True

    def _create_replayed_effect_instance(
        self,
        change: EffectChangeEvent,
        source_side: str | None,
    ) -> BattleEffectInstance:
        instance = BattleEffectInstance(
            instance_id=change.effect_instance_id,
            created_at=change.created_at,
            battle_id=change.battle_id,
            effect_id=change.effect_id,
            category=change.category or "unknown",
            owner_scope=change.owner_scope,
            owner_side=change.target_side,
            owner_elf_id=change.target_elf_id,
            owner_skill_slot_id=change.target_skill_slot_id,
            field_id="main" if change.owner_scope == "field" else None,
            source_side=source_side,
            source_elf_id=change.source_elf_id,
            source_skill_id=change.source_skill_id,
            source_event_id=change.battle_event_id,
            layers=max(int(change.layers_after or 1), 0),
            remaining_turns=change.duration_after,
            remaining_uses=None,
            is_active=not self._effect_change_removes_instance(change),
            applied_turn=change.turn_number,
            expire_turn=(
                change.turn_number + change.duration_after
                if change.duration_after is not None
                else None
            ),
            last_updated_turn=change.turn_number,
            recognition_source=change.source,
            recognition_confidence=change.recognition_confidence,
            manual_override=change.manual_override,
            notes=change.reason,
        )
        self.db.add(instance)
        return instance

    @staticmethod
    def _effect_change_removes_instance(change: EffectChangeEvent) -> bool:
        return change.change_type in {"remove", "switch_clear", "dispel"} or (
            change.layers_after is not None and change.layers_after <= 0
        )

    @staticmethod
    def _turn_number_after_event(event: BattleEvent, current_turn_number: int) -> int:
        payload = loads_json(event.payload_json, {}) or {}
        if isinstance(payload, dict):
            next_turn = payload.get("next_turn_number")
            if isinstance(next_turn, int):
                return next_turn
        return max(current_turn_number, event.turn_number)

    @staticmethod
    def _event_has_runtime_handler(event: BattleEvent) -> bool:
        if (event.event_type == BattleEventType.EFFECT_TRIGGER
                and loads_json(event.payload_json, {}).get("trigger_type") in {
                    "threat_watch", "step_choice", "burst",
                }):
            return True
        return event.event_type in {
            BattleEventType.SWITCH_ELF.value,
            BattleEventType.TURN_END.value,
            BattleEventType.TURN_START.value,
            BattleEventType.DAMAGE.value,
            BattleEventType.COMBO_DAMAGE.value,
            BattleEventType.HEAL.value,
            BattleEventType.ENERGY_CHANGE.value,
            BattleEventType.RUNTIME_FORM_CHANGE.value,
            BattleEventType.SELF_BUILD_CHANGE.value,
            BattleEventType.SKILL_SLOT_RUNTIME_CHANGE.value,
            "resource_change",
            BattleEventType.LEVEL_CHANGE.value,
            BattleEventType.MANA_SET.value,
        }

    def _ordered_events(
        self, battle_id: str, *, include_invalid: bool = False,
    ) -> list[BattleEvent]:
        """首发在前，回合末在后。只有明确填了行动序号的事件参与同阶段重排。"""
        statement = select(BattleEvent).where(BattleEvent.battle_id == battle_id)
        if not include_invalid:
            statement = statement.where(
                BattleEvent.is_voided.is_(False), BattleEvent.deleted_at.is_(None),
            )
        rows = list(self.db.scalars(statement.order_by(
            BattleEvent.turn_number,
            case(
                (BattleEvent.event_type == BattleEventType.TURN_START, 0),
                (BattleEvent.event_type == BattleEventType.TURN_END, 2),
                else_=1,
            ),
            BattleEvent.created_at,
        )).all())
        positions = defaultdict(list)
        for index, event in enumerate(rows):
            if event.action_order is not None and event.event_type not in (
                BattleEventType.TURN_START, BattleEventType.TURN_END,
            ):
                positions[event.turn_number].append(index)
        for indices in positions.values():
            ordered = sorted((rows[i] for i in indices), key=lambda row: row.action_order)
            for index, event in zip(indices, ordered, strict=True):
                rows[index] = event
        # 返场入场事实属于下一回合，但结算先于本回合状态。旧记录沿用原时序。
        by_id = {row.event_id: row for row in rows}
        moved: dict[str, int] = {}
        for row in rows:
            if row.event_type != BattleEventType.TURN_END:
                continue
            data = loads_json(row.payload_json, {}) or {}
            if not isinstance(data, dict) or not (data.get("end_turn_policy") or {}).get(
                "returns_first"
            ):
                continue
            for record in data.get("scheduled_returns", []):
                switch = by_id.get(record.get("switch_event_id"))
                if not switch or switch.event_type != BattleEventType.SWITCH_ELF:
                    continue
                moved[switch.event_id] = row.turn_number
                info = loads_json(switch.payload_json, {}) or {}
                for item in info.get("switch_in_settlement_events", []):
                    if key := item.get("battle_event_id"):
                        moved[key] = row.turn_number
        if moved:
            # 先把这些记录放回触发回合的实际发生时间，再让回合末汇总收尾。
            ordered = []
            groups = defaultdict(list)
            for row in rows:
                groups[moved.get(row.event_id, row.turn_number)].append(row)
            for turn in sorted(groups):
                batch = groups[turn]
                earlier = [e for e in batch if e.event_id in moved]
                rest = [e for e in batch if e.event_id not in moved]
                if earlier:
                    boundary = next(
                        (i for i, e in enumerate(rest) if e.event_type == BattleEventType.TURN_END
                         or e.created_at >= earlier[0].created_at), len(rest)
                    )
                    rest[boundary:boundary] = earlier
                ordered.extend(rest)
            return ordered
        return rows

    def _require_battle(self, battle_id: str) -> Battle:
        battle = self.db.get(Battle, battle_id)
        if battle is None or battle.deleted_at is not None:
            raise LookupError(f"战斗不存在：{battle_id}")
        return battle

    def _require_event(self, battle_id: str, event_id: str) -> BattleEvent:
        event = self.db.get(BattleEvent, event_id)
        if event is None or event.battle_id != battle_id:
            raise LookupError(f"事件不存在：{event_id}")
        return event

    @staticmethod
    def _max_hp_from_state(state: BattleElfState) -> int | None:
        panel = loads_json(state.panel_stats_json, {}) or {}
        if not isinstance(panel, dict):
            return None
        raw = panel.get("hp")
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _clamp_percent(value: float) -> float:
        return max(min(round(float(value), 4), 100.0), 0.0)
