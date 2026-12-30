"""局内实际等级、三费历史和换级前后面板。"""

from sqlalchemy.orm import Session

from app.calculation.formula_context import PanelStats
from app.calculation.levels import GUARD, WISH
from app.calculation.stat_calculator import IndividualTalentDistribution, StatCalculator
from app.models.battle import BattleElfState
from app.services.entry_service import current_ability
from app.services.estimate_service import EstimateService
from app.services.event_dependency_service import EventDependencies
from app.utils.json import dumps_json, loads_json


def pending_wish(db: Session, state: BattleElfState) -> dict[str, int]:
    """每次成功使用只在下一次入场兑现，返场、换位和作废均以事件为准。"""
    if state.leader_form_id or current_ability(db, state).get("name") != WISH:
        return {}
    graph = EventDependencies.load(db, state.battle_id)
    invalid = graph.invalid_ids()
    earned = {}
    spent = set()
    for event in graph.events.values():
        if event.event_id in invalid:
            continue
        data = loads_json(event.payload_json, {})
        if not isinstance(data, dict):
            continue
        if event.actor_side == state.side and data.get("wish_uses"):
            earned[event.event_id] = data["wish_uses"]
        if event.target_side == state.side and event.target_elf_id == state.elf_id:
            spent.update(data.get("wish_sources", {}))
    return {key: count for key, count in earned.items() if key not in spent}


def guard_peak(db: Session, state: BattleElfState) -> int:
    """仅计算曾持有守护时达到的等级，降级不扣回已获得的物攻。"""
    peak = state.level
    graph = EventDependencies.load(db, state.battle_id)
    invalid = graph.invalid_ids()
    for event in graph.events.values():
        if event.event_id in invalid or event.event_type not in {"level_change", "turn_end"}:
            continue
        data = loads_json(event.payload_json, {}) or {}
        for change in data.get("level_changes", []):
            if change["state_id"] == state.state_id and change.get("ability") == GUARD:
                peak = max(peak, change["before"], change["after"])
    return peak


def _panel(
    db: Session, state: BattleElfState, level: int, *, original: bool = False,
) -> PanelStats:
    service = EstimateService(db)
    nature_id = state.nature_id
    talents = loads_json(state.individual_talent_distribution_json, None)
    if state.side == "enemy":
        estimate = service._find_estimate(state.battle_id, state.elf_id)
        if estimate:
            config = loads_json(estimate.default_config_json, {}) or {}
            nature_id = config.get("nature_id") or nature_id
            talents = config.get("individual_talent_distribution", talents)
    if not nature_id or talents is None:
        raise ValueError("缺少性格或个体资质，请先设置培养配置再调整等级")
    elf_id = state.elf_id if original else (state.runtime_form_elf_id or state.elf_id)
    return StatCalculator.calculate_panel_stats(
        service._elf_to_base_talent_block(service._require_elf(elf_id)),
        IndividualTalentDistribution(**talents),
        service._nature_to_rule(service._require_nature(nature_id)),
        level,
    )


def refresh_estimate(db: Session, state: BattleElfState) -> None:
    """原始观测保留在证据表。不同等级不能共用绝对面板约束。"""
    if state.side != "enemy":
        return
    estimate = EstimateService(db)._find_estimate(state.battle_id, state.elf_id)
    if not estimate:
        return
    panel = _panel(db, state, state.level, original=True)
    estimate.default_panel_json = estimate.estimated_panel_json = dumps_json(panel)
    estimate.stat_constraints_json = dumps_json({})
    estimate.confidence_json = dumps_json({})
    estimate.unknown_factors_json = dumps_json(["等级已变更，原等级的数值约束已停用"])


def change(db: Session, state: BattleElfState, level: int, reason: str) -> dict:
    """保留损失值。敌方仅有百分比时用当时的估计生命上限折算，不伪造精确血量。"""
    before = loads_json(state.panel_stats_json, {}) or {}
    previous = before
    if not previous.get("hp"):
        estimate = EstimateService(db)._find_estimate(state.battle_id, state.elf_id)
        previous = (loads_json(estimate.estimated_panel_json, {}) or {}) if estimate else {}
    new = _panel(db, state, level)
    old_max = previous.get("hp") or _panel(db, state, state.level).hp
    old_hp = state.current_hp_value
    old_pct = state.current_hp_percent
    if state.is_defeated:
        old_hp = 0
    elif old_hp is None and old_pct is not None:
        old_hp = max(1, round(old_max * old_pct / 100)) if old_pct > 0 else 0
    report = dict(
        state_id=state.state_id, side=state.side, elf_id=state.elf_id, reason=reason,
        ability=current_ability(db, state).get("name"),
        before=state.level, after=level, panel_before=before,
        max_hp_before=old_max, max_hp_after=new.hp,
        hp_before=state.current_hp_value, percent_before=old_pct,
        defeated_before=state.is_defeated,
    )
    if old_hp is not None:
        hp = max(0, new.hp - max(0, old_max - old_hp)) if old_hp > 0 else 0
        state.current_hp_percent = hp * 100 / new.hp
        if state.current_hp_value is not None or hp == 0:
            state.current_hp_value = hp
        state.is_defeated = hp == 0
    state.level = level
    if state.side == "self" or state.runtime_form_elf_id or before.get("hp"):
        state.panel_stats_json = dumps_json(new)
    refresh_estimate(db, state)
    return dict(
        report, panel_after=loads_json(state.panel_stats_json, {}),
        hp_after=state.current_hp_value, percent_after=state.current_hp_percent,
        defeated_after=state.is_defeated,
    )
