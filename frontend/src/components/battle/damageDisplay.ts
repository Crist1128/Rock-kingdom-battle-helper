import { statName } from "@/lib/utils";
import type { AttackPreview } from "./healthProjection";
import type { BattleElfStateDict, BattleSkillSlotDict, SkillDamageTargetPreview } from "@/types/api";

type Defender = Pick<BattleElfStateDict, "current_hp_value" | "current_hp_percent" | "is_defeated">;
export type Knockout = "estimated" | "uncertain" | "defeated" | "unknown" | "short";

function numberOrNull(value?: number | null) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

export function previewFor(slot: BattleSkillSlotDict, elfId?: string) {
  const preview = slot.damage_preview;
  if (!preview || preview.status === "not_attack_skill" || preview.status === "skill_definition_missing") {
    return undefined;
  }
  if (!elfId) return preview.current_target ?? preview.targets?.find((item) => item.is_active_target);
  return preview.current_target?.elf_id === elfId
    ? preview.current_target
    : preview.targets?.find((item) => item.elf_id === elfId);
}

/** 使用后端的本次行动总伤害。百分比已经四舍五入，能比较 HP 时优先比较整数。 */
export function damageDisplay(target?: SkillDamageTargetPreview, elf?: Defender) {
  const calculated = target?.status === "calculated";
  const repeated = (target?.effective_use_count ?? 1) > 1;
  const total = calculated ? numberOrNull(target.effective_total_damage
    ?? (repeated ? null : target.single_use_total_damage ?? target.total_damage ?? target.damage_value)) : null;
  const maxHp = numberOrNull(target?.defender_max_hp);
  const reported = calculated ? numberOrNull(target.effective_total_damage_percent
    ?? (repeated ? null : target.damage_percent)) : null;
  const rawPercent = total !== null && maxHp ? total * 100 / maxHp : reported;
  const percent = reported ?? (rawPercent === null ? null : Math.round(rawPercent * 100) / 100);
  const hp = numberOrNull(elf?.current_hp_value);
  const remaining = numberOrNull(elf?.current_hp_percent ?? target?.current_hp_percent);
  let knockout: Knockout = "unknown";
  let reason = "";
  if (elf?.is_defeated || hp === 0 || remaining === 0) {
    knockout = "defeated";
    reason = "目标已倒下";
  } else if (!calculated || target.missing_parts?.length || (total === null && percent === null)) {
    reason = target?.missing_parts?.includes("skill_formation") && target.unknown_factors?.length
      ? target.unknown_factors.join("、")
      : target?.missing_parts?.length ? "缺 " + target.missing_parts.join("、") : "暂无可用伤害";
  } else {
    const byHp = hp !== null && total !== null ? total >= hp : null;
    const byPercent = remaining !== null && remaining <= 100 && rawPercent !== null
      ? rawPercent >= remaining : null;
    // 手动录入可能仅更新一种血量。两者得出相反结论时避免误报。
    const consistent = hp !== null && maxHp && remaining !== null
      && Math.round(hp * 100 / maxHp * 10000) === Math.round(remaining * 10000);
    if (byHp !== null && byPercent !== null && byHp !== byPercent && !consistent) {
      reason = "剩余 HP 与百分比判断不一致，请核对血量";
    } else if ((byHp ?? byPercent) === null) {
      reason = "缺少可比较的剩余血量";
    } else if (byHp ?? byPercent) {
      const uncertain = Boolean(target.unknown_factors?.length || (target.confidence ?? 1) < 1);
      knockout = uncertain ? "uncertain" : "estimated";
      const basis = byHp !== null ? `剩余 ${hp} HP` : `剩余 ${remaining}%`;
      reason = uncertain ? `可能斩杀，存在未确定因素 · ${basis}` : `理论斩杀 · ${basis}`;
    } else {
      knockout = "short";
      reason = hp !== null && total !== null ? `还差 ${hp - total} HP` : "未达到剩余血量";
    }
  }
  return { total, percent, rawPercent, knockout, reason };
}

/** 技能卡和目标血条共用单次行动的未取整伤害比例，避免百分比显示舍入造成假斩杀。 */
export function attackPreview(slot: BattleSkillSlotDict, defender?: BattleElfStateDict): AttackPreview | undefined {
  const target = previewFor(slot, defender?.elf_id);
  const { rawPercent, knockout } = damageDisplay(target, defender);
  if (rawPercent == null || rawPercent <= 0 || knockout === "unknown" || knockout === "defeated" ||
      slot.wish_unavailable || slot.charge_preview?.pending_power ||
      ["prepare", "locked", "waiting"].includes(slot.charge_preview?.phase ?? "")) return;
  return {
    name: slot.skill_name ?? slot.skill_id,
    percent: rawPercent,
    uncertain: Boolean(target?.unknown_factors?.length || (target?.confidence ?? 1) < 1),
  };
}

/** 只保存槽身份，悬停结束后用当前对局重新取已选技能，避免保留旧伤害。 */
export function highlightedAttack(
  choices: (BattleSkillSlotDict | null | undefined)[], ownerId: string | undefined,
  defender: BattleElfStateDict, hover: string | null, selectedId?: string | null, picked?: string,
) {
  const current = choices.filter((slot): slot is BattleSkillSlotDict => !!slot && slot.elf_id === ownerId);
  const selected = current.filter(slot => slot.skill_id === selectedId);
  const slot = current.find(item => item.slot_id === hover)
    ?? selected.find(item => item.slot_id === picked) ?? selected[0];
  return slot && attackPreview(slot, defender);
}

export function skillCost(slot: BattleSkillSlotDict) {
  // 明确返回 null 表示条件不足。只有旧接口未给字段时才显示基础费用。
  return slot.effective_energy_cost === undefined
    ? slot.current_energy_cost ?? slot.base_energy_cost ?? (slot.wish_attack ? 2 : null)
    : slot.effective_energy_cost;
}

export function damageBreakdown(target: SkillDamageTargetPreview) {
  if (target.damage_by_use?.length) {
    return target.damage_by_use.map(use => use.damage).join(" + ") + " = " + target.effective_total_damage + " HP";
  }
  const parts: string[] = [];
  if ((target.hit_count ?? 1) > 1) {
    parts.push(`单段 ${target.single_damage ?? "—"} × ${target.hit_count} 段`);
  }
  if ((target.effective_use_count ?? 1) > 1) {
    parts.push(`每次 ${target.single_use_total_damage ?? target.damage_value ?? "—"} × ${target.effective_use_count} 次`);
  }
  if (target.multipliers?.type != null) parts.push(`克制 ×${target.multipliers.type}`);
  if (target.multipliers?.stab != null) parts.push(`本系 ×${target.multipliers.stab}`);
  const weather = Number(target.multipliers?.weather);
  if (Number.isFinite(weather) && weather > 0 && weather !== 1) {
    parts.push(`天气 ×${weather}`);
  }
  const stage = Number(target.multipliers?.stat_stage);
  if (target.multipliers?.stat_stage != null && Number.isFinite(stage)) {
    const sources = (target.stat_modifiers ?? []).flatMap(item => {
      const value = Number(item.value);
      if (!Number.isFinite(value) || !item.stat) return [];
      const role = item.role === "attacker" ? "攻方" : "守方";
      const name = item.effect_name ?? (item.source === "entry_turn_stat" ? "入场加成" : "");
      return [`${role}${name ? "「" + name + "」" : ""}${statName(item.stat)} ${value > 0 ? "+" : ""}${Number((value * 100).toFixed(2))}%`];
    });
    parts.push(`攻防状态 ×${Number(stage.toFixed(4))}${sources.length ? "（" + sources.join("、") + "）" : ""}`);
  }
  if (target.unknown_factors?.length) parts.push("未计入 " + target.unknown_factors.join("、"));
  return parts.join(" · ");
}
