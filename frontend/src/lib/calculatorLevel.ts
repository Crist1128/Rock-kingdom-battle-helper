import type { DamageCalculatorTalentInput } from "@/types/api";

interface LevelForm {
  level: number;
  imported_level?: number;
  imported_talents: DamageCalculatorTalentInput | null;
  nature_id: string;
  use_panel_stats: boolean;
}

// 只有原封不动的战斗面板可按培养重算。手动面板已是最终值。
export function canRebuildPanel(form: LevelForm) {
  return form.imported_level != null && !!form.nature_id && form.imported_talents != null;
}

export function changeCalculatorLevel<T extends LevelForm>(form: T, level: number): T {
  const recalculate = canRebuildPanel(form) && level !== form.imported_level;
  return { ...form, level, use_panel_stats: form.use_panel_stats && !recalculate };
}
