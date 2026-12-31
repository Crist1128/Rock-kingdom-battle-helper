"""
伤害事件服务。

第一阶段只负责事实记录、快照绑定和公式占位返回。伤害观测会同步写入
敌方实时面板估计。
"""

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine import tactical
from app.battle_engine.completed_skill import (
    FEARLESS,
    GRAVITY_DEFLECT,
    INFECTION,
    SUN_GROWTH,
    completed_operation,
    infection_poison_mark,
)
from app.battle_engine.s6_catalog import reviewed
from app.calculation.attack_damage import POISON_ONLY_SKILL_ID, merge_power_modifiers
from app.calculation.damage_pipeline import calculate_formula
from app.calculation.formula_context import DamageFormulaContext, PanelStats
from app.calculation.levels import vulnerability
from app.calculation.rule_resolver import RuleResolver
from app.calculation.switch_events import turn_switches
from app.core.enums import BattleEventType, DamageDisplayType, EventSource
from app.inference.observation_event import ObservationEventInput
from app.inference.observation_types import ObservationType
from app.models.battle import Battle, BattleElfState, BattleSkillSlot
from app.models.effect import BattleEffectInstance, BattleEffectSnapshot
from app.models.event import BattleEvent, DamageEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.schemas.event import DamageEventCreate, DamageEventCreateResult
from app.services import mana_service, s6_morph_service, trait_service
from app.services.action_link_service import damage_origin
from app.services.battle_service import BattleService
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import current_ability
from app.services.estimate_service import EstimateService
from app.services.snapshot_service import SnapshotService
from app.services.turn_settlement_service import TurnSettlementService
from app.utils.json import dumps_json, loads_json


class DamageEventService:
    """伤害事件业务服务。"""

    def __init__(self, db: Session) -> None:
        self.db = db

    def create_damage_event(
        self,
        battle_id: str,
        payload: DamageEventCreate,
    ) -> DamageEventCreateResult:
        """
        创建伤害事件、状态快照并更新实时面板估计。

        处理顺序：
        1. 创建 BattleEvent；
        2. 创建事件发生瞬间的 BattleEffectSnapshot；
        3. 创建 DamageEvent；
        4. 构造 DamageFormulaContext；
        5. 调用伤害计算器，返回公式计算结果或占位状态；
        6. 可选更新防御方生命百分比。
        """
        battle_service = BattleService(self.db)
        battle = battle_service.require_battle(battle_id)
        turn_number = payload.turn_number if payload.turn_number is not None else battle.turn_number
        origin, previous_hits, already_drained = damage_origin(
            self.db, battle_id, turn_number, payload,
        )
        prior = loads_json(origin.payload_json, {}) if origin else {}
        if not isinstance(prior, dict):
            prior = {}
        total_damage = self._resolve_total_damage(payload)
        hp_percent_delta = self._resolve_hp_percent_delta(payload)
        effective_payload = payload.model_dump(mode="json")
        if origin:
            if payload.choices and effective_payload["choices"] != prior.get("choices"):
                raise ValueError("补录伤害不能改变原行动的技能选择")
            effective_payload["choices"] = prior.get("choices")
        status_rule = self._resolve_status_effect_rule(payload.effect_id)
        formula_type = payload.formula_type or "attack"
        if formula_type == "attack" and payload.skill_id == POISON_ONLY_SKILL_ID:
            if reviewed(self.db.get(SkillDefinition, payload.skill_id)) == "万毒鸩羽":
                raise ValueError("万毒鸩羽仅施加中毒和印记，请录入使用技能，无需录入伤害")
        effect_layers = payload.effect_layers or self._resolve_active_effect_layers(
            battle_id=battle_id,
            effect_id=payload.effect_id,
            target_side=payload.defender_side,
            target_elf_id=payload.defender_elf_id,
        )
        skill_element_type = payload.skill_element_type or self._status_rule_element_type(
            status_rule
        )
        effective_payload["formula_type"] = formula_type
        effective_payload["turn_number"] = turn_number
        if total_damage is not None:
            effective_payload["damage_dealt"] = total_damage
            effective_payload["computed_total_damage_value"] = total_damage
        if payload.effect_id:
            effective_payload["effect_id"] = payload.effect_id
        if effect_layers is not None:
            effective_payload["effect_layers"] = effect_layers
        if skill_element_type is not None:
            effective_payload["skill_element_type"] = skill_element_type
        status_percent_per_layer = self._status_rule_percent_per_layer(status_rule)
        if status_percent_per_layer is not None:
            effective_payload["status_percent_per_layer"] = float(status_percent_per_layer)
        status_uses_type_effectiveness = self._status_rule_uses_type_effectiveness(status_rule)
        if status_uses_type_effectiveness is not None:
            effective_payload["status_uses_type_effectiveness"] = status_uses_type_effectiveness
        connected = any(
            (d.get("damage_dealt") or 0) > 0
            and d.get("hit_result") not in ("blocked", "missed", "unknown")
            for d in previous_hits
        )
        if formula_type != "attack":
            # 异常、天气等伤害不关联或占用本回合防御。
            defense_context = {}
        elif previous_hits and not payload.defense_skill_id:
            # 同一出招的后续段沿用本次防御，不能消费下一次防御事件。
            defense_context = {
                k: v for k, v in previous_hits[0].items()
                if k.startswith("defense_response_") or k == "defense_skill_id"
            }
            for flag in ("response_attack_success", "response_defense_success",
                         "response_status_success"):
                value = getattr(payload, flag)
                defense_context[flag] = previous_hits[0].get(flag) if value is None else value
        else:
            defense_context = self._resolve_defense_response_context(
                battle_id=battle_id,
                turn_number=turn_number,
                defender_side=payload.defender_side,
                defender_elf_id=payload.defender_elf_id,
                explicit_defense_skill_id=payload.defense_skill_id,
                explicit_response_flags={
                    "response_attack_success": payload.response_attack_success,
                    "response_defense_success": payload.response_defense_success,
                    "response_status_success": payload.response_status_success,
                },
            )
        effective_payload.update(defense_context)
        condition_flags = self._resolve_condition_flags(
            battle_id=battle_id,
            turn_number=turn_number,
            payload=payload,
        )
        if condition_flags:
            effective_payload["condition_flags"] = condition_flags
            for key, value in condition_flags.items():
                effective_payload.setdefault(key, value)
        rule_payload = dict(effective_payload)
        if self._should_resolve_rules(rule_payload):
            rule_payload["resolve_rules"] = True

        battle_event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle_id,
            turn_number=turn_number,
            event_type=self._event_type_for(payload.damage_display_type),
            actor_side=payload.attacker_side,
            actor_elf_id=payload.attacker_elf_id,
            target_side=payload.defender_side,
            target_elf_id=payload.defender_elf_id,
            skill_id=payload.skill_id,
            skill_confirmed=payload.skill_confirmed,
            source=EventSource.MANUAL_INPUT.value,
            manual_override=True,
            payload_json=dumps_json(effective_payload),
            notes=payload.notes,
        )
        self.db.add(battle_event)
        self.db.flush()
        attack = formula_type == "attack" and payload.skill_confirmed and payload.skill_id
        independent = attack and not origin
        if attack:
            effective_payload["previous_hit_connected"] = connected
            effective_payload["action_event_id"] = (
                origin.event_id if origin else battle_event.event_id
            )
            if origin:
                for key in ("entry_context", "burst_eligibility", "entry_damage_bonus"):
                    if key in prior:
                        effective_payload[key] = prior[key]
                flags = prior.get("condition_flags") or {}
                for key in ("is_entry_turn", "burst_active", "burst_triggered",
                            "response_attack_success", "response_defense_success",
                            "response_status_success"):
                    if key in flags:
                        condition_flags[key] = flags[key]
                effective_payload["condition_flags"] = condition_flags
                rule_payload["condition_flags"] = condition_flags
            battle_event.action_order = origin.action_order if origin else None
            battle_event.payload_json = dumps_json(effective_payload)
        if independent:
            for flag in ("response_attack_success", "response_defense_success",
                         "response_status_success"):
                if (getattr(payload, flag) is not None
                        and not defense_context.get("defense_skill_id")):
                    condition_flags[flag] = getattr(payload, flag)
            effective_payload["condition_flags"] = condition_flags
            battle_service._enrich_skill_event_condition_flags(battle_event, effective_payload)
            battle_event.payload_json = dumps_json(effective_payload)
            # 缺失入场证据不应给历史反推添加三个推测的否定条件。
            rule_payload["condition_flags"] = {
                **condition_flags,
                **{k: v for k, v in effective_payload["condition_flags"].items() if v},
            }
        opened = s6_morph_service.open_responded_slot(
            self.db, battle_event, defense_context.get("defense_response_event_id"),
        ) if attack else None
        # 补录已完成的巧变招时，原槽可能已经恢复。不可因补录再次创建临时技能。
        if origin and any(
            op.get("operation") == "temporary_skill"
            for key in ("effect_operation_results", "post_damage_effect_operation_results")
            for op in prior.get(key) or []
        ):
            observed_skill_slot = {k: v for k, v in prior["skill_runtime"].items()
                                   if k in ("slot_id", "current_power", "skill_id")}
        else:
            observed_skill_slot = battle_service.ensure_observed_skill_slot(battle_event)
        if observed_skill_slot:
            effective_payload["skill_runtime"] = observed_skill_slot
            battle_event.payload_json = dumps_json(effective_payload)

        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle_id=battle_id,
            turn_number=turn_number,
            source_event_id=battle_event.event_id,
            commit=False,
        )
        battle_event.snapshot_id = snapshot.snapshot_id

        damage_event = DamageEvent(
            event_id=f"damage_event_{uuid4().hex}",
            battle_id=battle_id,
            battle_event_id=battle_event.event_id,
            attacker_side=payload.attacker_side,
            attacker_elf_id=payload.attacker_elf_id,
            defender_side=payload.defender_side,
            defender_elf_id=payload.defender_elf_id,
            skill_id=payload.skill_id,
            damage_display_type=payload.damage_display_type.value,
            damage_value=total_damage,
            final_total_damage_value=payload.final_total_damage_value,
            per_hit_damage_value=payload.per_hit_damage_value,
            hit_count=payload.hit_count,
            computed_total_damage_value=self._computed_combo_total(payload),
            combo_count_source=payload.combo_count_source,
            combo_confidence=payload.combo_confidence,
            hp_percent_before=payload.hp_percent_before,
            hp_percent_after=payload.hp_percent_after,
            hp_percent_delta=hp_percent_delta,
            enemy_hp_percent_damage=payload.enemy_hp_percent_damage or hp_percent_delta,
            calculation_confidence=0.0,
            manual_override=True,
        )
        self.db.add(damage_event)
        self.db.flush()

        attacker_state = self._get_elf_state(
            battle_id=battle_id,
            side=payload.attacker_side,
            elf_id=payload.attacker_elf_id,
        )
        defender_state = self._get_elf_state(
            battle_id=battle_id,
            side=payload.defender_side,
            elf_id=payload.defender_elf_id,
        )
        defender_panel_stats = self._panel_stats_from_state(defender_state)
        # 变身前后的种族面板不能共享数值约束。保留伤害与快照，重放也不反推原形。
        enemy = attacker_state if payload.attacker_side == "enemy" else defender_state
        if (enemy and enemy.side == "enemy" and enemy.leader_form_id
                and enemy.runtime_form_elf_id == enemy.leader_form_id):
            payload = payload.model_copy(update={"sync_observation": False})
            effective_payload.update(
                sync_observation=False, estimate_skipped_reason="enemy_leader_form",
            )
            battle_event.payload_json = dumps_json(effective_payload)

        # 先记出招再补录伤害时，不能让使用后的成长反过来提高本招威力。
        formula_snapshot = snapshot
        frozen_slot = None
        if origin and origin.event_type == BattleEventType.SKILL_USE:
            key = prior.get("attack_snapshot_id")
            before = self.db.get(BattleEffectSnapshot, key) if key else None
            if (
                before and before.battle_id == battle_id
                and before.source_event_id == origin.event_id
            ):
                formula_snapshot = before
            runtime = prior.get("skill_runtime") or {}
            if runtime.get("status") == "resolved":
                frozen_slot = {
                    "slot_id": runtime.get("slot_id"),
                    "current_power": runtime.get("current_power"),
                    "current_energy_cost": runtime.get("base_runtime_energy_cost"),
                    "cooldown_remaining": runtime.get("cooldown_remaining"),
                    "source_event_id": origin.event_id,
                }
        context = DamageFormulaContext(
            battle_id=battle_id,
            damage_event_id=damage_event.event_id,
            battle_event_id=battle_event.event_id,
            snapshot_id=formula_snapshot.snapshot_id,
            formula_type=formula_type,
            attacker_side=payload.attacker_side,
            attacker_elf_id=payload.attacker_elf_id,
            defender_side=payload.defender_side,
            defender_elf_id=payload.defender_elf_id,
            skill_id=payload.skill_id,
            defense_skill_id=effective_payload.get("defense_skill_id"),
            response_attack_success=effective_payload.get("response_attack_success"),
            response_defense_success=effective_payload.get("response_defense_success"),
            response_status_success=effective_payload.get("response_status_success"),
            skill_element_type=skill_element_type,
            attacker_panel_stats=self._panel_stats_from_state(attacker_state),
            defender_panel_stats=defender_panel_stats,
            defender_max_hp=defender_panel_stats.hp if defender_panel_stats is not None else None,
            damage_display_type=payload.damage_display_type.value,
            effect_id=payload.effect_id,
            effect_layers=effect_layers or 1,
            status_percent_per_layer=status_percent_per_layer,
            status_uses_type_effectiveness=status_uses_type_effectiveness,
            observed_damage_value=total_damage,
            observed_hp_percent_delta=hp_percent_delta,
            snapshot_payload=loads_json(formula_snapshot.full_snapshot_json, []),
            notes=payload.notes,
        )
        frozen = prior.get("entry_damage_bonus") or {}
        entry_power = frozen.get("power_add", 0)
        context.entry_attack_percent = frozen.get("attack_up", 0)
        if independent and attacker_state and turn_number == battle.turn_number:
            skill = self.db.get(SkillDefinition, payload.skill_id)
            if skill and not skill.deleted_at:
                bonus = battle_service.entry_damage_bonus(
                    battle, attacker_state, skill, battle_event
                )
                frozen = bonus
                entry_power = bonus["power_add"]
                context.entry_attack_percent = bonus["attack_up"]
                effective_payload["entry_damage_bonus"] = bonus
                battle_event.payload_json = dumps_json(effective_payload)
        if not origin and turn_number == battle.turn_number:
            context.attacker_level = attacker_state.level if attacker_state else 60
            context.defender_level = defender_state.level if defender_state else 60
            if defender_state and formula_type in {"attack", "starfall"}:
                context.level_vulnerability = vulnerability(
                    current_ability(self.db, defender_state), defender_state.level,
                )
        if frozen.get("attacker_level"):
            context.attacker_level = frozen["attacker_level"]
            context.attacker_panel_stats = battle_service._panel_stats_from_json(
                dumps_json(frozen.get("actor_panel", {}))
            )
            if frozen.get("defender_id") == payload.defender_elf_id:
                context.defender_level = frozen.get("defender_level", 60)
                context.level_vulnerability = Decimal(frozen.get("level_vulnerability", "1"))
                context.defender_panel_stats = battle_service._panel_stats_from_json(
                    dumps_json(frozen.get("defender_panel", {}))
                )
                panel = context.defender_panel_stats
                context.defender_max_hp = panel.hp if panel else None
        elif origin or turn_number != battle.turn_number:
            if any(s and s.level != 60 for s in (attacker_state, defender_state)):
                context.unknown_factors.append("历史等级缺失，无法复原当时面板")
                payload = payload.model_copy(update={"sync_observation": False})
                effective_payload["sync_observation"] = False
        # 首领化后仍以原 ID 关联事件，实际克制和本系按当时有效形态。
        if frozen.get("actor_elements"):
            context.attacker_element_types = frozen["actor_elements"]
            if frozen.get("actor_panel"):
                context.attacker_panel_stats = PanelStats(**frozen["actor_panel"])
        if defender_state and defender_state.leader_form_id and turn_number == battle.turn_number:
            form = self.db.get(
                ElfDefinition, defender_state.runtime_form_elf_id or defender_state.elf_id,
            )
            context.defender_element_types = battle_service._element_types_from_definition(form)
        if frozen.get("wish_category"):
            context.skill_category = frozen["wish_category"]
            if payload.response_status_success is not None:
                rule_payload["response_status_success"] = payload.response_status_success
            elif "response_status_success" in (effective_payload.get("condition_flags") or {}):
                rule_payload["response_status_success"] = effective_payload["condition_flags"][
                    "response_status_success"
                ]
        context.unknown_factors.extend(frozen.get("trait_unknown", []))
        context.unknown_factors.extend(frozen.get("profile_unknown", []))
        context.rule_resolution_details["conditional_trait_stats"] = frozen.get(
            "conditional_trait_stats", []
        )
        context.rule_resolution_details["cost_power_add"] = frozen.get("cost_power_add")
        if attack:
            from app.services.live_rule_service import match

            original_group = ((prior.get("skill_runtime") or {}).get("live_rule") or {}).get(
                "group"
            ) if origin else None
            if independent and (selected := self.db.get(SkillDefinition, payload.skill_id)):
                if group := match(selected):
                    original_group = group[0]
            if original_group in {
                "attack_choice", "attack_response", "condition_followup", "situation",
            }:
                rule_payload["skill_response_rule"] = {}
                if original_group == "condition_followup":
                    context.rule_resolution_details["disable_skill_dynamic_power_rules"] = True
        context = RuleResolver(self.db).resolve_damage_context(
            context, rule_payload, frozen_slot=frozen_slot,
        )
        if "formation_power" in frozen:
            context.base_power = frozen["formation_power"]
        elif payload.skill_id and (
            skill_def := self.db.get(SkillDefinition, payload.skill_id)
        ) and skill_def.raw_description in tactical.REPLACE_POWER:
            context.base_power = None
            context.unknown_factors.append("缺少出招时的技能槽信息")
        skill_modifier = {"items": []}
        if formula_type == "attack" and payload.skill_id:
            slot_id = (
                observed_skill_slot.get("slot_id")
                if isinstance(observed_skill_slot, dict)
                else None
            )
            skill_modifier = battle_service._skill_power_modifier_from_effects(
                context,
                context.snapshot_payload,
                str(slot_id or ""),
            )
            merge_power_modifiers(
                context, skill_modifier, trait_service.power_multiplier(frozen),
                Decimal(str(entry_power)),
            )
            hit_rule_detail = context.rule_resolution_details.get("hit_rule", {})
            hit_rule_source = (
                hit_rule_detail.get("source")
                if isinstance(hit_rule_detail, dict)
                else None
            )
            if hit_rule_source not in {"manual_payload", "auto_effect_prefill"}:
                context.hit_count = max(
                    int(
                        Decimal(
                            str(
                                int(context.hit_count or 1)
                                + int(skill_modifier["hit_count_delta"])
                                + frozen.get("trait_hits", 0)
                            )
                        )
                        * Decimal(
                            str(skill_modifier.get("hit_count_multiplier") or "1")
                        )
                    ),
                    1,
                )
            frozen_runtime = prior.get("skill_runtime") or {}
            # 分组切换后补录成长技能伤害，仍按原出招时的总段数。手录优先。
            if (origin and origin.event_type == BattleEventType.SKILL_USE
                    and (frozen_runtime.get("live_rule") or {}).get("group") == "growth"
                    and hit_rule_source not in {"manual_payload", "auto_effect_prefill"}
                    and frozen_runtime.get("effective_hit_count")):
                context.hit_count = frozen_runtime["effective_hit_count"]
                context.rule_resolution_details["hit_rule"] = {
                    **(frozen_runtime.get("hit_rule") or {}), "source": "skill_runtime",
                    "hit_count": context.hit_count,
                }
            frozen_fixed_hit_count = frozen_runtime.get("trait_fixed_hit_count")
            fixed_hit_count = (
                frozen_fixed_hit_count
                if origin and origin.event_type == BattleEventType.SKILL_USE
                and isinstance(frozen_fixed_hit_count, dict)
                else battle_service._trait_fixed_hit_count(battle_event.battle_id)
            )
            if fixed_hit_count["status"] == "resolved":
                context.hit_count = int(fixed_hit_count["hit_count"])
                context.rule_resolution_details["trait_fixed_hit_count"] = fixed_hit_count
            elif fixed_hit_count["status"] == "conflict":
                context.unknown_factors.append("fixed_hit_count_trait_conflict")
                context.rule_resolution_details["trait_fixed_hit_count"] = fixed_hit_count
            if skill_modifier["items"]:
                context.rule_resolution_details["skill_modifier"] = skill_modifier["items"]
        if payload.hit_index:
            # 该笔观测只表示一段。总段数仍保存在原始事件，用于关联和整招完成校验。
            context.hit_count = 1
            context.damage_display_type = DamageDisplayType.SINGLE_DAMAGE.value
        # 公式输入和状态快照已冻结。只补入本次释放时实际确认的威力，不改动原技能槽。
        damage_skill_runtime_result = (
            self._process_damage_skill_runtime_if_needed(battle_service, battle_event)
            if independent else None
        )
        release = (prior.get("skill_runtime") if origin else damage_skill_runtime_result) or {}
        live = release.get("live_rule") or {}
        if steps := release.get("s6_uses"):
            from app.services.live_rule_service import apply_followup

            index = payload.skill_use_index
            if index:
                context.rule_resolution_details["skill_use_index"] = index
            step = steps[(index or 1) - 1]
            unknown = list(step["unknown"])
            if not index and any(
                row["current_attack"] != step["current_attack"] or row["hits"] != step["hits"]
                for row in steps[1:]
            ):
                unknown.append("各次共鸣威力或段数不同，请指定第几次使用")
            if unknown and (context.display_power is None or not index and len(steps) > 1):
                context.unknown_factors.extend(unknown)
                context.base_power = None
                payload = payload.model_copy(update={"sync_observation": False})
                effective_payload.update(sync_observation=False,
                                         estimate_skipped_reason="followup_condition_unknown")
                battle_event.payload_json = dumps_json(effective_payload)
            else:
                if context.display_power is None:
                    apply_followup(context, step)
                if (not payload.hit_index and (context.rule_resolution_details.get("hit_rule")
                        or {}).get("source") not in {"manual_payload", "auto_effect_prefill"}):
                    context.hit_count = step["hits"]
        if live.get("group") in {
            "attack_choice", "attack_response", "condition_followup", "situation",
        }:
            from app.calculation.attack_damage import apply_current_attack

            step = live
            followup = live["group"] == "condition_followup"
            if followup and (uses := live.get("uses")):
                if payload.skill_use_index is not None:
                    step = uses[payload.skill_use_index - 1]
                    context.rule_resolution_details["skill_use_index"] = payload.skill_use_index
                elif any(u.get("unknown") or u.get("current_attack") != uses[0]["current_attack"]
                         for u in uses[1:]):
                    step = {"unknown": ["多次使用的威力不同或未确认，请指定第几次使用"]}
                else:
                    step = uses[0]
            if step.get("unknown") and context.display_power is None:
                context.unknown_factors.extend(step["unknown"])
                context.base_power = None
                payload = payload.model_copy(update={"sync_observation": False})
                effective_payload.update(sync_observation=False, estimate_skipped_reason=(
                    "followup_condition_unknown" if followup else "attack_choice_unknown"
                ))
                battle_event.payload_json = dumps_json(effective_payload)
            elif step.get("current_attack") and context.display_power is None:
                if followup:
                    from app.services.live_rule_service import apply_followup

                    apply_followup(context, step)
                else:
                    apply_current_attack(context, step["current_attack"])
        charge = release.get("charge") or {}
        missing_source = charge.get("phase") == "charge_source_unknown"
        if missing_source:
            context.unknown_factors.append("未记录准备或免蓄力来源")
            context.base_power = None
        overridden = release.get("current_power") is not None
        if (not overridden and live.get("group") == "charge" and live.get("power") is not None):
            context.base_power = live["power"]
            context.rule_resolution_details["charge_power"] = dict(
                power=live["power"], source=(charge.get("context") or {}).get(
                    "received_attack_power"
                ),
            )
        missing_power = (not overridden and live.get("group") == "charge"
                         and bool(live.get("unknown")))
        if missing_power:
            context.unknown_factors.extend(live["unknown"])
            context.base_power = None
        if missing_source or missing_power:
            payload = payload.model_copy(update={"sync_observation": False})
            effective_payload.update(sync_observation=False, estimate_skipped_reason=(
                "charge_source_unknown" if missing_source else "charge_power_unknown"
            ))
            battle_event.payload_json = dumps_json(effective_payload)
        if (attack and context.display_power is None and context.base_power is None
                and payload.skill_id in {"rocom_skill_40114f9d10", "rocom_skill_233d5daeb3",
                                         "rocom_skill_7b27f700bc", "rocom_skill_90d9698ef6"}):
            context.unknown_factors.append("本次实战威力未确认")
            payload = payload.model_copy(update={"sync_observation": False})
            effective_payload.update(sync_observation=False,
                                     estimate_skipped_reason="unconfirmed_power")
            battle_event.payload_json = dumps_json(effective_payload)
        damage_event.formula_context_json = dumps_json(context)
        damage_result = calculate_formula(context)
        damage_event.calculation_confidence = damage_result.confidence
        if damage_skill_runtime_result:
            if (
                isinstance(observed_skill_slot, dict)
                and observed_skill_slot.get("slot_created") is True
            ):
                damage_skill_runtime_result["slot_created"] = True
            effective_payload["skill_runtime"] = damage_skill_runtime_result
        pending = (
            origin and origin.event_type != BattleEventType.SKILL_USE
            and prior.get("hit_index") == 1 and payload.hit_index == payload.hit_count
            and payload.hit_index and payload.hit_index > 1
        )
        finish = damage_skill_runtime_result or (prior.get("skill_runtime") if pending else None)
        if finish:
            if pending and not missing_source:
                battle_service._finish_slot_hooks(battle_event, finish)
                effective_payload["completion_runtime"] = {
                    key: finish[key] for key in (
                        "slot_id", "skill_id", "hook_results", "response_success_listener_results",
                        "other_skill_use_listener_results", "live_rule",
                    ) if key in finish
                }
            if consumed := finish.get("consumed_skill_modifier_effects"):
                effective_payload["consumed_skill_modifier_effects"] = consumed
            changes = []
            battle_service.finish_skill_triggers(battle_event, effective_payload, finish, changes)
            if changes:
                effective_payload["effect_operation_results"] = changes
            battle_event.payload_json = dumps_json(effective_payload)
        estimate_observation_results = self._process_estimate_observations(
            damage_event=damage_event,
            payload=payload,
            context=context,
            total_damage=total_damage,
            hp_percent_delta=hp_percent_delta,
        )
        inference_result = {
            "status": damage_result.status,
            "damage_event_id": damage_event.event_id,
            "estimate_updated": bool(estimate_observation_results),
            "confidence": damage_result.confidence,
            "missing_parts": damage_result.missing_parts,
            "message": damage_result.message,
        }
        if estimate_observation_results:
            inference_result = {
                **inference_result,
                "estimate_observation_results": estimate_observation_results,
            }
        self._create_resource_change_for_damage(
            battle_id=battle_id,
            battle_event_id=battle_event.event_id,
            payload=payload,
            total_damage=total_damage,
            hp_percent_delta=hp_percent_delta,
        )
        # 受击与出招是两个不同事实。即使技能使用已录入，实际伤害仍可触发受击特性。
        if (
            formula_type == "attack" and payload.skill_confirmed and payload.skill_id
            and turn_number == battle.turn_number and defender_state and attacker_state
            and defender_state.is_active_elf and attacker_state.is_active_elf
            and defender_state.side != attacker_state.side and (total_damage or 0) > 0
            and payload.hit_result not in {"blocked", "missed", "unknown"}
            and payload.skill_completion not in {"interrupted", "unknown"}
        ):
            if (
                origin and origin.event_type == BattleEventType.SKILL_USE
                and (effective_payload.get("condition_flags") or {}).get(
                    "post_damage_defeat_condition"
                ) is True
                and (prior.get("condition_flags") or {}).get("post_damage_defeat_condition")
                is not True
                and not any(hit.get("confirmed_defeat_results") for hit in previous_hits)
            ):
                # 仅补录出招时未知的击败事实，不能重跑其它使用后效果。
                changes = trait_service.trigger(
                    self.db, battle_event, attacker_state, "confirmed_defeat",
                    defeated_opponent=True,
                )
                if changes:
                    effective_payload["confirmed_defeat_results"] = changes
                    battle_event.payload_json = dumps_json(effective_payload)
                skill = self.db.get(SkillDefinition, payload.skill_id)
                source_slot = self.db.get(
                    BattleSkillSlot, (prior.get("skill_runtime") or {}).get("slot_id"),
                ) if (prior.get("skill_runtime") or {}).get("slot_id") else None
                if (
                    skill and ((skill.raw_description or "").strip() == SUN_GROWTH
                               or reviewed(skill) == "流星火雨")
                    and source_slot and source_slot.skill_id == skill.skill_id
                    and not source_slot.deleted_at
                    and not any(hit.get("confirmed_defeat_growth") for hit in previous_hits)
                ):
                    growth = battle_service._apply_executable_skill_runtime_hooks(
                        battle_event, skill, source_slot,
                    )
                    effective_payload["confirmed_defeat_growth"] = [
                        dict(row, slot_id=source_slot.slot_id, skill_id=skill.skill_id)
                        for row in growth
                    ]
                    battle_event.payload_json = dumps_json(effective_payload)
            hits = 1 if payload.hit_index else payload.hit_count
            if payload.damage_display_type == DamageDisplayType.SINGLE_DAMAGE and not hits:
                hits = 1
            if hits and 0 < hits <= 999:
                if (not missing_source and context.type_multiplier > 1
                    and "type_multiplier" in context.rule_resolution_details):
                    rewards = trait_service.super_effective(
                        self.db, battle_event, attacker_state, hits,
                    )
                    if rewards:
                        effective_payload.setdefault("trait_results", []).extend(rewards)
                        battle_event.payload_json = dumps_json(effective_payload)
                per_hit = total_damage if hits == 1 else payload.per_hit_damage_value
                if (hits > 1 and
                        payload.damage_display_type != DamageDisplayType.COMBO_REPEATED_DAMAGE):
                    per_hit = None
                # 直接分段录入保留每段状态，只复用出招时冻结的吸血条件。
                drain_snapshot = context.snapshot_payload
                if origin and origin.event_type != BattleEventType.SKILL_USE and origin.snapshot_id:
                    first = self.db.get(BattleEffectSnapshot, origin.snapshot_id)
                    if (first and first.battle_id == battle_id
                            and first.source_event_id == origin.event_id):
                        drain_snapshot = loads_json(first.full_snapshot_json, [])
                frozen_runtime = (
                    prior.get("skill_runtime") if origin else damage_skill_runtime_result
                )
                dedication = (frozen_runtime or {}).get("dedication_bonus") or {}
                drained = [] if already_drained or missing_source else trait_service.drain(
                    self.db, battle_event, attacker_state, per_hit, hits,
                    snapshot=drain_snapshot, rain_drain=frozen.get("rain_drain") is True,
                    skill_drain=frozen.get("skill_drain", 0),
                    dedication_drain=dedication.get("lifesteal_percent", 0),
                )
                if drained:
                    effective_payload.setdefault("trait_results", []).extend(drained)
                    battle_event.payload_json = dumps_json(effective_payload)
                received = trait_service.trigger(
                    self.db, battle_event, defender_state, "received", hits=hits,
                    first_hit=not connected,
                )
                if received:
                    effective_payload["received_trait_results"] = received
                    battle_event.payload_json = dumps_json(effective_payload)
        was_defeated = defender_state.is_defeated if defender_state else False
        survival = self._update_defender_hp_state(battle, payload, total_damage)
        if survival:
            effective_payload["lethal_survival"] = survival
            battle_event.payload_json = dumps_json(effective_payload)
        infection_results = self._resolve_infection_poison_mark(
            battle_event=battle_event,
            payload=payload,
            defender_state=defender_state,
            was_defeated=was_defeated,
            formula_type=formula_type,
            damage_value=total_damage,
        )
        if infection_results:
            effective_payload["infection_poison_mark_results"] = infection_results
            battle_event.payload_json = dumps_json(effective_payload)
        if defender_state and turn_number == battle.turn_number:
            # 手录异常伤害仅在本事件回复，回合末跳过已记录的段。
            if formula_type == "status":
                rewards = trait_service.status_drain(
                    self.db, battle_event, battle, defender_state, payload.effect_id, total_damage,
                )
                if rewards:
                    effective_payload.setdefault("trait_results", []).extend(rewards)
                    battle_event.payload_json = dumps_json(effective_payload)
            mana_service.record_defeat(
                self.db, battle_event, defender_state, was_defeated,
                direct=formula_type == "attack" and not payload.effect_id,
                attacker=attacker_state,
            )
            effective_payload.update(loads_json(battle_event.payload_json, {}))
            TurnSettlementService(self.db).check_freeze(battle_event, defender_state)
        if attack and "type_multiplier" in context.rule_resolution_details:
            effective_payload["condition_flags"].setdefault(
                "damage_resisted", context.type_multiplier < 1
            )
            battle_event.payload_json = dumps_json(effective_payload)
        damage_taken_runtime_listener_results = battle_service.apply_damage_taken_runtime_listeners(
            battle_event=battle_event,
            defender_side=payload.defender_side,
            defender_elf_id=payload.defender_elf_id,
            damage_value=total_damage,
        )
        if damage_taken_runtime_listener_results:
            effective_payload["damage_taken_runtime_listener_results"] = (
                damage_taken_runtime_listener_results
            )
            battle_event.payload_json = dumps_json(effective_payload)
        executor = EffectOperationExecutor(self.db)
        post_damage_operation_results = (
            # 本次出招已由正式分组接管，关联补录即使切回旧版也不再运行旧后置操作。
            [] if missing_source or live or release.get("s6_effects")
            else executor.execute_for_damage_event(battle_event)
        )
        defense_id = defense_context.get("defense_skill_id")
        if (
            formula_type == "attack" and defense_id and defender_state
            and defender_state.is_active_elf and turn_number == battle.turn_number
            and defense_context.get("response_attack_success") is True
            and payload.hit_result not in ("missed", "unknown")
            and payload.skill_completion not in ("unknown", "interrupted")
        ):
            defense = self.db.get(SkillDefinition, defense_id)
            if defense and not defense.deleted_at:
                if not previous_hits and defense_context.get("defense_response_event_id"):
                    post_damage_operation_results.extend(self._complete_defense_response(
                        battle_event, defense, defense_context["defense_response_event_id"],
                        defender_state, battle_service,
                    ))
                if (defense.raw_description or "").strip() == FEARLESS:
                    post_damage_operation_results.extend(executor.execute_operations_for_event(
                        battle_event,
                        [dict(op_type="heal_from_damage_reduced", target="target_side")],
                    ))
        if opened:
            post_damage_operation_results.extend(s6_morph_service.close_responded_slot(opened))
        if post_damage_operation_results:
            effective_payload.update(loads_json(battle_event.payload_json, {}))
            effective_payload["post_damage_effect_operation_results"] = (
                post_damage_operation_results
            )
            battle_event.payload_json = dumps_json(effective_payload)
        post_settlement_events = []
        if formula_type == "attack" and not payload.effect_id:
            post_settlement_events = TurnSettlementService(self.db).settle_post_attack(
                battle=battle,
                turn_number=turn_number,
                trigger_battle_event_id=battle_event.event_id,
                attacker_side=payload.attacker_side,
                attacker_elf_id=payload.attacker_elf_id,
                defender_side=payload.defender_side,
                defender_elf_id=payload.defender_elf_id,
                trigger_skill_id=payload.skill_id,
            )

        self.db.commit()
        self.db.refresh(battle_event)
        self.db.refresh(damage_event)
        return DamageEventCreateResult(
            battle_event=battle_event,
            damage_event=damage_event,
            snapshot_id=snapshot.snapshot_id,
            inference_result=inference_result,
            post_settlement_events=post_settlement_events,
        )

    def _resolve_infection_poison_mark(
        self,
        *,
        battle_event: BattleEvent,
        payload: DamageEventCreate,
        defender_state: BattleElfState | None,
        was_defeated: bool,
        formula_type: str,
        damage_value: int | None,
    ) -> list[dict]:
        """在直接击败结算时消费感染病事实，结果写在触发伤害事件内。"""
        if (
            not payload.skill_confirmed
            or not payload.skill_id
            or formula_type != "attack"
            or damage_value is None
            or damage_value <= 0
            or payload.skill_completion in {"interrupted", "unknown"}
            or (payload.hit_index is not None and payload.hit_index != payload.hit_count)
            or defender_state is None
            or was_defeated
            or not defender_state.is_defeated
            or not payload.defender_side
            or not payload.defender_elf_id
        ):
            return []
        skill = self.db.get(SkillDefinition, payload.skill_id)
        if skill is None or skill.deleted_at or (skill.raw_description or "").strip() != INFECTION:
            return []
        poison_instances = self.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == battle_event.battle_id,
                BattleEffectInstance.effect_id == "effect_poison",
                BattleEffectInstance.owner_scope == "elf",
                BattleEffectInstance.owner_side == payload.defender_side,
                BattleEffectInstance.owner_elf_id == payload.defender_elf_id,
                BattleEffectInstance.is_active.is_(True),
                BattleEffectInstance.deleted_at.is_(None),
            )
        ).all()
        poison_layers = sum(instance.layers for instance in poison_instances)
        operation = infection_poison_mark(
            skill.raw_description.strip(), defeated=True, poison_layers=poison_layers,
        )
        if operation is None:
            return []
        poison_definition = self.db.get(EffectDefinition, "effect_poison")
        mark_definition = self.db.get(EffectDefinition, "effect_poison_mark")
        if (
            poison_definition is None
            or poison_definition.deleted_at
            or mark_definition is None
            or mark_definition.deleted_at
            or mark_definition.owner_scope != "side"
        ):
            return [{
                "status": "unknown",
                "operation": "infection_poison_mark",
                "reason": "poison_or_side_mark_definition_missing",
                "requested_layers": poison_layers,
            }]
        executor = EffectOperationExecutor(self.db)
        clear_result = executor.execute_operations_for_event(
            battle_event,
            [dict(
                op_type="clear_effect_layers",
                target="target_side",
                selected_effect_instance_layers=[
                    {"instance_id": item.instance_id, "layers": item.layers}
                    for item in poison_instances
                ],
            )],
        )
        if not clear_result or clear_result[0].get("status") != "executed":
            return clear_result
        mark_result = executor.execute_operations_for_event(battle_event, [operation])
        return [*clear_result, *mark_result]

    def _complete_defense_response(
        self, event: BattleEvent, skill: SkillDefinition, source: str,
        defender: BattleElfState, service: BattleService,
    ) -> list[dict]:
        """防御先记、应对后确认时，只补首次确认的分支，不重复扣费或改写原事件。"""
        original = self.db.get(BattleEvent, source)
        if (not original or original.is_voided or original.deleted_at
                or original.skill_id != skill.skill_id or original.actor_elf_id != defender.elf_id
                or original.actor_side != defender.side or original.battle_id != event.battle_id
                or not defender.is_active_elf or defender.is_defeated):
            return []
        prior = loads_json(original.payload_json, {})
        flags = prior.get("condition_flags") or {}
        if (prior.get("completed_use") and reviewed(skill) == "玻璃珠"
                and flags.get("response_attack_success") is not False
                and not any(op.get("operation") == "temporary_skill"
                            for op in prior.get("effect_operation_results", []))):
            from app.services.s6_morph_service import BEAM, replace
            from app.services.s6_skill_service import opponent

            target = opponent(self.db, service.require_battle(event.battle_id), defender.side)
            if target and target.elf_id == event.actor_elf_id:
                return replace(service, event, target, event.skill_id, BEAM)
        if not prior.get("completed_use") or flags.get("response_attack_success") is not None:
            return []
        text = (skill.raw_description or "").strip()
        context = BattleEvent(
            event_id=event.event_id, battle_id=event.battle_id, turn_number=event.turn_number,
            event_type=event.event_type, actor_side=defender.side, actor_elf_id=defender.elf_id,
            target_side=event.actor_side, target_elf_id=event.actor_elf_id,
            skill_id=skill.skill_id, skill_confirmed=True,
            payload_json=dumps_json(dict(condition_flags={"response_attack_success": True})),
        )
        changes = []
        live = (prior.get("skill_runtime") or {}).get("live_rule") or {}
        if live.get("pending_attack_response"):
            from app.services.live_rule_service import execute_frozen

            confirmed = dict(live, operations=live["pending_attack_response"])
            for _ in range(prior["completed_use"]["count"]):
                changes.extend(execute_frozen(
                    EffectOperationExecutor(self.db), context, prior, confirmed,
                ))
        elif (frozen := (prior.get("skill_runtime") or {}).get("s6_effects")) and (
            frozen[0]["name"] in {"毛线团", "力场护盾", "结网"}
        ):
            from app.services.s6_skill_service import execute

            for facts in frozen:
                changes.extend(execute(
                    EffectOperationExecutor(self.db), context, prior, dict(facts, trigger=True),
                ))
        elif text == FEARLESS:
            key = (prior.get("skill_runtime") or {}).get("slot_id")
            slot = self.db.get(BattleSkillSlot, key) if key else None
            if slot and slot.skill_id == skill.skill_id and not slot.deleted_at:
                changes.extend(dict(item, slot_id=key, skill_id=skill.skill_id)
                               for item in service._apply_executable_skill_runtime_hooks(
                                   context, skill, slot,
                               ))
        elif op := completed_operation(text, {}):
            if op.get("condition") == "response_attack_success":
                changes.extend(EffectOperationExecutor(self.db).execute_operations_for_event(
                    context, [op],
                ))
        if text == GRAVITY_DEFLECT:
            from app.services.turn_settlement_service import TurnSettlementService

            changes.extend(TurnSettlementService(self.db).settle_response_starfall(
                battle=self.db.get(Battle, event.battle_id),
                turn_number=event.turn_number,
                trigger_battle_event_id=event.event_id,
                actor_side=defender.side,
                actor_elf_id=defender.elf_id,
                target_side=event.actor_side,
                target_elf_id=event.actor_elf_id,
                trigger_skill_id=skill.skill_id,
            ))
        if not any(flags.get("response_" + kind + "_success") for kind in ("defense", "status")):
            changes.extend(trait_service.trigger(
                self.db, context, defender, "after_use", response=True,
                category=skill.battle_category, response_only=True,
            ))
        return [dict(row, defense_response_event_id=source) for row in changes]

    def _process_damage_skill_runtime_if_needed(
        self,
        battle_service: BattleService,
        battle_event: BattleEvent,
    ) -> dict | None:
        """
        伤害事件也代表一次攻击技能使用。

        公式计算必须基于事件发生瞬间的快照，因此这里放在本次伤害结算之后再处理
        技能槽扣能、使用后威力/能耗钩子、以及“使用其他同系技能”监听，确保只影响
        后续面板预览，不污染本次伤害计算。
        """
        if battle_event.skill_id is None or not battle_event.skill_confirmed:
            return None
        result = battle_service._process_skill_runtime(battle_event)
        if isinstance(result, dict):
            result.setdefault("record_source", "damage_event")
        return result

    @staticmethod
    def _resolve_total_damage(payload: DamageEventCreate) -> int | None:
        """根据伤害显示类型得出总伤害。"""
        if payload.damage_display_type == DamageDisplayType.SINGLE_DAMAGE:
            return payload.damage_value
        if payload.damage_display_type == DamageDisplayType.VISUAL_TOTAL_DAMAGE:
            return payload.final_total_damage_value
        if payload.damage_display_type == DamageDisplayType.COMBO_REPEATED_DAMAGE:
            return DamageEventService._computed_combo_total(payload)
        return payload.damage_value

    @staticmethod
    def _computed_combo_total(payload: DamageEventCreate) -> int | None:
        """连击伤害由单段伤害 × 次数计算得出。"""
        if payload.damage_display_type != DamageDisplayType.COMBO_REPEATED_DAMAGE:
            return None
        if payload.per_hit_damage_value is None or payload.hit_count is None:
            return None
        if payload.hit_index:
            return payload.per_hit_damage_value
        return payload.per_hit_damage_value * payload.hit_count

    @staticmethod
    def _resolve_hp_percent_delta(payload: DamageEventCreate) -> float | None:
        """根据前后生命百分比计算扣血百分比。"""
        if payload.hp_percent_before is None or payload.hp_percent_after is None:
            return payload.enemy_hp_percent_damage
        return round(payload.hp_percent_before - payload.hp_percent_after, 4)

    def _resolve_status_effect_rule(self, effect_id: str | None) -> dict:
        """读取状态结算规则，用于手动录入状态伤害时补全属性和百分比。"""
        if not effect_id:
            return {}
        definition = self.db.get(EffectDefinition, effect_id)
        if definition is None or definition.deleted_at is not None:
            return {}
        resource_rule = loads_json(definition.resource_modifier_json, {})
        return resource_rule if isinstance(resource_rule, dict) else {}

    def _resolve_active_effect_layers(
        self,
        *,
        battle_id: str,
        effect_id: str | None,
        target_side: str | None,
        target_elf_id: str | None,
    ) -> int | None:
        """未手动指定层数时，从目标身上或目标队伍侧当前生效状态读取层数。"""
        if not effect_id or not target_side:
            return None
        from app.models.effect import BattleEffectInstance

        base_conditions = [
            BattleEffectInstance.battle_id == battle_id,
            BattleEffectInstance.effect_id == effect_id,
            BattleEffectInstance.is_active.is_(True),
            BattleEffectInstance.owner_side == target_side,
        ]
        if target_elf_id:
            elf_instance = self.db.scalars(
                select(BattleEffectInstance)
                .where(
                    *base_conditions,
                    BattleEffectInstance.owner_scope == "elf",
                    BattleEffectInstance.owner_elf_id == target_elf_id,
                )
                .order_by(BattleEffectInstance.created_at.desc())
            ).first()
            side_instance = self.db.scalars(
                select(BattleEffectInstance)
                .where(*base_conditions, BattleEffectInstance.owner_scope == "side")
                .order_by(BattleEffectInstance.created_at.desc())
            ).first()
            instance = elf_instance or side_instance
        else:
            instance = self.db.scalars(
                select(BattleEffectInstance)
                .where(*base_conditions)
                .order_by(BattleEffectInstance.created_at.desc())
            ).first()
        return int(instance.layers) if instance is not None and instance.layers else None

    @staticmethod
    def _status_rule_element_type(resource_rule: dict) -> str | None:
        value = resource_rule.get("element_type")
        return str(value) if value is not None and str(value) else None

    @staticmethod
    def _status_rule_percent_per_layer(resource_rule: dict) -> Decimal | None:
        value = resource_rule.get("percent_per_layer")
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except Exception:
            return None

    @staticmethod
    def _status_rule_uses_type_effectiveness(resource_rule: dict) -> bool | None:
        value = resource_rule.get("uses_type_effectiveness")
        return bool(value) if value is not None else None

    @staticmethod
    def _resolve_value_damage_delta(payload: DamageEventCreate) -> int | None:
        """根据前后精确生命值计算伤害值。"""
        if payload.hp_value_before is None or payload.hp_value_after is None:
            return None
        return max(payload.hp_value_before - payload.hp_value_after, 0)

    @staticmethod
    def _event_type_for(display_type: DamageDisplayType) -> str:
        """根据显示类型选择通用事件类型。"""
        if display_type == DamageDisplayType.COMBO_REPEATED_DAMAGE:
            return BattleEventType.COMBO_DAMAGE.value
        return BattleEventType.DAMAGE.value

    @staticmethod
    def _should_resolve_rules(payload: dict) -> bool:
        """有技能或应对/防御上下文时启用规则解析，结果只进入实时估计上下文。"""
        if payload.get("formula_type") not in {None, "attack"}:
            return True
        return any(
            payload.get(key) is not None
            for key in (
                "effect_id",
                "skill_element_type",
                "skill_id",
                "defense_skill_id",
                "response_attack_success",
                "response_defense_success",
                "response_status_success",
                "condition_flags",
            )
        )

    def _resolve_condition_flags(
        self,
        *,
        battle_id: str,
        turn_number: int,
        payload: DamageEventCreate,
    ) -> dict[str, bool]:
        """合并手动条件和同回合可推断条件，供技能分支读取。"""
        result: dict[str, bool] = {}
        if isinstance(payload.condition_flags, dict):
            result.update(
                {
                    str(key): bool(value)
                    for key, value in payload.condition_flags.items()
                    if isinstance(key, str) and isinstance(value, bool)
                }
            )

        switched_sides = self._switched_sides_this_turn(
            battle_id=battle_id,
            turn_number=turn_number,
        )
        if "self" in switched_sides:
            result.setdefault("self_switched_this_turn", True)
        if "enemy" in switched_sides:
            result.setdefault("enemy_switched_this_turn", True)
        if payload.defender_side in switched_sides:
            result.setdefault("target_switched_this_turn", True)
            result.setdefault("defender_switched_this_turn", True)
        if payload.attacker_side in switched_sides:
            result.setdefault("actor_switched_this_turn", True)
        return result

    def _switched_sides_this_turn(self, *, battle_id: str, turn_number: int) -> set[str]:
        return {e.actor_side for e in turn_switches(self.db, battle_id, turn_number)}

    def _resolve_defense_response_context(
        self,
        *,
        battle_id: str,
        turn_number: int,
        defender_side: str | None,
        defender_elf_id: str | None,
        explicit_defense_skill_id: str | None,
        explicit_response_flags: dict[str, bool | None],
    ) -> dict:
        """从同回合已记录的防御动作推导本次伤害的防御/应对上下文。"""
        result: dict = {
            key: value for key, value in explicit_response_flags.items() if value is not None
        }
        if explicit_defense_skill_id:
            result["defense_skill_id"] = explicit_defense_skill_id
            result["defense_response_source"] = "manual_damage_payload"
            # 显式选择同一次玻璃珠时仍需关联原事件，避免漏换招或重复建槽。
            if reviewed(self.db.get(SkillDefinition, explicit_defense_skill_id)) != "玻璃珠":
                return result
        if defender_side is None or defender_elf_id is None:
            return result

        defense_event = self._find_latest_unconsumed_defense_event(
            battle_id=battle_id,
            turn_number=turn_number,
            defender_side=defender_side,
            defender_elf_id=defender_elf_id,
        )
        if (
            defense_event is None or defense_event.skill_id is None
            or (explicit_defense_skill_id and explicit_defense_skill_id != defense_event.skill_id)
        ):
            return result

        flags = loads_json(defense_event.payload_json, {}).get("condition_flags") or {}
        if type(flags.get("response_attack_success")) is bool:
            result.setdefault("response_attack_success", flags["response_attack_success"])
        result.update(
            self._infer_response_flags_from_defense_skill(
                defense_event.skill_id,
                existing_flags=result,
            )
        )
        result.update(
            {
                "defense_skill_id": defense_event.skill_id,
                "defense_response_source": (
                    "manual_damage_payload" if explicit_defense_skill_id
                    else "latest_same_turn_defense_skill_event"
                ),
                "defense_response_event_id": defense_event.event_id,
                "defense_response_action_order": defense_event.action_order,
            }
        )
        return result

    def _find_latest_unconsumed_defense_event(
        self,
        *,
        battle_id: str,
        turn_number: int,
        defender_side: str,
        defender_elf_id: str,
    ) -> BattleEvent | None:
        """查找同回合该防御方最近一次尚未被自动消费的防御技能事件。"""
        stmt = (
            select(BattleEvent)
            .where(
                BattleEvent.battle_id == battle_id,
                BattleEvent.turn_number == turn_number,
                BattleEvent.event_type == BattleEventType.SKILL_USE.value,
                BattleEvent.actor_side == defender_side,
                BattleEvent.actor_elf_id == defender_elf_id,
                BattleEvent.skill_id.is_not(None),
                BattleEvent.is_voided.is_(False),
                BattleEvent.deleted_at.is_(None),
            )
            .order_by(
                BattleEvent.action_order.desc().nullslast(),
                BattleEvent.created_at.desc(),
            )
        )
        for event in self.db.scalars(stmt).all():
            facts = loads_json(event.payload_json, {})
            if (not event.skill_confirmed
                    or facts.get("skill_completion") in ("interrupted", "unknown")):
                continue
            if not self._skill_has_defense_modifier(event.skill_id):
                continue
            if self._defense_event_already_consumed(
                battle_id=battle_id,
                turn_number=turn_number,
                defense_event=event,
                defender_side=defender_side,
                defender_elf_id=defender_elf_id,
            ):
                continue
            return event
        return None

    def _defense_event_already_consumed(
        self,
        *,
        battle_id: str,
        turn_number: int,
        defense_event: BattleEvent,
        defender_side: str,
        defender_elf_id: str,
    ) -> bool:
        """防御动作默认只自动套到下一次命中的伤害事件。"""
        stmt = select(BattleEvent).where(
            BattleEvent.battle_id == battle_id,
            BattleEvent.turn_number == turn_number,
            BattleEvent.target_side == defender_side,
            BattleEvent.target_elf_id == defender_elf_id,
            BattleEvent.event_type.in_(
                [BattleEventType.DAMAGE.value, BattleEventType.COMBO_DAMAGE.value,
                 BattleEventType.SKILL_USE.value]
            ),
            BattleEvent.is_voided.is_(False),
            BattleEvent.deleted_at.is_(None),
        )
        for event in self.db.scalars(stmt).all():
            payload = loads_json(event.payload_json, {})
            if isinstance(payload, dict) and (
                payload.get("defense_response_event_id") == defense_event.event_id
            ):
                return True
        return False

    def _skill_has_defense_modifier(self, skill_id: str | None) -> bool:
        """判断技能定义是否包含可用于伤害减免的防御规则。"""
        if skill_id is None:
            return False
        skill = self.db.get(SkillDefinition, skill_id)
        if skill is None or skill.deleted_at is not None:
            return False
        from app.services.live_rule_service import battle_skill_view

        rule = loads_json(battle_skill_view(skill).damage_rule_json, {})
        if not isinstance(rule, dict):
            return False
        return any(
            rule.get(key) is not None
            for key in ("damage_reduction", "reduction", "damage_multiplier", "multiplier")
        )

    def _infer_response_flags_from_defense_skill(
        self,
        skill_id: str,
        *,
        existing_flags: dict,
    ) -> dict[str, bool]:
        """按防御技能 response_rule 推导本次攻击伤害的应对旗标。"""
        explicit_flags = {
            key: bool(value)
            for key, value in existing_flags.items()
            if key.startswith("response_") and value is not None
        }
        if explicit_flags:
            return explicit_flags

        skill = self.db.get(SkillDefinition, skill_id)
        if skill is None or skill.deleted_at is not None:
            return {}
        from app.services.live_rule_service import battle_skill_view

        rule = loads_json(battle_skill_view(skill).damage_rule_json, {})
        response_rule = rule.get("response_rule") if isinstance(rule, dict) else None
        if not isinstance(response_rule, dict):
            return {}

        condition = response_rule.get("condition")
        target = response_rule.get("target") or response_rule.get("response_target")
        if condition is None and target in {"attack", "defense", "status"}:
            condition = f"response_{target}_success"

        # DamageEvent 表示一次攻击伤害，因此 target=attack 的防御应对可以自动判定成功。
        if condition == "response_attack_success":
            return {"response_attack_success": True}
        if isinstance(condition, str) and condition.startswith("response_"):
            return {condition: False}
        return {}

    def _get_elf_state(
        self,
        *,
        battle_id: str,
        side: str | None,
        elf_id: str | None,
    ) -> BattleElfState | None:
        """读取本场战斗中指定精灵的运行时状态。"""
        if side is None or elf_id is None:
            return None
        return self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_id,
                BattleElfState.side == side,
                BattleElfState.elf_id == elf_id,
            )
        ).first()

    @staticmethod
    def _panel_stats_from_state(state: BattleElfState | None) -> PanelStats | None:
        """从运行时精灵状态解析伤害公式需要的六维面板。"""
        if state is None:
            return None
        stats = loads_json(state.panel_stats_json, {})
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
        return PanelStats(
            hp=int(stats["hp"]),
            physical_attack=int(stats["physical_attack"]),
            physical_defense=int(stats["physical_defense"]),
            magic_attack=int(stats["magic_attack"]),
            magic_defense=int(stats["magic_defense"]),
            speed=int(stats["speed"]),
        )

    def _create_resource_change_for_damage(
        self,
        *,
        battle_id: str,
        battle_event_id: str,
        payload: DamageEventCreate,
        total_damage: int | None,
        hp_percent_delta: float | None,
    ) -> None:
        """
        为伤害事件补充 ResourceChangeEvent。

        文档要求生命 / 能量变化需要进入事件日志。伤害详情仍由 DamageEvent 保存，
        这里额外记录一次 hp 资源变化，方便时间线、回放和后续纠错统一处理。
        """
        if payload.defender_side is None or payload.defender_elf_id is None:
            return
        defender_state = self._get_elf_state(
            battle_id=battle_id,
            side=payload.defender_side,
            elf_id=payload.defender_elf_id,
        )
        value_damage_delta = self._resolve_value_damage_delta(payload)
        # 只录了受击后生命时，重放也必须以实测结果为准，不能再从面板扣一遍。
        if payload.hp_value_after is not None:
            value_type = "value"
            value = float(
                value_damage_delta if value_damage_delta is not None else total_damage or 0
            )
            before_value = (
                float(payload.hp_value_before) if payload.hp_value_before is not None else None
            )
            after_value = float(payload.hp_value_after)
        elif payload.hp_percent_after == 0:
            value_type = "value"
            value = float(total_damage or 0)
            before_value = defender_state.current_hp_value if defender_state else None
            after_value = 0.0
        elif hp_percent_delta is not None:
            value_type = "percent"
            value = hp_percent_delta
            before_value = payload.hp_percent_before
            after_value = payload.hp_percent_after
        elif total_damage is not None:
            value_type = "value"
            value = float(total_damage)
            before_value = (
                float(defender_state.current_hp_value)
                if defender_state is not None and defender_state.current_hp_value is not None
                else None
            )
            after_value = (
                max(before_value - float(total_damage), 0.0)
                if before_value is not None
                else None
            )
            if defender_state and after_value == 0:
                from app.services.survival_service import clamp

                event = self.db.get(BattleEvent, battle_event_id)
                if event:
                    after_value, _ = clamp(self.db, defender_state, event.turn_number, 0)
        else:
            return

        self.db.add(
            ResourceChangeEvent(
                event_id=f"resource_event_{uuid4().hex}",
                battle_id=battle_id,
                battle_event_id=battle_event_id,
                resource_type="hp",
                change_type="damage",
                source_side=payload.attacker_side,
                source_elf_id=payload.attacker_elf_id,
                target_side=payload.defender_side,
                target_elf_id=payload.defender_elf_id,
                value_type=value_type,
                value=float(value),
                before_value=before_value,
                after_value=after_value,
                confidence=1.0,
                manual_override=True,
            )
        )

    def _update_defender_hp_state(
        self,
        battle: Battle,
        payload: DamageEventCreate,
        total_damage: int | None,
    ) -> dict | None:
        """
        基于手动输入更新防御方生命状态。

        这里只更新观测事实：如果用户传了 hp_percent_after，则写入当前百分比；
        如果传入精确 hp_value_after，则直接写入；否则当前生命值已知且传入总伤害时扣减。
        """
        if payload.defender_side is None or payload.defender_elf_id is None:
            return
        state = self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle.battle_id,
                BattleElfState.side == payload.defender_side,
                BattleElfState.elf_id == payload.defender_elf_id,
            )
        ).first()
        if state is None:
            return
        survival = None
        if payload.hp_percent_after is not None:
            state.current_hp_percent = payload.hp_percent_after
        if payload.hp_value_after is None and payload.hp_percent_after == 0:
            state.current_hp_value = 0
        elif payload.hp_value_after is not None:
            state.current_hp_value = max(payload.hp_value_after, 0)
            panel_stats = self._panel_stats_from_state(state)
            max_hp = panel_stats.hp if panel_stats is not None else None
            if max_hp:
                state.current_hp_percent = round(state.current_hp_value / max_hp * 100, 4)
        elif (payload.hp_percent_after is None and total_damage is not None
              and state.current_hp_value is not None):
            from app.services.survival_service import clamp

            state.current_hp_value, survival = clamp(
                self.db, state, payload.turn_number or battle.turn_number,
                max(state.current_hp_value - total_damage, 0),
            )
            panel_stats = self._panel_stats_from_state(state)
            max_hp = panel_stats.hp if panel_stats is not None else None
            if max_hp:
                state.current_hp_percent = round(state.current_hp_value / max_hp * 100, 4)
            elif survival:
                state.current_hp_percent = None
        if state.current_hp_value == 0 or state.current_hp_percent == 0:
            state.is_defeated = True
        return survival

    def _process_estimate_observations(
        self,
        *,
        damage_event: DamageEvent,
        payload: DamageEventCreate,
        context: DamageFormulaContext,
        total_damage: int | None,
        hp_percent_delta: float | None,
    ) -> list[dict]:
        """把已确认的伤害事件同步转成实时面板估计观测。"""
        if not payload.sync_observation or total_damage is None:
            return []
        enemy_role, enemy_elf_id = self._resolve_enemy_observation_target(payload)
        if enemy_role is None or enemy_elf_id is None:
            return []
        formula_type = payload.formula_type or "attack"
        if formula_type == "attack":
            if not payload.skill_id:
                return []
            if enemy_role == "defender" and context.attacker_panel_stats is None:
                return []
            if enemy_role == "attacker" and context.defender_panel_stats is None:
                return []
        elif formula_type == "status":
            if enemy_role != "defender" or not payload.effect_id:
                return []
        else:
            return []

        base_payload = context.model_dump(mode="json")
        base_payload.update(
            {
                "enemy_role": enemy_role,
                "skill_confirmed": payload.skill_confirmed,
                "skill_completion": payload.skill_completion,
                "target_poison_immunity": payload.target_poison_immunity,
                "damage_display_type": context.damage_display_type,
                "damage_tolerance": payload.damage_tolerance,
                "percent_tolerance": payload.percent_tolerance,
                "source_damage_event_id": damage_event.event_id,
                "source_battle_event_id": damage_event.battle_event_id,
            }
        )
        estimate_service = EstimateService(self.db)
        results: list[dict] = []
        damage_observation = ObservationEventInput(
            battle_id=damage_event.battle_id,
            enemy_elf_id=enemy_elf_id,
            event_id=f"observation_{uuid4().hex}",
            observation_type=ObservationType.DAMAGE_VALUE,
            observed_value=total_damage,
            payload=base_payload,
        )
        estimate = estimate_service.record_observation(damage_observation, commit=False)
        if estimate is not None:
            results.append(self._estimate_observation_result(estimate, damage_observation))

        if enemy_role == "defender" and hp_percent_delta is not None:
            percent_payload = {
                **base_payload,
                "observed_hp_percent_before": payload.hp_percent_before,
                "observed_hp_percent_after": payload.hp_percent_after,
                "percent_display_mode": (
                    "floor_remaining_percent"
                    if self._is_integer_percent_pair(
                        payload.hp_percent_before,
                        payload.hp_percent_after,
                    )
                    else None
                ),
                "percent_tolerance": (
                    0
                    if self._is_integer_percent_pair(
                        payload.hp_percent_before,
                        payload.hp_percent_after,
                    )
                    else payload.percent_tolerance
                ),
            }
            percent_observation = ObservationEventInput(
                battle_id=damage_event.battle_id,
                enemy_elf_id=enemy_elf_id,
                event_id=f"observation_{uuid4().hex}",
                observation_type=ObservationType.HP_PERCENT_DELTA,
                observed_value=hp_percent_delta,
                payload=percent_payload,
            )
            estimate = estimate_service.record_observation(percent_observation, commit=False)
            if estimate is not None:
                results.append(self._estimate_observation_result(estimate, percent_observation))
        return results

    @staticmethod
    def _estimate_observation_result(estimate: object, observation: ObservationEventInput) -> dict:
        """构造伤害事件返回中的实时估计摘要。"""
        summary = getattr(estimate, "evidence_summary", []) or []
        affected_stats = summary[-1].get("affected_stats", []) if summary else []
        return {
            "status": "estimate_updated",
            "battle_id": observation.battle_id,
            "enemy_elf_id": observation.enemy_elf_id,
            "event_id": observation.event_id,
            "observation_type": observation.observation_type.value,
            "estimate_id": getattr(estimate, "estimate_id", None),
            "affected_stats": affected_stats,
            "inferred_stat_count": len(affected_stats),
        }

    @staticmethod
    def _resolve_enemy_observation_target(
        payload: DamageEventCreate,
    ) -> tuple[str | None, str | None]:
        """判断本次伤害里敌方精灵扮演攻击方还是防御方。"""
        if payload.attacker_side == "enemy" and payload.attacker_elf_id:
            return "attacker", payload.attacker_elf_id
        if payload.defender_side == "enemy" and payload.defender_elf_id:
            return "defender", payload.defender_elf_id
        return None, None

    @staticmethod
    def _is_integer_percent_pair(
        before: float | None,
        after: float | None,
    ) -> bool:
        """敌方血条是整数百分比读数时，按显示剩余百分比取整匹配。"""
        if before is None or after is None:
            return False
        return float(before).is_integer() and float(after).is_integer()
