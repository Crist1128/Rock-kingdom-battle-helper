import type { AilmentPreview } from "@/types/api";

export interface AttackPreview {
  name: string;
  percent: number;
  uncertain: boolean;
}

const round = (n: number) => Number(n.toFixed(4));
export const formatPercent = (value: number) => `${Number(value.toFixed(2))}%`;

/** 冻结只占用一段斩杀线，不能把已由冻结归零的余量再扣一次。 */
export function projectHealth(current: number, preview?: AilmentPreview | null, attack?: AttackPreview) {
  const items = preview?.items ?? [];
  const freeze = items.find(item => item.effect_id === "effect_freeze");
  const threshold = Math.min(100, freeze?.threshold_percent ?? 0);
  const limit = freeze?.clears_on_return ? 0 : threshold;
  const afterHit = Math.max(0, round(current - (attack?.percent ?? 0)));
  let remaining = afterHit;
  let kind: "direct" | "freeze" | "end" | "remaining" = "remaining";
  let unknown = Boolean(attack?.uncertain);
  let gain = 0;
  let loss = 0;
  if (afterHit <= 0) kind = "direct";
  else if (afterHit <= threshold) kind = "freeze";

  // 顺序采用后端项目顺序，先扣血后再回到满血的空间取决于本次技能伤害。
  const steps = [];
  for (const item of items) {
    if (kind !== "remaining") break;
    if (item === freeze) continue;
    const healing = item.gain_percent != null;
    const amount = healing
      ? round(Math.min(100 - remaining, item.heal_percent ?? item.gain_percent ?? 0))
      : Math.min(remaining, item.loss_percent);
    if (healing) gain += amount;
    else loss += amount;
    remaining = round(remaining + (healing ? amount : -amount));
    if (["资料不足", "估算", "最大生命未知"].includes(item.reason ?? "") ||
        item.reason?.includes("血气")) unknown = true;
    steps.push({ item, amount, healing });
    if (remaining <= limit) kind = "end";
  }
  const lethal = kind !== "remaining";
  const label = kind === "direct" ? "直接斩杀" : kind === "freeze" ? "冻结斩杀"
    : kind === "end" ? "回合末斩杀" : `预计剩余 ${formatPercent(remaining)}`;
  return {
    threshold, freeze, steps, afterHit, gain, loss, kind, lethal, unknown,
    remaining: lethal ? 0 : remaining,
    label: unknown && lethal ? `可能${label}` : label,
  };
}

/** 按同一套时序找首次力竭的伤害。寄生可能先回血，不能直接累加色带宽度。 */
export function minimumLethalDamage(current: number, preview?: AilmentPreview | null, maxHp?: number | null) {
  if (current <= 0 || current > 100 || !Number.isFinite(current)) return null;
  if (preview?.items.some(item => item.reason && (
    ["资料不足", "最大生命未知"].includes(item.reason) || item.reason.includes("血气")
  ))) return null;
  // 与后端血量百分比的四位小数精度一致。已知面板时直接在整数 HP 上查找。
  const maximum = maxHp && Number.isSafeInteger(maxHp) && maxHp > 0 ? maxHp : null;
  const percentOf = (units: number) => maximum ? units * 100 / maximum : units / 10000;
  let low = 0;
  let high = maximum ?? 1000000;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    const hit = projectHealth(current, preview, { name: "", percent: percentOf(mid), uncertain: false });
    if (hit.lethal) high = mid;
    else low = mid + 1;
  }
  return {
    percent: round(percentOf(low)), hp: maximum ? low : null,
    estimated: preview?.items.some(item => item.reason === "估算") ?? false,
  };
}

export function projectionColor(kind: ReturnType<typeof projectHealth>["kind"]) {
  switch (kind) {
    case "direct": return "text-red-700 dark:text-red-300";
    case "freeze": return "text-sky-700 dark:text-sky-300";
    case "end": return "text-orange-700 dark:text-orange-300";
    default: return "text-muted-foreground";
  }
}
