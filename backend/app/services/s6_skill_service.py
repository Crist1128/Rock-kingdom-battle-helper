"""S6 跨机制出招。试算和正式出招共享事实，补录只读取原出招冻结的结果。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.battle_engine.s6_catalog import reviewed
from app.calculation.switch_events import opponent_switched
from app.models.battle import Battle, BattleElfState
from app.models.effect import BattleEffectInstance
from app.models.event import BattleEvent, EffectChangeEvent, ResourceChangeEvent
from app.models.static import EffectDefinition, SkillDefinition
from app.services import resonance_service
from app.services.buff_service import protected_buff
from app.services.event_dependency_service import EventDependencies
from app.services.return_service import active_states
from app.services.s6_choices import allocations, random_result, redistribute, selection
from app.utils.json import loads_json

RESONANT = {"扫描", "高能脉冲"}
TARGET_POWER = {"复利", "捕获叶"}
POWER = TARGET_POWER | RESONANT | {"龙之传承", "草虫冲击", "追债", "糖酵解", "虫鸣", "下劈"}
DEFEAT_GROWTH = "流星火雨"


def resonance_stock(db: Session, battle: Battle, event: BattleEvent) -> dict:
    """双方同类魔法只解锁一次。按本人、本招的有效完成事件扣除，不要求当时在场。"""
    graph = EventDependencies.load(db, battle.battle_id)
    invalid = graph.invalid_ids()
    kinds = set()
    spent = 0
    for row in graph.events.values():
        if (
            row.event_id in invalid
            or row.event_id == event.event_id
            or row.turn_number > battle.turn_number
        ):
            continue
        data = loads_json(row.payload_json, {}) or {}
        if not isinstance(data, dict):
            continue
        if row.event_type == "effect_trigger" and data.get("resonance_used") == "heal":
            kinds.add("heal")
        if data.get("reason") == "leader_resonance" and row.event_type == "runtime_form_change":
            kinds.add("leader")
        if not isinstance(data.get("completed_use"), dict) or not row.skill_confirmed:
            continue
        if (row.skill_id or "").startswith(resonance_service.TEAM):
            kinds.add("wish")
        if (row.actor_side, row.actor_elf_id, row.skill_id) == (
            event.actor_side,
            event.actor_elf_id,
            event.skill_id,
        ):
            spent += data["completed_use"].get("resonance_spent", 0)
    return dict(kinds=sorted(kinds), spent=spent, available=max(0, len(kinds) - spent))


def recovered_energy(db: Session, event: BattleEvent) -> dict:
    """只累计有效的在场实得能量，排除手动校正和替补恢复。"""
    from app.services.entry_service import resolve_entry

    actor = db.scalar(
        select(BattleElfState).where(
            BattleElfState.battle_id == event.battle_id,
            BattleElfState.side == event.actor_side,
            BattleElfState.elf_id == event.actor_elf_id,
            BattleElfState.deleted_at.is_(None),
        )
    )
    graph = EventDependencies.load(db, event.battle_id)
    invalid = graph.invalid_ids()
    gained = 0
    for row in db.scalars(
        select(ResourceChangeEvent).where(
            ResourceChangeEvent.battle_id == event.battle_id,
            ResourceChangeEvent.resource_type == "energy",
            ResourceChangeEvent.target_side == event.actor_side,
            ResourceChangeEvent.target_elf_id == event.actor_elf_id,
            ResourceChangeEvent.change_type.in_(("gain", "recover", "restore")),
            ResourceChangeEvent.deleted_at.is_(None),
        )
    ):
        source = graph.events.get(row.battle_event_id)
        if (
            not source
            or source.event_id in invalid
            or source.event_id == event.event_id
            or source.turn_number > event.turn_number
        ):
            continue
        if not actor or not resolve_entry(
            db,
            actor,
            source.turn_number,
            order=source.action_order,
            created=source.created_at,
            live=False,
        ):
            continue
        if row.before_value is None or row.after_value is None:
            return dict(unknown=["糖酵解缺少回能前后值"])
        gained += max(0, int(row.after_value - row.before_value))
    return dict(energy_gained=gained, value=15 * gained)


def target_power(db: Session, name: str, target: BattleElfState | None, effects: list) -> dict:
    """只读当前目标身上的异常和普通减益，排除双方阵营印记。"""
    if not target:
        return dict(unknown=["缺少目标精灵"])
    layers = 0
    for row in effects:
        if (
            not row.is_active
            or row.deleted_at
            or row.owner_scope != "elf"
            or row.owner_side != target.side
            or row.owner_elf_id != target.elf_id
        ):
            continue
        if name == "捕获叶":
            if row.effect_id == "effect_leech_seed":
                layers += row.layers
        else:
            definition = db.get(EffectDefinition, row.effect_id)
            if not definition or definition.deleted_at:
                return dict(unknown=["目标减益定义缺失"])
            if definition.polarity == "negative" and not protected_buff(definition):
                layers += row.layers
    if name == "捕获叶":
        return dict(value=20 * layers, mode="current_percent_add", layers=layers)
    return dict(value=50 if layers else 0, layers=layers)


def steps(
    db: Session,
    battle: Battle,
    event: BattleEvent,
    name: str,
    count: int,
    target: BattleElfState | None = None,
    effects: list | None = None,
) -> list[dict]:
    """每次使用至多消耗一份共鸣，段数修正先于连击倍率和固定段数。"""
    facts = {}
    if name in RESONANT:
        facts = resonance_stock(db, battle, event)
    elif name in {"龙之传承", "草虫冲击"}:
        switched = opponent_switched(db, event)
        amount = 200 if name == "龙之传承" else 90
        facts = dict(
            value=amount if switched else 0, ignore_resistance=switched and name == "草虫冲击"
        )
    elif name == "虫鸣":
        from app.services.formation_service import confirmed_slots

        team = db.scalars(
            select(BattleElfState).where(
                BattleElfState.battle_id == battle.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.deleted_at.is_(None),
            )
        )
        slots = [confirmed_slots(db, actor) for actor in team]
        if not slots or not all(slots):
            facts = dict(unknown=["队伍携带技能尚未录齐，需按实战确认连击数"])
        else:
            facts = dict(
                carried=sum(s.skill_id == event.skill_id for group in slots for _, s in group)
            )
    elif name == "糖酵解":
        facts = recovered_energy(db, event)
    elif name == "下劈":
        facts = dict(double_fixed=True)
    elif name == "追债":
        target = target or opponent(db, battle, event.actor_side)
        if not target:
            facts = dict(unknown=["缺少目标精灵"])
        else:
            graph = EventDependencies.load(db, battle.battle_id)
            invalid = graph.invalid_ids()
            healed = any(
                row.battle_event_id not in invalid and row.battle_event_id != event.event_id
                for row in db.scalars(
                    select(ResourceChangeEvent)
                    .join(
                        BattleEvent,
                        ResourceChangeEvent.battle_event_id == BattleEvent.event_id,
                    )
                    .where(
                        BattleEvent.battle_id == battle.battle_id,
                        BattleEvent.turn_number == battle.turn_number,
                        ResourceChangeEvent.resource_type == "hp",
                        ResourceChangeEvent.deleted_at.is_(None),
                        ResourceChangeEvent.target_side == target.side,
                        ResourceChangeEvent.target_elf_id == target.elf_id,
                        ResourceChangeEvent.after_value > ResourceChangeEvent.before_value,
                        ResourceChangeEvent.change_type.in_(("heal", "gain", "recover")),
                    )
                )
            )
            facts = dict(value=3 if healed else 0, mode="current_multiply")
    elif name in TARGET_POWER:
        if effects is None:
            target = opponent(db, battle, event.actor_side)
            effects = list(
                db.scalars(
                    select(BattleEffectInstance).where(
                        BattleEffectInstance.battle_id == battle.battle_id,
                        BattleEffectInstance.is_active.is_(True),
                    )
                )
            )
        facts = target_power(db, name, target, effects)
    result = []
    for i in range(1, count + 1):
        charged = i <= facts.get("available", 0)
        value = 50 if charged and name == "扫描" else facts.get("value", 0)
        result.append(
            dict(
                use_index=i,
                source=name,
                conditions=facts,
                unknown=facts.get("unknown", []),
                resonance=charged,
                hit_delta=2 if charged and name == "高能脉冲" else facts.get("carried", 0),
                current_attack=dict(mode=facts.get("mode", "current_add"), value=value)
                if value
                else None,
            )
        )
    return result


def opponent(db: Session, battle: Battle, side: str) -> BattleElfState | None:
    return active_states(db, battle).get("enemy" if side == "self" else "self")


def freeze_effects(
    db: Session,
    battle: Battle,
    event: BattleEvent,
    skill: SkillDefinition,
    cost: int | None,
    count: int,
) -> list[dict]:
    """额外使用逐次扣费，提前冻结对手能量、换入和应对事实。"""
    name = reviewed(skill)
    if name not in {
        "风隐",
        "截拳",
        "玻璃珠",
        "重金属粉尘",
        "画地为牢",
        "力场护盾",
        "结网",
        "万毒鸩羽",
        "感光",
        "自体传播",
        "墓地鬼火",
        "暗箱操作",
        "感应起电",
        "雪迷",
        "转圈圈",
        "破溃",
        "绝情蛊",
        "花香瘴",
        "跃跃欲试",
        "合劲",
        "土壤液化",
        "灯笼果",
        "毛线团",
        "坏死",
        "巴掌",
        "焚尽",
        "焚毁",
        "测不准原理",
        "群飞",
        "迁飞扩散",
        "薄纱环",
        "超声波",
        "敬礼",
        "破防",
    }:
        return []
    data = loads_json(event.payload_json, {}) or {}
    flags = data.get("condition_flags") or {}
    facts = dict(name=name)
    if name in {"自体传播", "墓地鬼火"}:
        actors = active_states(db, battle)
        actor = actors.get(event.actor_side)
        target = actors.get("enemy" if event.actor_side == "self" else "self")
        facts.update(
            enemy_energy=target.energy if target else None,
            energy=actor.energy if actor else None,
            cost=cost,
        )
    if name in {"转圈圈", "雪迷", "坏死", "迁飞扩散"}:
        facts["switched"] = opponent_switched(db, event)
    if name == "坏死" and facts["switched"]:
        facts["inherited"] = inherited_poison(db, event)
    if name == "敬礼":
        facts["responses"] = responses(db, event)
    if name == "超声波":
        facts["option"] = selection(data, "ultrasound")
        facts["response"] = flags.get("response_defense_success")
    if name in {"群飞", "迁飞扩散"}:
        facts["allocations"] = allocations(data)
    if name in {"测不准原理", "薄纱环"}:
        facts.update(random_result(db, name, data))
    if name == "合劲":
        from app.services.live_rule_service import _previous_fact

        facts["previous"] = _previous_fact(
            db,
            battle.battle_id,
            event.turn_number,
            event.actor_side,
            event.actor_elf_id,
            "previous_response",
        )
    flag = {
        "截拳": "response_status_success",
        "绝情蛊": "response_status_success",
        "土壤液化": "response_status_success",
        "花香瘴": "response_defense_success",
        "暗箱操作": "response_defense_success",
        "跃跃欲试": "response_defense_success",
        "毛线团": "response_attack_success",
        "玻璃珠": "response_attack_success",
        "重金属粉尘": "response_defense_success",
        "力场护盾": "response_attack_success",
        "结网": "response_attack_success",
        "感应起电": "burst_active",
    }.get(name)
    if flag:
        facts["trigger"] = flags.get(flag, data.get(flag))
    return [dict(facts, use_index=i) for i in range(1, count + 1)]


def lantern(executor, event: BattleEvent) -> list[dict]:
    """仅在全部候选能量已知时，按能量、阵容顺序选择未力竭的替补。"""
    rows = list(
        executor.db.scalars(
            select(BattleElfState)
            .where(
                BattleElfState.battle_id == event.battle_id,
                BattleElfState.side == event.actor_side,
                BattleElfState.deleted_at.is_(None),
                BattleElfState.is_defeated.is_(False),
                BattleElfState.is_active_elf.is_(False),
                BattleElfState.elf_id != event.actor_elf_id,
            )
            .order_by(BattleElfState.energy, BattleElfState.lineup_order)
        )
    )
    if not rows:
        return [dict(status="skipped", reason="没有可回复的替补")]
    if any(row.energy is None for row in rows):
        return [dict(status="unknown", reason="替补能量未知")]
    first = rows[0]
    before = first.energy
    after = executor._apply_energy_resource_change(first, "gain", 5)
    executor._add_resource_event_for_state(
        battle_event=event,
        state=first,
        resource_type="energy",
        change_type="gain",
        value=5,
        value_type="fixed",
        before_value=before,
        after_value=after,
    )
    return [
        dict(
            status="executed",
            operation="resource_change",
            target_elf_id=first.elf_id,
            before_value=before,
            after_value=after,
        )
    ]


def execute(executor, event: BattleEvent, payload: dict, facts: dict) -> list[dict]:
    """整招成功后逐次执行，独立伤害和技能事件复用同一套免疫与变更记录。"""
    from app.services.buff_service import CUTE, apply_cute_growth
    from app.services.grating_service import GRATING
    from app.services.live_rule_service import execute_with_immunity

    name = facts["name"]
    trigger = facts.get("trigger")
    if "trigger" in facts and trigger is None:
        return [dict(status="unknown", reason=f"{name}的触发条件未确认")]

    def apply(key: str, layers: int, own: bool = False, **extra) -> list[dict]:
        if layers <= 0:
            return []
        return execute_with_immunity(
            executor,
            event,
            payload,
            [
                dict(
                    op_type="apply_effect",
                    effect_id=key,
                    layers=layers,
                    target="actor_side" if own else "enemy_side",
                    **extra,
                )
            ],
        )

    if name in {"结网", "重金属粉尘", "画地为牢"}:
        from app.seed.s6_effects import ensure_s6_effect
        from app.services.s6_defense_service import DUST, LOCK, NET

        key = {"结网": NET, "重金属粉尘": DUST, "画地为牢": LOCK}[name]
        if name == "结网" and not trigger:
            return []
        ensure_s6_effect(executor.db, key)
        return apply(key, 2 if name == "重金属粉尘" and trigger else 1, key != LOCK)
    if name == "力场护盾" and trigger:
        return [
            dict(
                status="executed",
                operation="schedule_field",
                due_turn=event.turn_number + 1,
                side=event.actor_side,
                elf_id=event.actor_elf_id,
            )
        ]
    if name == "万毒鸩羽":
        if facts.get("defense_response_event_id"):
            payload["defense_response_event_id"] = facts["defense_response_event_id"]
        if facts.get("unknown"):
            return [dict(status="unknown", reason=facts["unknown"])]
        return apply("effect_poison", facts["poison"]) + apply("effect_poison_mark", facts["marks"])
    if name == "截拳" and trigger:
        if facts["use_index"] != 1:
            return []
        changes = executor.execute_operations_for_event(
            event,
            [
                dict(
                    op_type="interrupt_action",
                    target="responded_skill",
                    condition="response_status_success",
                    reason="截拳应对状态成功",
                ),
                dict(
                    op_type="resource_change",
                    resource_type="energy",
                    change_type="gain",
                    target="actor_side",
                    value_from="responded_skill_energy_cost",
                    condition="response_status_success",
                ),
            ],
        )
        payload["interrupted_actions"] = loads_json(event.payload_json, {}).get(
            "interrupted_actions", []
        )
        return changes
    if name == "破防":
        result = apply("effect_dual_defense_down_layered", 8)
        if (payload.get("condition_flags") or {}).get("response_defense_success"):
            key = executor._responded_skill_id(event)
            skill = executor.db.get(SkillDefinition, key) if key else None
            battle = executor.db.get(Battle, event.battle_id)
            target = opponent(executor.db, battle, event.actor_side)
            if target and skill and not skill.deleted_at and skill.battle_category == "defense":
                payload["interrupt_cooldown"] = dict(
                    side=target.side,
                    elf_id=target.elf_id,
                    skill_id=key,
                    turns=2,
                    available_turn=event.turn_number + 3,
                )
            else:
                result.append(dict(status="unknown", reason="被应对防御技能未确认"))
        return result
    if name == "巴掌":
        return apply(CUTE, 1, True)
    if name in {"群飞", "迁飞扩散", "薄纱环", "测不准原理"} and facts["use_index"] > 1:
        return [dict(status="unknown", reason="额外使用的随机结果须单独补录")]
    if name in {"群飞", "迁飞扩散"}:
        if name == "迁飞扩散" and not facts["switched"]:
            return []
        return redistribute(executor, event, facts["allocations"], replace=name == "群飞")
    if name in {"薄纱环", "测不准原理"}:
        if not facts.get("result"):
            return [dict(status="unknown", reason="随机结果未确认")]
        return [row for key, n, own in facts["result"] for row in apply(key, n, own)]
    if name == "敬礼":
        return apply("effect_physical_attack_up_layered", 8 + 4 * facts["responses"], True)
    if name == "超声波":
        if facts["option"] == "permanent" and facts["response"] is True:
            from app.services.buff_service import ensure_buff_definitions

            key = "effect_skill_permanent_power"
            ensure_buff_definitions(executor.db, [dict(effect_id=key)])
            return apply(key, 2, True)
        if facts["option"] == "discount" or facts["response"] is False:
            return apply("effect_skill_power_up_layered", 2, True)
        return [dict(status="unknown", reason="超声波选择或应对防御未确认")]
    if name == "坏死":
        results = []
        if facts.get("switched") and facts.get("inherited") is None:
            results.append(dict(status="unknown", reason="缺少离场者的中毒层数"))
        if facts.get("inherited"):
            results.extend(apply("effect_poison", facts["inherited"]))
        return results + apply("effect_poison", 3)
    if name in {"焚尽", "焚毁"}:
        own = name == "焚尽"
        side = event.actor_side if own else ("enemy" if event.actor_side == "self" else "self")
        sources = list(
            executor.db.scalars(
                select(BattleEffectInstance).where(
                    BattleEffectInstance.battle_id == event.battle_id,
                    BattleEffectInstance.is_active,
                    BattleEffectInstance.deleted_at.is_(None),
                    BattleEffectInstance.owner_scope == "side",
                    BattleEffectInstance.owner_side == side,
                    BattleEffectInstance.category == "mark",
                )
            )
        )
        removed = executor.execute_operations_for_event(
            event,
            [
                dict(op_type="remove_effect", target=side, effect_id=row.effect_id)
                for row in sources
            ],
        )
        layers = sum(row["layers_before"] for row in removed if row["status"] == "executed")
        stat = "physical" if own else "magic"
        return removed + apply(f"effect_{stat}_attack_up_layered", layers * (3 if own else 2), True)
    if name == "感光":
        from app.services.grating_service import ensure_grating

        ensure_grating(executor.db)
        return apply(GRATING, 7, True)
    if name == "灯笼果":
        return lantern(executor, event)
    if name in {"自体传播", "墓地鬼火"}:
        enemy = facts["enemy_energy"]
        if enemy is None:
            return [dict(status="unknown", reason="敌方能量未知")]
        if name == "墓地鬼火":
            return apply("effect_magic_attack_up_layered", 14 - enemy, True)
        if facts["energy"] is None or facts["cost"] is None:
            return [dict(status="unknown", reason="支付后能量未知")]
        remaining = facts["energy"] - facts["cost"] * facts["use_index"]
        return apply("effect_leech_seed", remaining - enemy)
    if name == "暗箱操作":
        return [
            row
            for stat in ("attack", "defense")
            for row in apply(f"effect_dual_{stat}_down_layered", 12 if trigger else 5, not trigger)
        ]
    if name == "合劲":
        result = apply("effect_physical_attack_up_layered", 8, True)
        if facts["previous"] is None:
            result.append(dict(status="unknown", reason="本人上回合应对未知"))
        elif facts["previous"]:
            result.extend(
                executor.execute_operations_for_event(
                    event,
                    [
                        dict(
                            op_type="resource_change",
                            target="actor_side",
                            resource_type="energy",
                            change_type="gain",
                            value=6,
                            value_type="fixed",
                        )
                    ],
                )
            )
        return result
    if name == "雪迷":
        return apply("effect_freeze", 8 if facts["switched"] else 2)
    if name == "转圈圈" and facts["switched"]:
        return apply(CUTE, 1)
    if name in {"绝情蛊", "花香瘴"}:
        return apply(
            "effect_poison_mark" if trigger else "effect_poison", 1 if name == "绝情蛊" else 2
        )
    if name == "土壤液化" and trigger:
        return apply("effect_switch_lock", 1, remaining_turns=3)
    if name == "感应起电" and trigger:
        return [
            dict(row, condition="burst_active", effect_key=f"skill:{event.skill_id}:induction")
            for row in apply("effect_induction", 1)
        ]
    if name == "跃跃欲试":
        return apply_cute_growth(
            executor,
            event,
            dict(
                effect_id="effect_skill_permanent_power",
                layers=4 if trigger else 1,
            ),
        )
    if name == "毛线团" and trigger:
        return apply_cute_growth(
            executor,
            event,
            dict(
                effect_id="effect_skill_permanent_dual_attack",
                layers=5,
            ),
        )
    if name == "破溃":
        return executor.execute_operations_for_event(
            event,
            [
                dict(
                    op_type="trigger_status_damage_now",
                    effect_id="effect_poison",
                    target="enemy_side",
                )
            ],
        )
    return []


def inherited_poison(db: Session, event: BattleEvent) -> int | None:
    """从这次换入时的清除记录读取离场者层数，不能累加过去已失效的实例。"""
    from app.calculation.switch_events import turn_switches

    switches = [
        row
        for row in turn_switches(db, event.battle_id, event.turn_number)
        if row.actor_side != event.actor_side
        and row.actor_elf_id != row.target_elf_id
        and (not event.target_elf_id or row.target_elf_id == event.target_elf_id)
    ]
    if not switches:
        return None
    row = max(switches, key=lambda item: item.created_at)
    return sum(
        n or 0
        for n in db.scalars(
            select(EffectChangeEvent.layers_before).where(
                EffectChangeEvent.battle_event_id == row.event_id,
                EffectChangeEvent.change_type == "switch_clear",
                EffectChangeEvent.effect_id == "effect_poison",
                EffectChangeEvent.target_elf_id == row.actor_elf_id,
                EffectChangeEvent.deleted_at.is_(None),
            )
        )
    )


def responses(db: Session, event: BattleEvent) -> int:
    """敬礼只统计本人已确认的成功应对，合并原行动、连击和防御补录。"""
    graph = EventDependencies.load(db, event.battle_id)
    invalid = graph.invalid_ids()
    counted = set()
    actor = event.actor_side, event.actor_elf_id
    for row in graph.events.values():
        if (
            row.event_id in invalid
            or row.event_id == event.event_id
            or row.turn_number > event.turn_number
            or row.event_type not in ("skill_use", "damage", "combo_damage")
        ):
            continue
        data = loads_json(row.payload_json, {}) or {}
        if data.get("skill_completion") in ("unknown", "interrupted"):
            continue
        flags = data.get("condition_flags") or {}
        if row.event_type != "skill_use" and data.get("defense_skill_id"):
            if (
                actor == (row.target_side, row.target_elf_id)
                and data.get("response_attack_success") is True
                and data.get("hit_result") not in ("missed", "unknown")
            ):
                counted.add(
                    data.get("defense_response_event_id")
                    or data.get("action_event_id")
                    or row.event_id
                )
            continue
        if (
            actor == (row.actor_side, row.actor_elf_id)
            and data.get("completed_use")
            and any(
                flags.get(f"response_{kind}_success") is True
                for kind in ("attack", "defense", "status")
            )
        ):
            counted.add(data.get("action_event_id") or row.event_id)
    return len(counted)


def slap_cost(db: Session, event: BattleEvent) -> dict:
    """只预判萌化资格。光栅在正式施加时抵消，不追补能量。"""
    from app.services.buff_service import CUTE, cute_increment

    before = db.scalar(
        select(BattleEffectInstance.layers).where(
            BattleEffectInstance.battle_id == event.battle_id,
            BattleEffectInstance.owner_side == event.actor_side,
            BattleEffectInstance.owner_elf_id == event.actor_elf_id,
            BattleEffectInstance.effect_id == CUTE,
            BattleEffectInstance.is_active.is_(True),
            BattleEffectInstance.deleted_at.is_(None),
        )
    )
    gain, reason = cute_increment(
        db,
        event.battle_id,
        event.actor_side,
        event.actor_elf_id,
        before or 0,
        1,
    )
    delta = -4 if gain else 0
    return dict(
        energy_cost_delta=delta,
        items=[
            dict(
                source="巴掌",
                status="unknown" if reason == "cute_stage_unknown" else "resolved",
                energy_cost_delta=delta,
                reason=reason,
            )
        ],
    )
