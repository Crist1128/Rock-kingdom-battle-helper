"""将已确认的入场选择表转换为统一状态操作，不执行随机选择或写库。"""

from app.battle_engine.profile_rules import ProfileCase, ProfileValue

# 数值只来自选择表。这里定义统一状态的单位，不维护特性的赛季数值。
TRAIT_FIELDS = {
    "physical_attack": ("effect_trait_physical_attack", 10),
    "magic_attack": ("effect_trait_magic_attack", 10),
    "physical_defense": ("effect_trait_physical_defense", 10),
    "magic_defense": ("effect_trait_magic_defense", 10),
    "lifesteal": ("effect_trait_lifesteal", 1),
}
FLAT_FIELDS = {
    "power": ("effect_trait_power", 10),
    "energy": ("effect_trait_entry_cost", -1),
    "hits": ("effect_trait_hits", 1),
    "speed": ("effect_trait_entry_speed", 10),
}
ORDINARY_FIELDS = {
    "physical_attack": ("effect_physical_attack_down_layered", -10),
    "magic_attack": ("effect_magic_attack_down_layered", -10),
    "physical_defense": ("effect_physical_defense_down_layered", -10),
    "magic_defense": ("effect_magic_defense_down_layered", -10),
    "speed": ("effect_speed_down_layered", -10),
    "hits": ("effect_hit_count_down_layered", -1),
}


def entry_operation(effect: ProfileValue) -> dict:
    """拒绝无法精确表示的单位与时点，避免部分施加同一个组合结果。"""
    if effect.stage != "entry":
        raise ValueError("尚未接入该选择表时点")
    target = "actor_side" if effect.target == "actor" else "enemy_side"
    if effect.unit == "requested_layers":
        return dict(op_type="apply_effect", target=target,
                    effect_id=effect.field, layers=effect.value)
    if effect.unit in ("requested_energy_loss", "requested_energy_gain"):
        return dict(op_type="resource_change", target=target, resource_type="energy",
                    change_type="lose" if effect.unit.endswith("loss") else "gain",
                    value=effect.value, value_type="value")
    if effect.unit == "requested_max_hp_percent":
        return dict(op_type="resource_change", target=target, resource_type="hp",
                    change_type="heal", value=effect.value / 100, value_type="percent")
    fields = {
        "trait_percent_until_exit": TRAIT_FIELDS,
        "trait_flat_until_exit": FLAT_FIELDS,
        "ordinary_percent_until_exit": ORDINARY_FIELDS,
        "ordinary_flat_until_exit": ORDINARY_FIELDS,
    }.get(effect.unit, {})
    match = fields.get(effect.field)
    if not match or effect.value % match[1] or effect.value // match[1] <= 0:
        raise ValueError("选择表数值无法精确转换为当前状态单位")
    return dict(op_type="apply_effect", target=target,
                effect_id=match[0], layers=effect.value // match[1])


def entry_operations(case: ProfileCase) -> list[dict]:
    """先完整校验组合，再允许调用方在同一事件事务内执行。"""
    if case.pending:
        raise ValueError("该选择结果仍有未确认语义")
    return [entry_operation(effect) for effect in case.effects]
