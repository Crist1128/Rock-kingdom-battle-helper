import type { DamageCalculatorModifierInput } from "@/types/api";

type LayerField = `attacker_${"physical" | "magic"}_attack_${"up" | "down"}_layers`
  | `defender_${"physical" | "magic"}_defense_${"up" | "down"}_layers`;

/** 提交原始层数，避免先算成 JS 循环小数导致整点伤害少 1。 */
export function statLayers(form: Record<LayerField, string>, category?: string | null) {
  const kind = category === "magic" ? "magic" : "physical";
  const read = (key: LayerField) => {
    const n = Number(form[key]);
    return Number.isFinite(n) ? Math.max(0, Math.floor(n)) : 0;
  };
  const layers = {
    attack_up: read(`attacker_${kind}_attack_up_layers`),
    attack_down: read(`attacker_${kind}_attack_down_layers`),
    defense_up: read(`defender_${kind}_defense_up_layers`),
    defense_down: read(`defender_${kind}_defense_down_layers`),
  };
  return Object.values(layers).some(Boolean) ? layers : null;
}

export function stagePreview(layers: DamageCalculatorModifierInput["stat_layers"]) {
  return layers ? (10 + layers.attack_up + layers.defense_down)
    / (10 + layers.attack_down + layers.defense_up) : null;
}
