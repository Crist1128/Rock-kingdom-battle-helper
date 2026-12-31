import { cn } from "@/lib/utils";
import type { AilmentPreview } from "@/types/api";
import {
  formatPercent, minimumLethalDamage, projectHealth, projectionColor, type AttackPreview,
} from "./battle/healthProjection";

const ailmentColors: Record<string, string> = {
  effect_burn: "bg-red-300",
  effect_poison: "bg-purple-300",
  effect_leech_seed: "bg-green-800",
  effect_freeze: "bg-sky-300",
};

function healthBands(current: number, base: ReturnType<typeof projectHealth>, hit: ReturnType<typeof projectHealth> | null) {
  const { freeze, threshold, steps } = base;
  const bands = [];
  let cursor = 0;
  let hp = hit?.afterHit ?? current;
  if (freeze) {
    cursor = Math.min(current, threshold);
    bands.push({ left: 0, width: cursor, healing: false, color: ailmentColors.effect_freeze,
      label: `冻结线 ${threshold}%${freeze.reason ? " · " + freeze.reason : ""}`,
      text: `冻结 ${freeze.layers} 层 · ≤${threshold}% 力竭${freeze.reason ? " · " + freeze.reason : ""}` });
  }
  // 下层保持已有异常的原始刻度，只有寄生回血从结算时的实际生命向右画。
  for (const step of steps) {
    const { item, healing } = step;
    const amount = healing && hit ? hit.steps.find(s => s.item === item)?.amount ?? 0 : step.amount;
    if (healing && hit && !amount && hit.lethal) continue;
    const left = healing ? hp : cursor;
    const width = Math.max(0, Math.min(amount, (healing ? 100 : current) - left));
    const delta = amount > 0 ? ` ${healing ? "+" : "−"}${formatPercent(amount)}` : "";
    const reason = amount > 0 && item.reason === "已满血" ? undefined : item.reason;
    bands.push({ left, width, healing, color: ailmentColors[item.effect_id] ?? "bg-rose-300",
      label: `${item.name}${delta}${reason ? " · " + reason : ""}`,
      text: `${item.name} ${item.layers} 层${delta}${reason ? " · " + reason : ""}` });
    if (!healing) cursor += width;
    hp = Math.min(100, Math.max(0, hp + (healing ? width : -amount)));
  }
  return bands;
}

interface HealthBarProps {
  preview?: AilmentPreview | null;
  attack?: AttackPreview;
  currentHpValue?: number | null;
  currentHpPercent?: number | null;
  maxHp?: number | null;
  sourceLabel?: string | null;
  compact?: boolean;
  className?: string;
}

export function HealthBar({
  attack,
  preview,
  currentHpValue,
  currentHpPercent,
  maxHp,
  sourceLabel,
  compact = false,
  className,
}: HealthBarProps) {
  const percent = normalizePercent(currentHpPercent);
  const maxHpValue = normalizePositiveNumber(maxHp);
  const displayedCurrent = resolveCurrentHp(currentHpValue, percent, maxHpValue);
  const displayedMax = maxHpValue == null ? null : Math.ceil(maxHpValue);
  const barWidth = percent ?? 0;
  const base = projectHealth(barWidth, percent == null ? null : preview);
  const hit = attack && barWidth > 0 ? projectHealth(barWidth, preview, attack) : null;
  const bands = healthBands(barWidth, base, hit);
  const hasRecovery = bands.some(band => band.healing && band.width > 0);
  const hasEffects = bands.length > 0;
  const minimum = !compact && barWidth > 0 && hasEffects
    ? minimumLethalDamage(barWidth, preview, sourceLabel ? null : maxHpValue) : null;

  return (
    <div className={cn("space-y-1", compact ? "text-[10px]" : "text-xs", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium tracking-wide text-muted-foreground">HP</span>
        <span className="font-num shrink-0 font-semibold text-foreground">
          {displayedCurrent ?? "--"}
          <span className="text-muted-foreground"> / {displayedMax ?? "--"}</span>
          <span className="ml-1 text-muted-foreground">
            ({percent == null ? "--" : formatPercent(percent)})
          </span>
        </span>
      </div>
      <div className="relative" role="group" aria-label="生命与伤害预览">
        <div className={cn("flex overflow-hidden bg-foreground/10", compact ? "h-1.5 rounded-full" : "h-[15px] rounded-[5px]")}
          role="meter" aria-label="当前生命" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent ?? undefined}>
          <div className={cn("h-full", compact && barWidth <= 20 ? "bg-rose-400"
            : compact && barWidth <= 50 ? "bg-amber-400" : "bg-emerald-500 dark:bg-emerald-400")}
            style={{ width: `${hit?.afterHit ?? barWidth}%` }} />
          {attack && hit && (
            <div aria-hidden="true" title={`${attack.name} −${formatPercent(attack.percent)}`}
              className="h-full bg-emerald-200 dark:bg-emerald-800"
              style={{ width: `${Number((barWidth - hit.afterHit).toFixed(4))}%` }} />
          )}
        </div>
        {hasEffects && (
          <div className={cn("relative mt-1.5 overflow-hidden rounded-sm bg-foreground/10", hasRecovery ? "h-3" : "h-[7px]")}
            role="group" aria-label="异常与寄生回血">
            {bands.map(({ left, width, color, healing, text }, index) => width > 0 && (
              <div key={index} aria-hidden="true" title={text}
                className={cn("absolute rounded-sm", healing ? "bottom-0 h-1/2" : hasRecovery ? "top-0 h-1/2" : "inset-y-0", color)}
                style={{ left: `${left}%`, width: `${width}%`, clipPath: "inset(0 min(1px, 12%) 0 0 round 2px)" }} />
            ))}
          </div>
        )}
        {hit && (
          <span aria-hidden="true" className="pointer-events-none absolute -inset-y-0.5 w-0.5 -translate-x-1/2 bg-foreground"
            style={{ left: `${hit.afterHit}%` }}>
            <span className="absolute -left-[3px] -top-0.5 border-x-4 border-t-[5px] border-x-transparent border-t-foreground" />
          </span>
        )}
      </div>
      {hasEffects && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 pt-1 text-[11px] tabular-nums text-muted-foreground"
          title="冻结线固定在左侧，其他异常按施加顺序排列。寄生回血在下沿向右延伸。">
          {bands.map(({ label, text, color }, index) => (
            <span key={index} className="inline-flex items-center gap-1" title={text} aria-label={text}>
              <span aria-hidden="true" className={cn("h-2 w-2 shrink-0 rounded-sm", color)} />
              <span>{label}</span>
            </span>
          ))}
        </div>
      )}
      <div className={cn("min-h-[2.75rem]", compact && "min-h-[1.25rem]")}>
        {attack && hit ? (
          <div className="flex flex-wrap items-baseline justify-between gap-x-2 pt-1 text-xs tabular-nums">
            <span>{attack.name} −{formatPercent(attack.percent)} · 命中后 {formatPercent(hit.afterHit)}</span>
            {(hasEffects || hit.lethal) && <strong className={projectionColor(hit.kind)}>{hit.label}</strong>}
          </div>
        ) : hasEffects && barWidth > 0 && (
          <div className="pt-1 text-xs tabular-nums">
            {base.lethal ? <strong className={projectionColor(base.kind)}>预计力竭</strong>
              : base.gain > 0 && base.loss > 0 ? <strong>预计剩余 ≈ {formatPercent(base.remaining)}</strong>
              : base.gain > 0 ? <strong>预计回复 ≈ +{formatPercent(base.gain)}</strong>
              : base.loss > 0 && <strong>异常预扣 ≈ −{formatPercent(base.loss)}</strong>}
          </div>
        )}
        {!compact && hasEffects && barWidth > 0 && (
          <div className="text-[11px] tabular-nums text-muted-foreground"
            title="按当前异常及寄生回血估算本回合所需的最低直接伤害，未计入其他治疗、天气或新施加的状态。">
            {minimum ? <>最低斩杀伤害{minimum.estimated ? "约 " : " "}
              <strong className="text-foreground">{minimum.hp == null ? `${minimum.percent}%` : formatPercent(minimum.percent)}</strong>
              {minimum.hp != null && ` · ${minimum.hp} HP`}</> : "最低斩杀伤害待确认"}
          </div>
        )}
      </div>
      {sourceLabel ? <div className="truncate text-[11px] text-muted-foreground">{sourceLabel}</div> : null}
    </div>
  );
}

function normalizePercent(value?: number | null): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.min(Math.max(value, 0), 100);
}

function normalizePositiveNumber(value?: number | null): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return null;
  return value;
}

function resolveCurrentHp(
  currentHpValue: number | null | undefined,
  percent: number | null,
  maxHp: number | null,
): number | null {
  if (typeof currentHpValue === "number" && Number.isFinite(currentHpValue)) {
    return Math.ceil(Math.max(currentHpValue, 0));
  }
  if (percent == null || maxHp == null) return null;
  return Math.ceil(maxHp * percent / 100);
}
