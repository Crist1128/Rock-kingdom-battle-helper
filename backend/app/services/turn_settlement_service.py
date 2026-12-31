"""回合阶段自动结算服务。"""

from decimal import Decimal, InvalidOperation
from uuid import uuid4

from sqlalchemy import literal_column, select
from sqlalchemy.orm import Session

from app.battle_engine import tactical
from app.battle_engine.lifecycle import STARWATCH, starfall_remaining
from app.battle_engine.weather_rules import INDUCTION
from app.calculation.damage_calculator import DamageCalculator
from app.calculation.energy import recover_energy
from app.calculation.formula_context import DamageFormulaContext, PanelStats
from app.calculation.levels import vulnerability
from app.calculation.rule_resolver import RuleResolver
from app.calculation.status_damage import freeze_limit
from app.core.element_aliases import element_type_matches
from app.core.enums import BattleEventType, DamageDisplayType, EventSource
from app.inference.observation_event import ObservationEventInput
from app.inference.observation_payload import build_damage_observation_payload
from app.inference.observation_types import ObservationType
from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, DamageEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, ElfDefinition, SkillDefinition
from app.services import resonance_service, trait_service, weather_service
from app.services.ailment_service import effective_definition
from app.services.effect_operation_executor import EffectOperationExecutor
from app.services.entry_service import current_ability
from app.services.estimate_service import EstimateService
from app.services.mana_service import record_defeat
from app.services.return_service import active_states, due_returns, end_turn_policy
from app.services.snapshot_service import SnapshotService
from app.utils.json import dumps_json, loads_json


class TurnSettlementService:
    """按回合阶段结算当前生效状态并生成系统事件。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._used_manual_damage: set[str] = set()

    def settle_immediate_status(
        self, battle: Battle, source: BattleEvent, target: BattleElfState, effect_id: str,
    ) -> dict:
        """技能触发一次完整异常结算，不递增回合，不借用本回合手工回合末伤害。"""
        if (source.battle_id != battle.battle_id or target.battle_id != battle.battle_id
                or source.turn_number != battle.turn_number or source.is_voided
                or source.deleted_at):
            raise ValueError("即时异常结算的事件或目标不属于当前有效对局")
        instance = self._find_active_effect_instance(
            battle_id=battle.battle_id, effect_id=effect_id, owner_scope="elf",
            owner_side=target.side, owner_elf_id=target.elf_id,
        )
        definition = self.db.get(EffectDefinition, effect_id)
        if not instance or not instance.layers or not definition or definition.deleted_at:
            return dict(status="skipped", reason="no_active_status", effect_id=effect_id)
        definition = effective_definition(definition)
        rule = loads_json(definition.resource_modifier_json, {})
        if not isinstance(rule, dict) or not self._is_end_turn_status_damage(
            loads_json(definition.formula_hooks_json, []), rule,
        ):
            return dict(status="unknown", reason="missing_status_settlement_rule",
                        effect_id=effect_id)
        result = self._settle_status_damage(
            battle=battle, turn_number=battle.turn_number, instance=instance,
            definition=definition, resource_rule=rule,
            settlement_phase="skill_trigger", target_override=target,
        )
        if key := result.get("battle_event_id"):
            child = self.db.get(BattleEvent, key)
            data = loads_json(child.payload_json, {})
            data["trigger_battle_event_id"] = source.event_id
            child.payload_json = dumps_json(data)
        return result

    def _resolve_status_types(
        self, context: DamageFormulaContext, target: BattleElfState, rule: dict,
    ) -> None:
        """实际结算与血条预览均按目标当前形态解析属性，显式指定系别优先。"""
        context.defender_level = target.level
        if not rule.get("uses_type_effectiveness"):
            return
        types = rule.get("defender_element_types")
        if not types and target.runtime_form_elf_id:
            form = self.db.get(ElfDefinition, target.runtime_form_elf_id)
            types = loads_json(form.element_types_json, []) if form else []
        RuleResolver(self.db).resolve_damage_context(
            context, {"resolve_rules": True, "defender_element_types": types},
        )

    @staticmethod
    def _status_percent(context: DamageFormulaContext, layers: int) -> float:
        rate = Decimal(str(context.status_percent_per_layer or 0))
        multiplier = Decimal(str(context.type_multiplier))
        return float((rate * layers * multiplier * 100).quantize(Decimal("0.0001")))

    def preview_ailments(
        self, battle: Battle, effects: list[BattleEffectInstance], panel_hp: dict[str, int],
    ) -> dict[str, dict]:
        """按双方共同的施加顺序模拟异常和寄生回血，不改动真实 HP 或事件。"""
        from app.services.survival_service import active

        keys = {"effect_burn", "effect_poison", "effect_leech_seed", "effect_freeze"}
        if battle.phase != "battle" or not any(e.effect_id in keys for e in effects):
            return {}
        ordered = sorted(
            (e for e in self._load_active_effects(battle.battle_id)
             if e.effect_id in keys and not e.deleted_at and e.layers > 0),
            key=self._settlement_order,
        )
        definitions = self._load_definitions(list(keys))
        policy = end_turn_policy(self.db, battle)
        due, _ = due_returns(self.db, battle, suppressed=policy["suppressed"])
        used: set[str] = set()
        states = active_states(self.db, battle)
        traits = {current_ability(self.db, state).get("description") for state in states.values()}
        hp = {side: float(s.current_hp_percent) for side, s in states.items()
              if s.current_hp_percent is not None}
        details: dict[str, list[dict]] = {side: [] for side in hp}
        pending_poison = dict.fromkeys(hp, 0)
        # 冻结是持续斩杀线。每次扣血判断，层数本身不作为额外伤害。
        from app.services.grating_service import GRATING

        shields = {e.owner_side: e.layers for e in effects
                   if e.effect_id == GRATING and e.is_active and not e.deleted_at}
        limits = {
            e.owner_side: freeze_limit(e.layers) for e in ordered
            if e.effect_id == "effect_freeze" and e.owner_side in hp
            and e.owner_elf_id == states[e.owner_side].elf_id and e.owner_side not in due
        }
        frozen = {}
        for row in ordered:
            side = row.owner_side
            if side not in hp or hp[side] <= 0 or side in frozen:
                continue
            state = states[side]
            if row.owner_elf_id != state.elf_id:
                continue
            remaining = hp[side]
            maximum = self._max_hp(state)
            key = row.effect_id
            definition = definitions.get(key)
            if not definition or definition.deleted_at:
                continue
            rule = loads_json(definition.resource_modifier_json, {})
            if not isinstance(rule, dict):
                continue
            layers = row.layers
            if key == "effect_poison":
                layers = self._cap_layers(layers + pending_poison[side], definition.max_layers)
            count = policy["poison_count" if key == "effect_poison" else "count"]
            item = dict(effect_id=key, name=definition.effect_name, layers=layers,
                        loss_percent=0.0)
            details[side].append(item)
            if key == "effect_freeze":
                item["threshold_percent"] = freeze_limit(layers)
                if side in due and definition.clear_on_switch:
                    item["reason"] = "返场清除"
                    item["clears_on_return"] = True
                continue
            if side in due and definition.clear_on_switch:
                item["reason"] = "返场清除"
                continue
            if not count:
                item["reason"] = "本回合跳过"
                continue
            if not self._valid_status_rate(rule):
                item["reason"] = "资料不足"
                continue
            context = DamageFormulaContext(
                battle_id=battle.battle_id, formula_type="status",
                defender_side=side, defender_elf_id=state.elf_id, defender_max_hp=maximum,
                defender_hp_percent=remaining, effect_id=key, effect_layers=layers,
                skill_element_type=rule.get("element_type"),
                status_percent_per_layer=rule.get("percent_per_layer"),
                status_uses_type_effectiveness=rule.get("uses_type_effectiveness"),
            )
            self._resolve_status_types(context, state, rule)
            if rule.get("uses_type_effectiveness") and not context.defender_element_types:
                item["reason"] = "资料不足"
                continue
            before = remaining
            heal_value = 0
            heal_due = False
            for _ in range(count):
                if not layers or remaining <= 0:
                    break
                manual = self._manual_status_damage_event_for_turn(
                    battle_id=battle.battle_id, turn_number=battle.turn_number,
                    effect_id=key, target=state, used=used,
                )
                if manual:
                    used.add(manual.event_id)
                    item["reason"] = "已扣除手动记录"
                else:
                    context.effect_layers = layers
                    damage = None
                    if maximum:
                        damage = DamageCalculator().calculate(context).damage_value
                        if damage is None:
                            item["reason"] = "资料不足"
                            break
                        loss = round(damage / maximum * 100, 4)
                    else:
                        loss = self._status_percent(context, layers)
                    if key == "effect_leech_seed" and rule.get("heal_opponent_by_damage"):
                        heal_due = True
                        if not maximum and panel_hp.get(state.state_id):
                            # 敌方只有百分比时，估计面板只用来预览回血，不写入实战。
                            context.defender_max_hp = panel_hp[state.state_id]
                            damage = DamageCalculator().calculate(context).damage_value
                        heal_value += damage or 0
                    if loss >= remaining and active(self.db, state, battle.turn_number):
                        if maximum:
                            remaining = round(100 / maximum, 4)
                            item["reason"] = "血气保留 1 HP"
                        else:
                            item["reason"] = "血气保命，最大生命未知"
                            break
                    else:
                        remaining = max(0.0, round(remaining - loss, 4))
                    if 0 < remaining <= limits.get(side, 0):
                        frozen[side] = remaining
                        break
                if key == "effect_burn":
                    layers, converted = tactical.burn_after(layers, traits)
                    layers = self._cap_layers(layers, definition.max_layers)
                    if converted and context.defender_element_types and not any(
                        element_type_matches(t, "poison")
                        for t in context.defender_element_types
                    ):
                        absorbed = min(converted, shields.get(side, 0))
                        shields[side] = shields.get(side, 0) - absorbed
                        pending_poison[side] += converted - absorbed
            item["loss_percent"] = round(before - remaining, 4)
            hp[side] = remaining
            if not heal_due:
                continue
            recipient = self._secondary_heal_target(
                battle, *self._resolve_source(battle, row, side), state,
            )
            if not recipient or recipient.side not in hp or states[recipient.side] != recipient:
                continue
            other = recipient.side
            if hp[other] <= 0 or other in frozen:
                continue
            recovery = dict(effect_id=key, name="寄生回血", layers=row.layers,
                            loss_percent=0.0, gain_percent=0.0)
            details[other].append(recovery)
            recipient_max = self._max_hp(recipient)
            capacity = recipient_max or panel_hp.get(recipient.state_id)
            if not capacity or not (maximum or panel_hp.get(state.state_id)):
                recovery["reason"] = "最大生命未知"
            else:
                # 技能先命中会改变可回复空间，保留截断前的理论回复比例。
                recovery["heal_percent"] = round(heal_value * 100 / capacity, 4)
                updated = min(100.0, round(hp[other] + recovery["heal_percent"], 4))
                recovery["gain_percent"] = round(updated - hp[other], 4)
                if hp[other] >= 100:
                    recovery["reason"] = "已满血"
                hp[other] = updated
                if not maximum or not recipient_max or recipient.current_hp_value is None:
                    recovery["reason"] = "估算"
        for side, remaining in frozen.items():
            # 力竭时仍保留触发来源，兼容旧客户端读取实际总预扣值。
            items = details[side]
            items[:] = [i for i in items if i["effect_id"] != "effect_freeze"]
            items.append(dict(effect_id="effect_freeze", name="冻结", layers=limits[side] // 5,
                              threshold_percent=limits[side], loss_percent=remaining))
        return {
            states[side].state_id: {
                "loss_percent": round(sum(i["loss_percent"] for i in items), 4),
                "gain_percent": round(sum(i.get("gain_percent", 0) for i in items), 4),
                "items": items,
            } for side, items in details.items() if items
        }

    def settle_end_turn(
        self, battle: Battle, turn_number: int, *, repeats: int = 1,
        poison_repeats: int | None = None,
    ) -> list[dict]:
        """结算回合末状态，调用方负责最终 commit。"""
        instances = self._load_active_effects(battle.battle_id)
        definitions = self._load_definitions([item.effect_id for item in instances])
        summaries: list[dict] = []

        # 旧存档未在受伤时检查的冻结最后兜底。新对局在扣血或加层时立即检查。
        for instance in sorted(instances, key=lambda e: (
            e.effect_id == "effect_freeze", self._settlement_order(e),
        )):
            definition = definitions.get(instance.effect_id)
            if definition is None:
                summaries.append(self._skipped(instance, "effect_definition_missing"))
                continue

            # 只给中毒本体增加次数，按原施加顺序完成该项再处理下一项。
            count = repeats
            if instance.effect_id == "effect_poison" and poison_repeats is not None:
                count = poison_repeats
            for _ in range(count):
                if not instance.is_active or instance.layers <= 0:
                    break
                target = self._resolve_target_state(battle, instance)
                if target and (target.is_defeated or target.current_hp_percent == 0):
                    break
                if instance.effect_id == resonance_service.PHOTO:
                    if target and target.is_active_elf:
                        summaries.append(resonance_service.tick(
                            self.db, battle, instance, target, turn_number
                        ))
                    continue
                hooks = loads_json(definition.formula_hooks_json, [])
                resource_rule = loads_json(definition.resource_modifier_json, {})
                if self._is_end_turn_status_damage(hooks, resource_rule):
                    summaries.append(
                        self._settle_status_damage(
                            battle=battle,
                            turn_number=turn_number,
                            instance=instance,
                            definition=definition,
                            resource_rule=resource_rule,
                            settlement_phase="end_turn",
                        )
                    )
                elif self._is_freeze_threshold(hooks, resource_rule):
                    summaries.append(
                        self._settle_freeze_threshold(
                            battle=battle,
                            turn_number=turn_number,
                            instance=instance,
                            definition=definition,
                        )
                    )
                elif (
                    resource_rule.get("settlement_type") == "end_turn"
                    or "end_turn_apply_effect" in hooks
                ):
                    if self._is_end_turn_resource_change(resource_rule):
                        summaries.append(
                            self._settle_resource_change(
                                battle=battle,
                                turn_number=turn_number,
                                instance=instance,
                                definition=definition,
                                resource_rule=resource_rule,
                                settlement_phase="end_turn",
                            )
                        )
                    elif self._is_end_turn_apply_effect(hooks, resource_rule):
                        summaries.extend(
                            self._settle_end_turn_apply_effect(
                                battle=battle,
                                turn_number=turn_number,
                                instance=instance,
                                definition=definition,
                                resource_rule=resource_rule,
                            )
                        )
                    else:
                        summaries.append(self._skipped(instance, "unsupported_end_turn_operation"))

                self.db.flush()

        return summaries

    def tick_weather(self, event: BattleEvent) -> list[dict]:
        """所有回合末效果执行完毕后，每个实际回合固定扣一次，陨落也不跳过。"""
        results = []
        for instance in self.db.scalars(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == event.battle_id,
            BattleEffectInstance.owner_scope == "field", BattleEffectInstance.category == "weather",
            BattleEffectInstance.is_active.is_(True), BattleEffectInstance.deleted_at.is_(None),
            BattleEffectInstance.remaining_turns.is_not(None),
        )):
            definition = self.db.get(EffectDefinition, instance.effect_id)
            if not definition:
                continue
            before = instance.remaining_turns
            layers = instance.layers
            instance.remaining_turns = max(0, before - 1)
            instance.last_updated_turn = event.turn_number
            instance.expire_turn = event.turn_number + 1 + instance.remaining_turns
            if not instance.remaining_turns:
                instance.is_active = False
                instance.layers = 0
            change = EffectOperationExecutor(self.db)._create_effect_change_event(
                battle_event=event, instance=instance, definition=definition,
                change_type="weather_tick" if instance.is_active else "weather_expire",
                reason="weather_turn_end", layers_before=layers, condition_branch=None,
            )
            change.duration_before = before
            results.append(dict(
                effect_id=instance.effect_id, duration_before=before,
                duration_after=instance.remaining_turns,
            ))
        return results

    def tick_timed_effects(self, event: BattleEvent) -> list[dict]:
        """在实际回合末统一递减非天气限时状态。

        天气由 ``tick_weather`` 单独处理，因为天气替换和持续时间有专门语义。
        其它技能或特性产生的限时状态也必须在同一个实际回合末只递减一次，
        不能把双向光速的额外结算次数当成额外回合。
        """
        results: list[dict] = []
        instances = self.db.scalars(select(BattleEffectInstance).where(
            BattleEffectInstance.battle_id == event.battle_id,
            BattleEffectInstance.is_active.is_(True),
            BattleEffectInstance.deleted_at.is_(None),
            BattleEffectInstance.remaining_turns.is_not(None),
            BattleEffectInstance.category != "weather",
        )).all()
        for instance in instances:
            definition = self.db.get(EffectDefinition, instance.effect_id)
            if definition is None or instance.remaining_turns is None:
                continue
            before = instance.remaining_turns
            layers_before = instance.layers
            instance.remaining_turns = max(0, before - 1)
            instance.last_updated_turn = event.turn_number
            instance.expire_turn = event.turn_number + 1 + instance.remaining_turns
            expired = instance.remaining_turns == 0
            if expired:
                instance.is_active = False
                instance.layers = 0
            change = EffectOperationExecutor(self.db)._create_effect_change_event(
                battle_event=event,
                instance=instance,
                definition=definition,
                change_type="duration_expire" if expired else "duration_tick",
                reason="effect_turn_end",
                layers_before=layers_before,
                condition_branch=None,
            )
            change.duration_before = before
            results.append(dict(
                effect_id=instance.effect_id,
                effect_instance_id=instance.instance_id,
                duration_before=before,
                duration_after=instance.remaining_turns,
                status="expired" if expired else "active",
            ))
        return results

    def settle_switch_in(
        self,
        *,
        battle: Battle,
        turn_number: int,
        side: str,
        elf_id: str,
    ) -> list[dict]:
        """结算入场触发效果。"""
        instances = [
            item
            for item in self._load_active_effects(battle.battle_id)
            if item.owner_scope == "side"
            and item.owner_side == side
        ]
        definitions = self._load_definitions([item.effect_id for item in instances])
        summaries: list[dict] = []
        for instance in instances:
            definition = definitions.get(instance.effect_id)
            if definition is None:
                summaries.append(self._skipped(instance, "effect_definition_missing"))
                continue
            resource_rule = loads_json(definition.resource_modifier_json, {})
            if resource_rule.get("settlement_type") != "switch_in":
                summaries.append(self._skipped(instance, "not_switch_in_settlement"))
                continue
            target = self._get_state(battle.battle_id, side, elf_id)
            if target is None:
                summaries.append(self._skipped(instance, "target_state_missing"))
                continue
            if self._is_resource_change(resource_rule):
                summaries.append(
                    self._settle_resource_change(
                        battle=battle,
                        turn_number=turn_number,
                        instance=instance,
                        definition=definition,
                        resource_rule=resource_rule,
                        settlement_phase="switch_in",
                        target_override=target,
                    )
                )
            else:
                summaries.append(
                    self._settle_status_damage(
                        battle=battle,
                        turn_number=turn_number,
                        instance=instance,
                        definition=definition,
                        resource_rule=resource_rule,
                        settlement_phase="switch_in",
                        target_override=target,
                    )
                )
        return summaries

    def settle_post_attack(
        self,
        *,
        battle: Battle,
        turn_number: int,
        trigger_battle_event_id: str,
        attacker_side: str | None,
        attacker_elf_id: str | None,
        defender_side: str | None,
        defender_elf_id: str | None,
        trigger_skill_id: str | None,
    ) -> list[dict]:
        """结算攻击后触发效果，当前 P0 支持星陨印记。"""
        if not attacker_side or not attacker_elf_id or not defender_side or not defender_elf_id:
            return []
        attacker = self._get_state(battle.battle_id, attacker_side, attacker_elf_id)
        defender = self._get_state(battle.battle_id, defender_side, defender_elf_id)
        if attacker is None or defender is None or defender.is_defeated:
            return []

        instances = [
            item
            for item in self._load_active_effects(battle.battle_id)
            if item.effect_id == "effect_starfall_mark"
            and item.owner_scope == "side"
            and item.owner_side == defender_side
        ]
        definitions = self._load_definitions([item.effect_id for item in instances])
        summaries: list[dict] = []
        for instance in instances:
            definition = definitions.get(instance.effect_id)
            if definition is None:
                summaries.append(self._skipped(instance, "effect_definition_missing"))
                continue
            resource_rule = loads_json(definition.resource_modifier_json, {})
            if resource_rule.get("settlement_type") != "post_attack":
                summaries.append(self._skipped(instance, "not_post_attack_settlement"))
                continue
            summaries.append(
                self._settle_starfall_damage(
                    battle=battle,
                    turn_number=turn_number,
                    trigger_battle_event_id=trigger_battle_event_id,
                    instance=instance,
                    definition=definition,
                    resource_rule=resource_rule,
                    attacker=attacker,
                    defender=defender,
                    trigger_skill_id=trigger_skill_id,
                )
            )
        return summaries

    def settle_response_starfall(
        self,
        *,
        battle: Battle,
        turn_number: int,
        trigger_battle_event_id: str,
        actor_side: str,
        actor_elf_id: str,
        target_side: str,
        target_elf_id: str,
        trigger_skill_id: str,
    ) -> list[dict]:
        """引力偏转成功应对时，以应对者魔攻触发目标队伍全部星陨层数。"""
        actor = self._get_state(battle.battle_id, actor_side, actor_elf_id)
        target = self._get_state(battle.battle_id, target_side, target_elf_id)
        if actor is None or target is None or target.is_defeated:
            return []
        instances = [
            row for row in self._load_active_effects(battle.battle_id)
            if row.effect_id == "effect_starfall_mark"
            and row.owner_scope == "side"
            and row.owner_side == target_side
        ]
        if not instances:
            return []
        definitions = self._load_definitions([row.effect_id for row in instances])
        result = []
        for instance in instances:
            definition = definitions.get(instance.effect_id)
            if definition is None:
                result.append(self._skipped(instance, "effect_definition_missing"))
                continue
            resource_rule = loads_json(definition.resource_modifier_json, {})
            if (
                definition.special_rule_id != "starfall_damage"
                and resource_rule.get("settlement_type") != "post_attack"
            ):
                result.append(self._skipped(instance, "not_starfall_damage"))
                continue
            result.append(self._settle_starfall_damage(
                battle=battle,
                turn_number=turn_number,
                trigger_battle_event_id=trigger_battle_event_id,
                instance=instance,
                definition=definition,
                resource_rule=resource_rule,
                attacker=actor,
                defender=target,
                trigger_skill_id=trigger_skill_id,
                force_magic=True,
                explicit_trigger=True,
                consume_all=True,
            ))
        return result

    @staticmethod
    def _valid_status_rate(rule: dict) -> bool:
        try:
            rate = Decimal(str(rule.get("percent_per_layer")))
        except InvalidOperation:
            return False
        return rate.is_finite() and rate > 0

    def _settle_status_damage(
        self,
        *,
        battle: Battle,
        turn_number: int,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        resource_rule: dict,
        settlement_phase: str,
        target_override: BattleElfState | None = None,
    ) -> dict:
        target = target_override or self._resolve_target_state(battle, instance)
        if target is None:
            return self._skipped(instance, "target_state_missing")

        if settlement_phase == "end_turn":
            manual_damage_event = self._manual_status_damage_event_for_turn(
                battle_id=battle.battle_id,
                turn_number=turn_number,
                effect_id=instance.effect_id,
                target=target,
            )
            if manual_damage_event is not None:
                self._used_manual_damage.add(manual_damage_event.event_id)
                return self._settle_after_manual_status_damage(
                    battle=battle,
                    turn_number=turn_number,
                    instance=instance,
                    definition=definition,
                    resource_rule=resource_rule,
                    target=target,
                    manual_damage_event=manual_damage_event,
                )

        if "percent_per_layer" in resource_rule and not self._valid_status_rate(resource_rule):
            return self._skipped(instance, "invalid_status_percent_per_layer")
        max_hp = self._max_hp(target)
        if max_hp is None:
            return self._settle_status_percent_damage(
                battle=battle,
                turn_number=turn_number,
                instance=instance,
                definition=definition,
                resource_rule=resource_rule,
                settlement_phase=settlement_phase,
                target=target,
            )

        source_side, source_elf_id = self._resolve_source(battle, instance, target.side)
        battle_event_id = f"event_{uuid4().hex}"
        damage_event_id = f"damage_event_{uuid4().hex}"
        context = DamageFormulaContext(
            battle_id=battle.battle_id,
            damage_event_id=damage_event_id,
            battle_event_id=battle_event_id,
            formula_type="status",
            attacker_side=source_side,
            attacker_elf_id=source_elf_id,
            defender_side=target.side,
            defender_elf_id=target.elf_id,
            skill_element_type=resource_rule.get("element_type"),
            damage_display_type=DamageDisplayType.SPECIAL_DAMAGE.value,
            defender_max_hp=max_hp,
            defender_hp_percent=target.current_hp_percent,
            status_percent_per_layer=resource_rule.get("percent_per_layer"),
            status_uses_type_effectiveness=resource_rule.get("uses_type_effectiveness"),
            effect_id=instance.effect_id,
            effect_layers=instance.layers,
            notes=f"{settlement_phase} settlement from {instance.effect_id}",
        )
        self._resolve_status_types(context, target, resource_rule)

        result = DamageCalculator().calculate(context)
        if result.status != "calculated" or result.damage_value is None:
            return {
                **self._base_summary(instance),
                "status": result.status,
                "reason": ",".join(result.missing_parts or result.unknown_factors),
                "damage_value": result.damage_value,
            }

        was_defeated = target.is_defeated
        hp_change = self._apply_hp_damage(target, result.damage_value, max_hp, turn_number)
        battle_event = BattleEvent(
            event_id=battle_event_id,
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.DAMAGE.value,
            actor_side=source_side,
            actor_elf_id=source_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": settlement_phase,
                    **({"lethal_survival": hp_change["lethal_survival"]}
                       if hp_change.get("lethal_survival") else {}),
                    **({"induction_source": resource_rule["induction_source"]}
                       if "induction_source" in resource_rule else {}),
                    "effect_instance_id": instance.instance_id,
                    "effect_id": instance.effect_id,
                    "formula_type": "status",
                    "status_percent_per_layer": result.explanation["percent_per_layer"],
                    "status_uses_type_effectiveness": result.explanation["uses_type_effectiveness"],
                    "type_multiplier": result.explanation["type_multiplier"],
                    "effect_layers": instance.layers,
                    "calculation_status": result.status,
                    "explanation": result.explanation,
                }
            ),
            notes=f"{self._phase_label(settlement_phase)}自动结算：{definition.effect_name}",
        )
        record_defeat(
            self.db, battle_event, target, was_defeated,
            hostile=instance.source_side in ("self", "enemy")
            and instance.source_side != target.side,
        )
        self.db.add(battle_event)
        self.db.add(
            DamageEvent(
                event_id=damage_event_id,
                battle_id=battle.battle_id,
                battle_event_id=battle_event.event_id,
                attacker_side=source_side,
                attacker_elf_id=source_elf_id,
                defender_side=target.side,
                defender_elf_id=target.elf_id,
                damage_display_type=DamageDisplayType.SPECIAL_DAMAGE.value,
                damage_value=result.damage_value,
                hp_percent_before=hp_change["hp_percent_before"],
                hp_percent_after=hp_change["hp_percent_after"],
                hp_percent_delta=hp_change["hp_percent_delta"],
                enemy_hp_percent_damage=hp_change["hp_percent_delta"],
                type_effectiveness=float(Decimal(str(context.type_multiplier))),
                special_formula_id=definition.special_rule_id or instance.effect_id,
                calculation_confidence=result.confidence,
                manual_override=False,
            )
        )
        self._create_hp_resource_event(
            battle_id=battle.battle_id,
            battle_event_id=battle_event.event_id,
            source_side=source_side,
            source_elf_id=source_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            change_type="damage",
            value=float(result.damage_value),
            before_value=hp_change["hp_value_before"],
            after_value=hp_change["hp_value_after"],
            confidence=result.confidence,
        )

        self.check_freeze(battle_event, target, end_turn=settlement_phase == "end_turn")
        if resource_rule.get("heal_opponent_by_damage"):
            self._apply_secondary_heal(
                battle=battle,
                battle_event_id=battle_event.event_id,
                source_side=source_side,
                source_elf_id=source_elf_id,
                excluded_target=target,
                heal_value=result.damage_value,
                confidence=result.confidence,
            )

        if changes := trait_service.status_drain(
            self.db, battle_event, battle, target, instance.effect_id, result.damage_value,
        ):
            data = loads_json(battle_event.payload_json, {})
            data["trait_results"] = changes
            battle_event.payload_json = dumps_json(data)
        layer_summary = self._apply_after_settlement(
            instance=instance,
            definition=definition,
            battle_event_id=battle_event.event_id,
            turn_number=turn_number,
            resource_rule=resource_rule,
        )
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle.battle_id,
            turn_number,
            source_event_id=battle_event.event_id,
            commit=False,
        )
        battle_event.snapshot_id = snapshot.snapshot_id
        context.snapshot_id = snapshot.snapshot_id
        context.snapshot_payload = loads_json(snapshot.full_snapshot_json, [])
        damage_event = self.db.get(DamageEvent, damage_event_id)
        if damage_event is not None:
            damage_event.formula_context_json = dumps_json(context)

        # 即时技能触发与引电均为自动推算，不能当作独立实测反推面板。
        observation_result = None if (
            instance.effect_id == INDUCTION or settlement_phase == "skill_trigger"
        ) else (
            self._process_damage_observation(
                battle_id=battle.battle_id,
                target=target,
                event_id=damage_event_id,
                observed_damage=result.damage_value,
                payload=build_damage_observation_payload(
                    formula_type="status",
                    observed_damage_value=result.damage_value,
                    effect_id=instance.effect_id,
                    effect_layers=result.explanation.get("layers", instance.layers),
                    skill_element_type=resource_rule.get("element_type"),
                ) | {
                    "status_percent_per_layer": result.explanation["percent_per_layer"],
                    "status_uses_type_effectiveness": result.explanation["uses_type_effectiveness"],
                    "type_multiplier": result.explanation["type_multiplier"],
                },
            )
        )
        summary = {
            **self._base_summary(instance),
            "status": "settled",
            "battle_event_id": battle_event.event_id,
            "snapshot_id": snapshot.snapshot_id,
            "settlement_phase": settlement_phase,
            "target_side": target.side,
            "target_elf_id": target.elf_id,
            "damage_value": result.damage_value,
            "type_multiplier": str(context.type_multiplier),
            **layer_summary,
        }
        if observation_result is not None:
            summary["observation_result"] = observation_result
        return summary

    def _settle_status_percent_damage(
        self,
        *,
        battle: Battle,
        turn_number: int,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        resource_rule: dict,
        settlement_phase: str,
        target: BattleElfState,
    ) -> dict:
        """在敌方最大生命未知时，按百分比扣减当前生命百分比。"""
        if target.current_hp_percent is None:
            return self._skipped(instance, "defender_max_hp_and_hp_percent_missing")

        source_side, source_elf_id = self._resolve_source(battle, instance, target.side)
        context = DamageFormulaContext(
            battle_id=battle.battle_id,
            formula_type="status",
            attacker_side=source_side,
            attacker_elf_id=source_elf_id,
            defender_side=target.side,
            defender_elf_id=target.elf_id,
            skill_element_type=resource_rule.get("element_type"),
            damage_display_type=DamageDisplayType.SPECIAL_DAMAGE.value,
            defender_hp_percent=target.current_hp_percent,
            status_percent_per_layer=resource_rule.get("percent_per_layer"),
            status_uses_type_effectiveness=resource_rule.get("uses_type_effectiveness"),
            effect_id=instance.effect_id,
            effect_layers=instance.layers,
            notes=f"{settlement_phase} percent-only settlement from {instance.effect_id}",
        )
        self._resolve_status_types(context, target, resource_rule)
        layers = 1 if instance.effect_id == INDUCTION else max(int(instance.layers or 1), 1)
        percent_per_layer = Decimal(str(resource_rule.get("percent_per_layer") or 0))
        type_multiplier = Decimal(str(context.type_multiplier))
        percent_delta = self._status_percent(context, layers)
        if percent_delta <= 0:
            return self._skipped(instance, "percent_damage_zero")

        was_defeated = target.is_defeated
        before_percent = target.current_hp_percent
        from app.services.survival_service import active

        if before_percent <= percent_delta and active(self.db, target, turn_number):
            return dict(**self._base_summary(instance), status="unknown",
                        reason="survival_requires_max_hp_or_manual_remaining_hp")
        target.current_hp_percent = max(round(float(before_percent) - percent_delta, 4), 0.0)
        target.is_defeated = target.current_hp_percent == 0

        battle_event_id = f"event_{uuid4().hex}"
        damage_event_id = f"damage_event_{uuid4().hex}"
        battle_event = BattleEvent(
            event_id=battle_event_id,
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.DAMAGE.value,
            actor_side=source_side,
            actor_elf_id=source_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": settlement_phase,
                    **({"induction_source": resource_rule["induction_source"]}
                       if "induction_source" in resource_rule else {}),
                    "effect_instance_id": instance.instance_id,
                    "effect_id": instance.effect_id,
                    "formula_type": "status_percent_only",
                    "status_percent_per_layer": str(percent_per_layer),
                    "status_uses_type_effectiveness": bool(
                        resource_rule.get("uses_type_effectiveness")
                    ),
                    "type_multiplier": str(type_multiplier),
                    "effect_layers": layers,
                    "calculation_status": "calculated_percent_only",
                    "percent_delta": percent_delta,
                    "reason": "defender_max_hp_missing",
                }
            ),
            notes=f"{self._phase_label(settlement_phase)}自动结算：{definition.effect_name}",
        )
        record_defeat(
            self.db, battle_event, target, was_defeated,
            hostile=instance.source_side in ("self", "enemy")
            and instance.source_side != target.side,
        )
        self.db.add(battle_event)
        self.db.add(
            DamageEvent(
                event_id=damage_event_id,
                battle_id=battle.battle_id,
                battle_event_id=battle_event.event_id,
                attacker_side=source_side,
                attacker_elf_id=source_elf_id,
                defender_side=target.side,
                defender_elf_id=target.elf_id,
                damage_display_type=DamageDisplayType.SPECIAL_DAMAGE.value,
                damage_value=None,
                hp_percent_before=before_percent,
                hp_percent_after=target.current_hp_percent,
                hp_percent_delta=percent_delta,
                enemy_hp_percent_damage=percent_delta,
                type_effectiveness=float(type_multiplier),
                special_formula_id=definition.special_rule_id or instance.effect_id,
                calculation_confidence=0.8,
                manual_override=False,
                formula_context_json=dumps_json(context),
            )
        )
        self._create_hp_resource_event(
            battle_id=battle.battle_id,
            battle_event_id=battle_event.event_id,
            source_side=source_side,
            source_elf_id=source_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            change_type="damage",
            value=percent_delta,
            before_value=before_percent,
            after_value=target.current_hp_percent,
            confidence=0.8,
            value_type="percent",
        )

        self.check_freeze(battle_event, target, end_turn=settlement_phase == "end_turn")
        if changes := trait_service.status_drain(
            self.db, battle_event, battle, target, instance.effect_id, None,
        ):
            data = loads_json(battle_event.payload_json, {})
            data["trait_results"] = changes
            battle_event.payload_json = dumps_json(data)
        layer_summary = self._apply_after_settlement(
            instance=instance,
            definition=definition,
            battle_event_id=battle_event.event_id,
            turn_number=turn_number,
            resource_rule=resource_rule,
        )
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle.battle_id,
            turn_number,
            source_event_id=battle_event.event_id,
            commit=False,
        )
        battle_event.snapshot_id = snapshot.snapshot_id
        context.snapshot_id = snapshot.snapshot_id
        context.snapshot_payload = loads_json(snapshot.full_snapshot_json, [])
        damage_event = self.db.get(DamageEvent, damage_event_id)
        if damage_event is not None:
            damage_event.formula_context_json = dumps_json(context)
        return {
            **self._base_summary(instance),
            "status": "settled",
            "battle_event_id": battle_event.event_id,
            "snapshot_id": snapshot.snapshot_id,
            "settlement_phase": settlement_phase,
            "target_side": target.side,
            "target_elf_id": target.elf_id,
            "damage_value": None,
            "hp_percent_delta": percent_delta,
            "type_multiplier": str(type_multiplier),
            "percent_only": True,
            **layer_summary,
        }

    def _settle_after_manual_status_damage(
        self,
        *,
        battle: Battle,
        turn_number: int,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        resource_rule: dict,
        target: BattleElfState,
        manual_damage_event: BattleEvent,
    ) -> dict:
        """本回合已手动录入状态伤害时，只执行结算后的层数衰减或清除。"""
        source_side, source_elf_id = self._resolve_source(battle, instance, target.side)
        battle_event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.EFFECT_TRIGGER.value,
            actor_side=source_side,
            actor_elf_id=source_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": "end_turn",
                    "effect_instance_id": instance.instance_id,
                    "effect_id": instance.effect_id,
                    "formula_type": "status",
                    "damage_skipped": True,
                    "skip_reason": "manual_status_damage_already_recorded_this_turn",
                    "manual_damage_event_id": manual_damage_event.event_id,
                }
            ),
            notes=(
                f"{self._phase_label('end_turn')}自动结算：{definition.effect_name}"
                "伤害已手动录入，仅执行层数变化"
            ),
        )
        self.db.add(battle_event)
        layer_summary = self._apply_after_settlement(
            instance=instance,
            definition=definition,
            battle_event_id=battle_event.event_id,
            turn_number=turn_number,
            resource_rule=resource_rule,
        )
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle.battle_id,
            turn_number,
            source_event_id=battle_event.event_id,
            commit=False,
        )
        battle_event.snapshot_id = snapshot.snapshot_id
        return {
            **self._base_summary(instance),
            "status": "manual_damage_already_recorded",
            "battle_event_id": battle_event.event_id,
            "snapshot_id": snapshot.snapshot_id,
            "settlement_phase": "end_turn",
            "target_side": target.side,
            "target_elf_id": target.elf_id,
            "damage_value": None,
            "damage_skipped": True,
            "skip_reason": "manual_status_damage_already_recorded_this_turn",
            "manual_damage_event_id": manual_damage_event.event_id,
            **layer_summary,
        }

    def _settle_starfall_damage(
        self,
        *,
        battle: Battle,
        turn_number: int,
        trigger_battle_event_id: str,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        resource_rule: dict,
        attacker: BattleElfState,
        defender: BattleElfState,
        trigger_skill_id: str | None,
        force_magic: bool = False,
        explicit_trigger: bool = False,
        consume_all: bool = False,
    ) -> dict:
        attacker_panel = self._panel_stats(attacker)
        defender_panel = self._panel_stats(defender)
        if attacker_panel is None:
            return self._skipped(instance, "attacker_panel_stats_missing")
        if defender_panel is None:
            return self._skipped(instance, "defender_panel_stats_missing")

        skill = self.db.get(SkillDefinition, trigger_skill_id) if trigger_skill_id else None
        # 在星陨伤害发生前冻结触发者特性，不能在伤害后读取可能已经变化的形态。
        half_consumption = (
            not consume_all and current_ability(self.db, attacker).get("description") == STARWATCH
        )
        if half_consumption:
            resource_rule = {
                **resource_rule, "after_settlement": {"layer_change": "retain_half_ceil"},
            }
        battle_event_id = f"event_{uuid4().hex}"
        damage_event_id = f"damage_event_{uuid4().hex}"
        context = DamageFormulaContext(
            battle_id=battle.battle_id,
            damage_event_id=damage_event_id,
            battle_event_id=battle_event_id,
            formula_type="starfall",
            attacker_level=attacker.level, defender_level=defender.level,
            level_vulnerability=vulnerability(current_ability(self.db, defender), defender.level),
            attacker_side=attacker.side,
            attacker_elf_id=attacker.elf_id,
            defender_side=defender.side,
            defender_elf_id=defender.elf_id,
            trigger_skill_id=trigger_skill_id,
            trigger_skill_element_type=skill.element_type if skill is not None else None,
            trigger_skill_category=(
                "magic" if force_magic else skill.battle_category if skill is not None else None
            ),
            explicit_starfall_trigger=explicit_trigger,
            starfall_element_type=str(resource_rule.get("element_type") or "幻"),
            attacker_panel_stats=attacker_panel,
            defender_panel_stats=defender_panel,
            defender_max_hp=defender_panel.hp,
            defender_hp_percent=defender.current_hp_percent,
            effect_id=instance.effect_id,
            effect_layers=instance.layers,
            damage_display_type=DamageDisplayType.SPECIAL_DAMAGE.value,
            notes=f"post_attack settlement from {instance.effect_id}",
        )
        RuleResolver(self.db).resolve_damage_context(context, {"resolve_rules": True})
        result = DamageCalculator().calculate(context)
        if result.status != "calculated" or result.damage_value is None:
            return {
                **self._base_summary(instance),
                "status": result.status,
                "settlement_phase": "post_attack",
                "reason": ",".join(result.missing_parts or result.unknown_factors),
                "damage_value": result.damage_value,
            }

        if half_consumption:
            result.explanation["starfall_consumption"] = {
                "trait": "守望星", "damage_layers": instance.layers,
                "consumed_layers": instance.layers // 2,
                "remaining_layers": starfall_remaining(instance.layers, half_consumption=True),
            }

        was_defeated = defender.is_defeated
        hp_change = self._apply_hp_damage(
            defender, result.damage_value, defender_panel.hp, turn_number,
        )
        battle_event = BattleEvent(
            event_id=battle_event_id,
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.DAMAGE.value,
            actor_side=attacker.side,
            actor_elf_id=attacker.elf_id,
            target_side=defender.side,
            target_elf_id=defender.elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": "post_attack",
                    "trigger_battle_event_id": trigger_battle_event_id,
                    "effect_instance_id": instance.instance_id,
                    "effect_id": instance.effect_id,
                    "formula_type": "starfall",
                    "calculation_status": result.status,
                    "explanation": result.explanation,
                    **({"lethal_survival": hp_change["lethal_survival"]}
                       if hp_change.get("lethal_survival") else {}),
                }
            ),
            notes=f"攻击后自动结算：{definition.effect_name}",
        )
        record_defeat(
            self.db, battle_event, defender, was_defeated,
            hostile=instance.source_side in ("self", "enemy")
            and instance.source_side != defender.side,
        )
        self.db.add(battle_event)
        self.db.add(
            DamageEvent(
                event_id=damage_event_id,
                battle_id=battle.battle_id,
                battle_event_id=battle_event.event_id,
                attacker_side=attacker.side,
                attacker_elf_id=attacker.elf_id,
                defender_side=defender.side,
                defender_elf_id=defender.elf_id,
                skill_id=trigger_skill_id,
                damage_display_type=DamageDisplayType.SPECIAL_DAMAGE.value,
                damage_value=result.damage_value,
                hp_percent_before=hp_change["hp_percent_before"],
                hp_percent_after=hp_change["hp_percent_after"],
                hp_percent_delta=hp_change["hp_percent_delta"],
                enemy_hp_percent_damage=hp_change["hp_percent_delta"],
                type_effectiveness=float(Decimal(str(context.type_multiplier))),
                special_formula_id=definition.special_rule_id or instance.effect_id,
                calculation_confidence=result.confidence,
                manual_override=False,
            )
        )
        self._create_hp_resource_event(
            battle_id=battle.battle_id,
            battle_event_id=battle_event.event_id,
            source_side=attacker.side,
            source_elf_id=attacker.elf_id,
            target_side=defender.side,
            target_elf_id=defender.elf_id,
            change_type="damage",
            value=float(result.damage_value),
            before_value=hp_change["hp_value_before"],
            after_value=hp_change["hp_value_after"],
            confidence=result.confidence,
        )
        self.check_freeze(battle_event, defender)
        layer_summary = self._apply_after_settlement(
            instance=instance,
            definition=definition,
            battle_event_id=battle_event.event_id,
            turn_number=turn_number,
            resource_rule=resource_rule,
        )
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle.battle_id,
            turn_number,
            source_event_id=battle_event.event_id,
            commit=False,
        )
        battle_event.snapshot_id = snapshot.snapshot_id
        context.snapshot_id = snapshot.snapshot_id
        context.snapshot_payload = loads_json(snapshot.full_snapshot_json, [])
        damage_event = self.db.get(DamageEvent, damage_event_id)
        if damage_event is not None:
            damage_event.formula_context_json = dumps_json(context)

        observation_payload = build_damage_observation_payload(
            formula_type="starfall",
            observed_damage_value=result.damage_value,
            attacker_panel_stats=attacker_panel.model_dump(),
            attacker_elf_id=attacker.elf_id,
            defender_elf_id=defender.elf_id,
            effect_id=instance.effect_id,
            effect_layers=result.explanation.get("layers", instance.layers),
            trigger_skill_id=trigger_skill_id,
            trigger_skill_element_type=context.trigger_skill_element_type,
            trigger_skill_category=context.trigger_skill_category,
            starfall_element_type=context.starfall_element_type,
        )
        observation_result = self._process_damage_observation(
            battle_id=battle.battle_id,
            target=defender,
            event_id=damage_event_id,
            observed_damage=result.damage_value,
            payload=observation_payload,
        )
        summary = {
            **self._base_summary(instance),
            "status": "settled",
            "settlement_phase": "post_attack",
            "battle_event_id": battle_event.event_id,
            "snapshot_id": snapshot.snapshot_id,
            "target_side": defender.side,
            "target_elf_id": defender.elf_id,
            "damage_value": result.damage_value,
            "type_multiplier": str(context.type_multiplier),
            **layer_summary,
        }
        if observation_result is not None:
            summary["observation_result"] = observation_result
        return summary

    def check_freeze(
        self, event: BattleEvent, target: BattleElfState | None = None,
        *, instance: BattleEffectInstance | None = None, end_turn: bool = False,
    ) -> None:
        """当前回合受伤或冻结叠层后即时判定。独立力竭事件与原记录一起撤销。"""
        battle = self.db.get(Battle, event.battle_id)
        # 自动返场已先推进局内回合号，回合末系统事件仍然归上一回合。
        if not battle or battle.phase != "battle" or (
            event.turn_number != battle.turn_number
            and not (end_turn and event.turn_number + 1 == battle.turn_number)
        ):
            return
        if target is None and instance is not None:
            target = self._resolve_target_state(battle, instance)
        if (not target or target.is_defeated or not target.is_active_elf
                or not target.current_hp_percent):
            return
        if instance is None:
            instance = self._find_active_effect_instance(
                battle_id=event.battle_id, effect_id="effect_freeze", owner_scope="elf",
                owner_side=target.side, owner_elf_id=target.elf_id,
            )
        if (not instance or not instance.is_active or instance.deleted_at
                or target.current_hp_percent > freeze_limit(instance.layers)):
            return
        definition = self.db.get(EffectDefinition, "effect_freeze")
        if definition and not definition.deleted_at:
            self.db.flush()
            self._settle_freeze_threshold(
                battle=battle, turn_number=event.turn_number, instance=instance,
                definition=definition, trigger=event,
            )

    def _settle_freeze_threshold(
        self,
        *,
        battle: Battle,
        turn_number: int,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        trigger: BattleEvent | None = None,
    ) -> dict:
        target = self._resolve_target_state(battle, instance)
        if target is None:
            return self._skipped(instance, "target_state_missing")

        context = DamageFormulaContext(
            battle_id=battle.battle_id,
            formula_type="status",
            defender_side=target.side,
            defender_elf_id=target.elf_id,
            defender_hp_percent=target.current_hp_percent,
            effect_id=instance.effect_id,
            effect_layers=instance.layers,
            notes=f"freeze threshold check from {instance.effect_id}",
        )
        result = DamageCalculator().calculate(context)
        triggered = result.explanation.get("defeated_by_freeze")
        if triggered is None:
            return {
                **self._base_summary(instance),
                "status": result.status,
                "reason": ",".join(result.unknown_factors or result.missing_parts),
            }
        if not triggered:
            return {
                **self._base_summary(instance),
                "status": "checked",
                "triggered": False,
                "threshold_percent": result.explanation.get("threshold_percent"),
            }

        was_defeated = target.is_defeated
        before_percent = target.current_hp_percent
        before_value = target.current_hp_value
        target.current_hp_percent = 0
        target.current_hp_value = 0 if target.current_hp_value is not None else None
        target.is_defeated = True

        battle_event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.EFFECT_TRIGGER.value,
            action_order=trigger.action_order if trigger else None,
            target_side=target.side,
            target_elf_id=target.elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": "immediate" if trigger else "end_turn",
                    "trigger_battle_event_id": trigger.event_id if trigger else None,
                    "freeze_source_event_id": instance.source_event_id,
                    "effect_instance_id": instance.instance_id,
                    "effect_id": instance.effect_id,
                    "formula_type": "status",
                    "explanation": result.explanation,
                }
            ),
            notes=f"{definition.effect_name}达到斩杀线，精灵力竭",
        )
        record_defeat(
            self.db, battle_event, target, was_defeated,
            hostile=instance.source_side in ("self", "enemy")
            and instance.source_side != target.side,
        )
        self.db.add(battle_event)
        self._create_hp_resource_event(
            battle_id=battle.battle_id,
            battle_event_id=battle_event.event_id,
            source_side=None,
            source_elf_id=None,
            target_side=target.side,
            target_elf_id=target.elf_id,
            change_type="damage",
            value_type="percent" if before_percent is not None else "value",
            value=float(before_percent if before_percent is not None else before_value or 0),
            before_value=before_percent if before_percent is not None else before_value,
            after_value=0 if before_percent is not None else target.current_hp_value,
            confidence=result.confidence,
        )
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle.battle_id,
            turn_number,
            source_event_id=battle_event.event_id,
            commit=False,
        )
        battle_event.snapshot_id = snapshot.snapshot_id

        return {
            **self._base_summary(instance),
            "status": "settled",
            "battle_event_id": battle_event.event_id,
            "snapshot_id": snapshot.snapshot_id,
            "target_side": target.side,
            "target_elf_id": target.elf_id,
            "triggered": True,
            "hp_percent_before": before_percent,
            "hp_percent_after": 0,
        }

    def _settle_end_turn_apply_effect(
        self,
        *,
        battle: Battle,
        turn_number: int,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        resource_rule: dict,
    ) -> list[dict]:
        """天气每次触发独立结算。暴风雪先检查环天顶弧，再判断目标冰系免疫。"""
        if resource_rule.get("operation") != "apply_effect":
            return [self._skipped(instance, "unsupported_end_turn_operation")]
        effect_id = resource_rule.get("effect_id")
        if not effect_id:
            return [self._skipped(instance, "target_effect_id_missing")]
        if effect_id == INDUCTION:
            weather_service.ensure_definitions(self.db)
        target_definition = self.db.get(EffectDefinition, str(effect_id))
        if target_definition is None or target_definition.deleted_at:
            return [self._skipped(instance, f"target_effect_definition_missing:{effect_id}")]

        targets = self._resolve_apply_effect_targets(battle, resource_rule)
        if not targets:
            return [self._skipped(instance, "apply_effect_targets_missing")]

        summaries: list[dict] = []
        layers = int(resource_rule.get("layers", 1) or 1)
        for target in targets:
            if target.is_defeated or target.current_hp_percent == 0:
                continue
            applied_definition, count, holder = target_definition, layers, None
            types = []
            if instance.effect_id == "weather_blizzard" and effect_id == "effect_freeze":
                other = next((state for state in targets if state.side != target.side
                              and not state.is_defeated and state.current_hp_percent != 0), None)
                arc = "在场时，若天气为暴风雪，回合结束敌方不会获得冻结，而是获得3层星陨印记。"
                if other and current_ability(self.db, other).get("description") == arc:
                    applied_definition = self.db.get(EffectDefinition, "effect_starfall_mark")
                    if (not applied_definition or applied_definition.deleted_at
                            or applied_definition.owner_scope != "side"):
                        summaries.append(self._skipped(instance, "starfall_definition_missing"))
                        continue
                    count, holder = 3, other
                else:
                    form = self.db.get(ElfDefinition, target.runtime_form_elf_id or target.elf_id)
                    elements = loads_json(form.element_types_json, []) if form else []
                    if any(element_type_matches(t, "ice") for t in elements or []):
                        summaries.append(dict(
                            status="checked", target_side=target.side, target_elf_id=target.elf_id,
                            effect_id=effect_id, reason="冰系免疫冻结",
                        ))
                        continue
            if effect_id == INDUCTION:
                types, reason = weather_service.induction_target(
                    self.db, battle.battle_id, target.side, target.elf_id,
                )
                if reason:
                    summaries.append(dict(
                        status="checked" if reason != "目标当前系别未知" else "unknown",
                        target_side=target.side, target_elf_id=target.elf_id,
                        effect_id=effect_id, reason=reason,
                    ))
                    continue
            summaries.append(
                self._apply_effect_from_settlement(
                    battle=battle,
                    turn_number=turn_number,
                    source_instance=instance,
                    source_definition=definition,
                    target_definition=applied_definition,
                    target=target,
                    layers=count,
                    settlement_phase="end_turn",
                    holder=holder, types=types,
                )
            )
        return summaries

    def _apply_effect_from_settlement(
        self,
        *,
        battle: Battle,
        turn_number: int,
        source_instance: BattleEffectInstance,
        source_definition: EffectDefinition,
        target_definition: EffectDefinition,
        target: BattleElfState,
        layers: int,
        settlement_phase: str,
        holder: BattleElfState | None,
        types: list[str],
    ) -> dict:
        source_side = holder.side if holder else source_instance.source_side
        source_elf_id = holder.elf_id if holder else source_instance.source_elf_id
        elf_id = target.elf_id if target_definition.owner_scope == "elf" else None
        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.EFFECT_APPLY.value,
            actor_side=source_side,
            actor_elf_id=source_elf_id,
            target_side=target.side,
            target_elf_id=elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": settlement_phase,
                    "source_effect_instance_id": source_instance.instance_id,
                    "source_effect_id": source_instance.effect_id,
                    "effect_id": target_definition.effect_id,
                    "layers": layers,
                }
            ),
            notes=(
                f"{self._phase_label(settlement_phase)}自动结算："
                f"{source_definition.effect_name} 施加 {target_definition.effect_name}"
            ),
        )
        self.db.add(event)
        from app.services.grating_service import absorb

        absorbed = absorb(
            EffectOperationExecutor(self.db), event, target.side, target_definition, layers,
        )
        if absorbed:
            layers -= absorbed
            event.payload_json = dumps_json(dict(
                loads_json(event.payload_json, {}), layers=layers, grating_absorbed=absorbed,
            ))
            if not layers:
                snapshot = SnapshotService(self.db).create_effect_snapshot(
                    battle.battle_id, turn_number, source_event_id=event.event_id, commit=False,
                )
                event.snapshot_id = snapshot.snapshot_id
                return dict(status="settled", operation="grating_absorb", layers=absorbed,
                            effect_id=target_definition.effect_id, target_side=target.side,
                            battle_event_id=event.event_id, snapshot_id=snapshot.snapshot_id)
        existing = self._find_active_effect_instance(
            battle_id=battle.battle_id,
            effect_id=target_definition.effect_id,
            owner_scope=target_definition.owner_scope,
            owner_side=target.side,
            owner_elf_id=elf_id,
        )
        layers_before = existing.layers if existing is not None else None
        if existing is None:
            applied = BattleEffectInstance(
                instance_id=f"effect_instance_{uuid4().hex}",
                battle_id=battle.battle_id,
                effect_id=target_definition.effect_id,
                category=target_definition.category,
                owner_scope=target_definition.owner_scope,
                owner_side=target.side,
                owner_elf_id=elf_id,
                source_side=source_side,
                source_elf_id=source_elf_id,
                source_event_id=event.event_id,
                layers=self._cap_layers(layers, target_definition.max_layers),
                remaining_turns=target_definition.default_duration_turns,
                remaining_uses=target_definition.default_duration_uses,
                is_active=True,
                applied_turn=turn_number,
                expire_turn=self._expire_turn(turn_number, target_definition),
                last_updated_turn=turn_number,
                recognition_source=EventSource.SYSTEM_CALCULATED.value,
                recognition_confidence=1.0,
                manual_override=False,
            )
            self.db.add(applied)
            layers_after = applied.layers
        else:
            applied = existing
            if target_definition.stack_rule in {"add", "add_layers"}:
                applied.layers = self._cap_layers(
                    applied.layers + layers,
                    target_definition.max_layers,
                )
            else:
                applied.layers = self._cap_layers(layers, target_definition.max_layers)
            applied.remaining_turns = target_definition.default_duration_turns
            applied.remaining_uses = target_definition.default_duration_uses
            applied.last_updated_turn = turn_number
            applied.is_active = True
            layers_after = applied.layers

        self.db.add(
            EffectChangeEvent(
                event_id=f"effect_change_event_{uuid4().hex}",
                battle_id=battle.battle_id,
                battle_event_id=event.event_id,
                turn_number=turn_number,
                change_type="settlement_apply" if layers_before is None else "settlement_stack",
                effect_instance_id=applied.instance_id,
                effect_id=target_definition.effect_id,
                effect_name=target_definition.effect_name,
                category=target_definition.category,
                target_side=target.side,
                target_elf_id=elf_id,
                owner_scope=target_definition.owner_scope,
                layers_before=layers_before,
                layers_after=layers_after,
                duration_before=None,
                duration_after=applied.remaining_turns,
                source_elf_id=source_elf_id,
                reason=f"{settlement_phase}_apply_effect:{source_instance.effect_id}",
                source=EventSource.SYSTEM_CALCULATED.value,
                manual_override=False,
            )
        )
        self.db.flush()
        snapshot = SnapshotService(self.db).create_effect_snapshot(
            battle.battle_id,
            turn_number,
            source_event_id=event.event_id,
            commit=False,
        )
        event.snapshot_id = snapshot.snapshot_id
        discharge = None
        if target_definition.effect_id == INDUCTION:
            discharge = weather_service.discharge(self.db, applied, event, types)
        elif target_definition.effect_id == "effect_freeze":
            self.check_freeze(event, target, instance=applied, end_turn=True)
        return {
            **({"induction_damage": discharge} if discharge else {}),
            "status": "settled",
            "settlement_phase": settlement_phase,
            "operation": "apply_effect",
            "source_effect_instance_id": source_instance.instance_id,
            "source_effect_id": source_instance.effect_id,
            "effect_instance_id": applied.instance_id,
            "effect_id": target_definition.effect_id,
            "target_side": target.side,
            "target_elf_id": elf_id,
            "layers_before": layers_before,
            "layers_after": layers_after,
            "battle_event_id": event.event_id,
            "snapshot_id": snapshot.snapshot_id,
        }

    def _load_active_effects(self, battle_id: str) -> list[BattleEffectInstance]:
        return list(
            self.db.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == battle_id,
                    BattleEffectInstance.is_active.is_(True),
                ).order_by(literal_column("rowid"))
            ).all()
        )

    def _load_definitions(self, effect_ids: list[str]) -> dict[str, EffectDefinition]:
        if not effect_ids:
            return {}
        return {
            item.effect_id: effective_definition(item)
            for item in self.db.scalars(
                select(EffectDefinition).where(EffectDefinition.effect_id.in_(set(effect_ids)))
            ).all()
        }

    @staticmethod
    def _settlement_order(instance: BattleEffectInstance) -> tuple[int, str]:
        """同一时钟刻度下稳定保留 SQLite 写入顺序，不能按随机实例 ID 排序。"""
        return (
            instance.applied_turn or 0,
            instance.created_at.replace(tzinfo=None).isoformat() if instance.created_at else "",
        )

    def _manual_status_damage_event_for_turn(
        self,
        *,
        battle_id: str,
        turn_number: int,
        effect_id: str,
        target: BattleElfState,
        used: set[str] | None = None,
    ) -> BattleEvent | None:
        """查找同一回合、同一目标、同一状态已经由玩家录入的状态伤害。"""
        if used is None:
            used = self._used_manual_damage
        rows = self.db.execute(
            select(BattleEvent, DamageEvent)
            .join(DamageEvent, DamageEvent.battle_event_id == BattleEvent.event_id)
            .where(
                BattleEvent.battle_id == battle_id,
                BattleEvent.turn_number == turn_number,
                BattleEvent.manual_override.is_(True),
                BattleEvent.is_voided.is_(False),
                BattleEvent.deleted_at.is_(None),
                BattleEvent.event_type.in_(
                    [BattleEventType.DAMAGE.value, BattleEventType.COMBO_DAMAGE.value]
                ),
                DamageEvent.defender_side == target.side,
                DamageEvent.defender_elf_id == target.elf_id,
            )
        ).all()
        for battle_event, damage_event in rows:
            if battle_event.event_id in used:
                continue
            payload = loads_json(battle_event.payload_json, {}) or {}
            context = loads_json(damage_event.formula_context_json, {}) or {}
            formula_type = payload.get("formula_type") or context.get("formula_type")
            recorded_effect_id = (
                payload.get("effect_id")
                or context.get("effect_id")
                or damage_event.special_formula_id
            )
            if formula_type == "status" and recorded_effect_id == effect_id:
                return battle_event
        return None

    @staticmethod
    def _is_end_turn_status_damage(hooks: list, resource_rule: dict) -> bool:
        return (
            "end_turn_status_damage" in hooks
            and resource_rule.get("settlement_type") == "end_turn"
            and resource_rule.get("damage_kind") in {"status", "true", "percent_max_hp"}
        )

    @staticmethod
    def _is_resource_change(resource_rule: dict) -> bool:
        return resource_rule.get("operation") == "resource_change"

    def _is_end_turn_resource_change(self, resource_rule: dict) -> bool:
        return (
            resource_rule.get("settlement_type") == "end_turn"
            and self._is_resource_change(resource_rule)
        )

    @staticmethod
    def _is_freeze_threshold(hooks: list, resource_rule: dict) -> bool:
        return (
            "freeze_threshold_check" in hooks
            or resource_rule.get("damage_kind") == "threshold_defeat"
        )

    @staticmethod
    def _is_end_turn_apply_effect(hooks: list, resource_rule: dict) -> bool:
        return (
            "end_turn_apply_effect" in hooks
            and resource_rule.get("settlement_type") == "end_turn"
            and resource_rule.get("operation") == "apply_effect"
        )

    def _settle_resource_change(
        self,
        *,
        battle: Battle,
        turn_number: int,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        resource_rule: dict,
        settlement_phase: str,
        target_override: BattleElfState | None = None,
    ) -> dict:
        """执行回合末/入场等阶段的非伤害资源变化。"""
        target = target_override or self._resolve_target_state(battle, instance)
        if target is None:
            return self._skipped(instance, "target_state_missing")
        resource_type = str(resource_rule.get("resource_type") or "")
        if resource_type != "energy":
            return self._skipped(instance, f"unsupported_resource_type:{resource_type}")

        raw_value = self._resource_change_value(resource_rule, instance.layers)
        if raw_value == 0:
            return self._skipped(instance, "resource_change_zero")
        change_type = str(resource_rule.get("change_type") or "gain")
        before = target.energy
        if change_type in {"gain", "restore", "increase"}:
            if before is None:
                return self._skipped(instance, "energy_missing")
            target.energy = recover_energy(before, raw_value, resource_rule.get("max_value"))
        elif change_type in {"lose", "consume", "decrease"}:
            target.energy = max(int(target.energy or 0) - raw_value, 0)
        else:
            return self._skipped(instance, f"unsupported_resource_change_type:{change_type}")

        event = BattleEvent(
            event_id=f"event_{uuid4().hex}",
            battle_id=battle.battle_id,
            turn_number=turn_number,
            event_type=BattleEventType.ENERGY_CHANGE.value,
            actor_side=instance.owner_side,
            actor_elf_id=instance.owner_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            source=EventSource.SYSTEM_CALCULATED.value,
            manual_override=False,
            payload_json=dumps_json(
                {
                    "settlement_phase": settlement_phase,
                    "effect_instance_id": instance.instance_id,
                    "effect_id": instance.effect_id,
                    "resource_type": resource_type,
                    "change_type": change_type,
                    "value": raw_value,
                }
            ),
            notes=f"{self._phase_label(settlement_phase)}自动结算：{definition.effect_name}",
        )
        self.db.add(event)
        self._create_resource_event(
            battle_id=battle.battle_id,
            battle_event_id=event.event_id,
            resource_type=resource_type,
            source_side=instance.owner_side,
            source_elf_id=instance.owner_elf_id,
            target_side=target.side,
            target_elf_id=target.elf_id,
            change_type=change_type,
            value=raw_value,
            before_value=before,
            after_value=target.energy,
            confidence=1.0,
        )
        self.db.flush()
        return {
            **self._base_summary(instance),
            "status": "settled",
            "settlement_phase": settlement_phase,
            "resource_type": resource_type,
            "change_type": change_type,
            "value": raw_value,
            "before_value": before,
            "after_value": target.energy,
            "battle_event_id": event.event_id,
        }

    @staticmethod
    def _resource_change_value(resource_rule: dict, layers: int) -> int:
        value = resource_rule.get("value")
        if value is None:
            value = resource_rule.get("value_per_layer")
            if value is not None:
                return int(Decimal(str(value)) * Decimal(str(layers)))
        return int(Decimal(str(value or 0)))

    def _resolve_apply_effect_targets(
        self,
        battle: Battle,
        resource_rule: dict,
    ) -> list[BattleElfState]:
        target = resource_rule.get("target")
        targets: list[BattleElfState] = []
        if target == "both_active_elves":
            for side, elf_id in (
                ("self", battle.self_active_elf_id),
                ("enemy", battle.enemy_active_elf_id),
            ):
                if elf_id is None:
                    continue
                state = self._get_state(battle.battle_id, side, elf_id)
                if state is not None:
                    targets.append(state)
        return targets

    def _resolve_target_state(
        self,
        battle: Battle,
        instance: BattleEffectInstance,
    ) -> BattleElfState | None:
        if instance.owner_scope == "elf" and instance.owner_side and instance.owner_elf_id:
            return self._get_state(battle.battle_id, instance.owner_side, instance.owner_elf_id)
        if instance.owner_scope == "side" and instance.owner_side:
            active_elf_id = (
                battle.self_active_elf_id
                if instance.owner_side == "self"
                else battle.enemy_active_elf_id
            )
            if active_elf_id is None:
                return None
            return self._get_state(battle.battle_id, instance.owner_side, active_elf_id)
        return None

    def _get_state(self, battle_id: str, side: str, elf_id: str) -> BattleElfState | None:
        return self.db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle_id,
                BattleElfState.side == side,
                BattleElfState.elf_id == elf_id,
            )
        ).first()

    def _find_active_effect_instance(
        self,
        *,
        battle_id: str,
        effect_id: str,
        owner_scope: str,
        owner_side: str | None,
        owner_elf_id: str | None,
    ) -> BattleEffectInstance | None:
        return self.db.scalars(
            select(BattleEffectInstance).where(
                BattleEffectInstance.battle_id == battle_id,
                BattleEffectInstance.effect_id == effect_id,
                BattleEffectInstance.owner_scope == owner_scope,
                BattleEffectInstance.owner_side == owner_side,
                BattleEffectInstance.owner_elf_id == owner_elf_id,
                BattleEffectInstance.is_active.is_(True),
            )
        ).first()

    def _resolve_source(
        self,
        battle: Battle,
        instance: BattleEffectInstance,
        target_side: str,
    ) -> tuple[str | None, str | None]:
        if instance.source_side is not None or instance.source_elf_id is not None:
            return instance.source_side, instance.source_elf_id
        source_side = self._opposite_side(target_side)
        source_elf_id = (
            battle.self_active_elf_id if source_side == "self" else battle.enemy_active_elf_id
        )
        return source_side, source_elf_id

    @staticmethod
    def _opposite_side(side: str) -> str:
        return "enemy" if side == "self" else "self"

    @staticmethod
    def _max_hp(state: BattleElfState) -> int | None:
        stats = loads_json(state.panel_stats_json, {})
        if not isinstance(stats, dict):
            return None
        value = stats.get("hp")
        if value is None:
            return None
        try:
            hp = int(value)
        except (TypeError, ValueError):
            return None
        return hp if hp > 0 else None

    @staticmethod
    def _panel_stats(state: BattleElfState) -> PanelStats | None:
        stats = loads_json(state.panel_stats_json, {})
        if not isinstance(stats, dict):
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
        except (KeyError, TypeError, ValueError):
            return None

    def _apply_hp_damage(
        self,
        state: BattleElfState,
        damage_value: int,
        max_hp: int,
        turn: int,
    ) -> dict:
        before_value = state.current_hp_value
        before_percent = state.current_hp_percent
        after_value = None
        survival = None
        from app.services.survival_service import clamp

        if state.current_hp_value is not None:
            state.current_hp_value, survival = clamp(
                self.db, state, turn, max(state.current_hp_value - damage_value, 0),
            )
            after_value = state.current_hp_value

        percent_delta = round((damage_value / max_hp) * 100, 4)
        if before_percent is not None:
            state.current_hp_percent = max(round(before_percent - percent_delta, 4), 0.0)
            if state.current_hp_percent == 0 and after_value is None:
                value, survival = clamp(self.db, state, turn, 0)
                if survival:
                    state.current_hp_value = after_value = value
            if survival:
                state.current_hp_percent = round(100 / max_hp, 4)
                percent_delta = round(before_percent - state.current_hp_percent, 4)
        elif after_value is not None:
            state.current_hp_percent = round((after_value / max_hp) * 100, 4)
        if state.current_hp_percent == 0 and after_value is None:
            # 最大生命已知、当前生命仅有百分比时，归零仍是确定的重放事实。
            state.current_hp_value = after_value = 0
        state.is_defeated = state.current_hp_value == 0 or state.current_hp_percent == 0
        return {
            "hp_value_before": before_value,
            "hp_value_after": state.current_hp_value,
            "hp_percent_before": before_percent,
            "hp_percent_after": state.current_hp_percent,
            "hp_percent_delta": percent_delta,
            "lethal_survival": survival,
        }

    def _secondary_heal_target(
        self, battle: Battle, source_side: str | None, source_elf_id: str | None,
        excluded_target: BattleElfState,
    ) -> BattleElfState | None:
        """优先使用记录中的来源精灵，未指定时取对侧场上精灵。"""
        heal_target = None
        if source_side and source_elf_id:
            heal_target = self._get_state(battle.battle_id, source_side, source_elf_id)
        if heal_target is None:
            heal_side = self._opposite_side(excluded_target.side)
            heal_elf_id = (
                battle.self_active_elf_id if heal_side == "self" else battle.enemy_active_elf_id
            )
            if heal_elf_id is not None:
                heal_target = self._get_state(battle.battle_id, heal_side, heal_elf_id)
        return heal_target

    def _apply_secondary_heal(
        self,
        *,
        battle: Battle,
        battle_event_id: str,
        source_side: str | None,
        source_elf_id: str | None,
        excluded_target: BattleElfState,
        heal_value: int,
        confidence: float,
    ) -> None:
        heal_target = self._secondary_heal_target(
            battle, source_side, source_elf_id, excluded_target,
        )
        if heal_target is None or heal_target.is_defeated or heal_target.current_hp_percent == 0:
            return

        max_hp = self._max_hp(heal_target)
        before_value = heal_target.current_hp_value
        if max_hp and before_value is not None and before_value + heal_value > max_hp:
            self.db.flush()
            if parent := self.db.get(BattleEvent, battle_event_id):
                EffectOperationExecutor(self.db).apply_overheal(
                    parent, heal_target, before_value, heal_value,
                )
        if heal_target.current_hp_value is not None:
            new_value = heal_target.current_hp_value + heal_value
            heal_target.current_hp_value = (
                min(new_value, max_hp) if max_hp is not None else new_value
            )
        if max_hp is not None and heal_target.current_hp_value is not None:
            heal_target.current_hp_percent = round((heal_target.current_hp_value / max_hp) * 100, 4)
        heal_target.is_defeated = (
            heal_target.current_hp_value == 0 or heal_target.current_hp_percent == 0
        )
        self._create_hp_resource_event(
            battle_id=battle.battle_id,
            battle_event_id=battle_event_id,
            source_side=excluded_target.side,
            source_elf_id=excluded_target.elf_id,
            target_side=heal_target.side,
            target_elf_id=heal_target.elf_id,
            change_type="heal",
            value=float(heal_value),
            before_value=before_value,
            after_value=heal_target.current_hp_value,
            confidence=confidence,
        )

    def _create_hp_resource_event(
        self,
        *,
        battle_id: str,
        battle_event_id: str,
        source_side: str | None,
        source_elf_id: str | None,
        target_side: str | None,
        target_elf_id: str | None,
        change_type: str,
        value: float,
        before_value: float | int | None,
        after_value: float | int | None,
        confidence: float,
        value_type: str = "value",
    ) -> None:
        self.db.add(
            ResourceChangeEvent(
                event_id=f"resource_event_{uuid4().hex}",
                battle_id=battle_id,
                battle_event_id=battle_event_id,
                resource_type="hp",
                change_type=change_type,
                source_side=source_side,
                source_elf_id=source_elf_id,
                target_side=target_side,
                target_elf_id=target_elf_id,
                value_type=value_type,
                value=value,
                before_value=float(before_value) if before_value is not None else None,
                after_value=float(after_value) if after_value is not None else None,
                confidence=confidence,
                manual_override=False,
            )
        )

    def _create_resource_event(
        self,
        *,
        battle_id: str,
        battle_event_id: str,
        resource_type: str,
        source_side: str | None,
        source_elf_id: str | None,
        target_side: str | None,
        target_elf_id: str | None,
        change_type: str,
        value: float,
        before_value: float | int | None,
        after_value: float | int | None,
        confidence: float,
        value_type: str = "value",
    ) -> None:
        self.db.add(
            ResourceChangeEvent(
                event_id=f"resource_event_{uuid4().hex}",
                battle_id=battle_id,
                battle_event_id=battle_event_id,
                resource_type=resource_type,
                change_type=change_type,
                source_side=source_side,
                source_elf_id=source_elf_id,
                target_side=target_side,
                target_elf_id=target_elf_id,
                value_type=value_type,
                value=value,
                before_value=float(before_value) if before_value is not None else None,
                after_value=float(after_value) if after_value is not None else None,
                confidence=confidence,
                manual_override=False,
            )
        )

    def _process_damage_observation(
        self,
        *,
        battle_id: str,
        target: BattleElfState,
        event_id: str,
        observed_damage: int,
        payload: dict,
    ) -> dict | None:
        """把自动结算伤害写入敌方实时面板估计。"""
        if target.side != "enemy":
            return None
        payload = dict(payload, defender_level=target.level)
        observation = ObservationEventInput(
            battle_id=battle_id,
            enemy_elf_id=target.elf_id,
            event_id=event_id,
            observation_type=ObservationType.DAMAGE_VALUE,
            observed_value=observed_damage,
            payload=payload,
        )
        estimate = EstimateService(self.db).record_observation(observation, commit=False)
        if estimate is None:
            return None
        summary = estimate.evidence_summary[-1] if estimate.evidence_summary else {}
        affected_stats = summary.get("affected_stats", [])
        return {
            "status": "estimate_updated",
            "battle_id": battle_id,
            "enemy_elf_id": target.elf_id,
            "event_id": event_id,
            "observation_type": ObservationType.DAMAGE_VALUE.value,
            "estimate_id": estimate.estimate_id,
            "affected_stats": affected_stats,
            "inferred_stat_count": len(affected_stats),
        }

    def _apply_after_settlement(
        self,
        *,
        instance: BattleEffectInstance,
        definition: EffectDefinition,
        battle_event_id: str,
        turn_number: int,
        resource_rule: dict,
    ) -> dict:
        rule = resource_rule.get("after_settlement") or {}
        layer_change = rule.get("layer_change")
        if layer_change not in {"halve_floor", "clear", "retain_half_ceil"}:
            return {"layers_before": instance.layers, "layers_after": instance.layers}

        layers_before = instance.layers
        conversion = {}
        if layer_change == "retain_half_ceil":
            if instance.effect_id != "effect_starfall_mark":
                raise ValueError("向上保留半层只用于守望星的星陨消费")
            instance.layers = starfall_remaining(instance.layers, half_consumption=True)
            instance.is_active = instance.layers > 0
        elif layer_change == "halve_floor":
            if instance.effect_id == "effect_burn":
                battle = self.db.get(Battle, instance.battle_id)
                holders = {current_ability(self.db, actor).get("description"): actor
                           for actor in active_states(self.db, battle).values()}
                after, poison = tactical.burn_after(layers_before, set(holders))
                instance.layers = self._cap_layers(after, definition.max_layers)
                if tactical.COAL in holders:
                    layer_change = "burn_growth"
                elif poison:
                    layer_change = "burn_to_poison"
                    conversion["conversion"] = self._burn_conversion(
                        battle, instance, definition, holders[tactical.FLAME], poison, turn_number,
                    )
                    if key := conversion["conversion"].get("battle_event_id"):
                        child = self.db.get(BattleEvent, key)
                        data = loads_json(child.payload_json, {})
                        data["trigger_battle_event_id"] = battle_event_id
                        child.payload_json = dumps_json(data)
            else:
                instance.layers = max(instance.layers // 2, 0)
            if instance.layers <= 0:
                instance.is_active = False
        elif layer_change == "clear":
            instance.layers = 0
            instance.is_active = False
        instance.last_updated_turn = turn_number
        self.db.add(
            EffectChangeEvent(
                event_id=f"effect_change_event_{uuid4().hex}",
                battle_id=instance.battle_id,
                battle_event_id=battle_event_id,
                turn_number=turn_number,
                change_type="settlement_layer_change",
                effect_instance_id=instance.instance_id,
                effect_id=instance.effect_id,
                effect_name=definition.effect_name,
                category=definition.category,
                target_side=instance.owner_side,
                target_elf_id=instance.owner_elf_id,
                target_skill_slot_id=instance.owner_skill_slot_id,
                owner_scope=instance.owner_scope,
                layers_before=layers_before,
                layers_after=instance.layers,
                duration_before=instance.remaining_turns,
                duration_after=instance.remaining_turns,
                source_skill_id=instance.source_skill_id,
                source_elf_id=instance.source_elf_id,
                reason=f"end_turn_after_settlement:{layer_change}",
                source=EventSource.SYSTEM_CALCULATED.value,
                manual_override=False,
            )
        )
        return {"layers_before": layers_before, "layers_after": instance.layers, **conversion}

    def _burn_conversion(
        self, battle: Battle, instance: BattleEffectInstance, definition: EffectDefinition,
        holder: BattleElfState, layers: int, turn: int,
    ) -> dict:
        """转换复用已有状态事件。新建的中毒实例不会倒插进本轮状态列表。"""
        target = self._resolve_target_state(battle, instance)
        poison = self.db.get(EffectDefinition, "effect_poison")
        if not target or target.is_defeated or target.current_hp_percent == 0:
            return dict(status="skipped", reason="无有效目标")
        form = self.db.get(ElfDefinition, target.runtime_form_elf_id or target.elf_id)
        types = loads_json(form.element_types_json, []) if form else []
        if not types or not poison or poison.deleted_at or poison.owner_scope != "elf":
            return dict(status="unknown", reason="中毒定义或目标系别缺失")
        if any(element_type_matches(t, "poison") for t in types):
            return dict(status="skipped", reason="毒系免疫")
        return self._apply_effect_from_settlement(
            battle=battle, turn_number=turn, source_instance=instance,
            source_definition=definition, target_definition=poison, target=target,
            layers=layers, settlement_phase="end_turn", holder=holder, types=types,
        )

    @staticmethod
    def _cap_layers(layers: int, max_layers: int | None) -> int:
        if max_layers is None:
            return max(layers, 0)
        return min(max(layers, 0), max_layers)

    @staticmethod
    def _expire_turn(turn_number: int, definition: EffectDefinition) -> int | None:
        if definition.default_duration_turns is None:
            return None
        return turn_number + definition.default_duration_turns

    @staticmethod
    def _phase_label(settlement_phase: str) -> str:
        labels = {
            "end_turn": "回合末",
            "switch_in": "入场",
            "post_attack": "攻击后",
            "induction": "引电满层",
            "skill_trigger": "技能即时触发",
        }
        return labels.get(settlement_phase, settlement_phase)

    def _skipped(self, instance: BattleEffectInstance, reason: str) -> dict:
        return {**self._base_summary(instance), "status": "skipped", "reason": reason}

    @staticmethod
    def _base_summary(instance: BattleEffectInstance) -> dict:
        return {
            "effect_instance_id": instance.instance_id,
            "effect_id": instance.effect_id,
            "owner_scope": instance.owner_scope,
            "owner_side": instance.owner_side,
            "owner_elf_id": instance.owner_elf_id,
            "layers": instance.layers,
        }
