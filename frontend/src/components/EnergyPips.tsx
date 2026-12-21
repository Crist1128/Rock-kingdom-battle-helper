import { cn } from "@/lib/utils";

/** 用进度条和数字显示能量，避免高能量时堆叠大量图形。 */
export function EnergyPips({
  value,
  max = 99,
  compact = false,
  className,
}: {
  value?: number | null;
  max?: number;
  compact?: boolean;
  className?: string;
}) {
  const energy = typeof value === "number" && Number.isFinite(value) ? Math.max(0, Math.floor(value)) : 0;
  const progress = max > 0 ? Math.min(100, (energy / max) * 100) : 0;

  return (
    <span className={cn("inline-flex items-center gap-1", className)} title={`能量 ${energy}`}>
      <span className={cn("font-medium tracking-wide text-muted-foreground", compact ? "text-[10px]" : "text-xs")}>
        能量
      </span>
      {!compact && (
        <span aria-hidden="true" className="inline-block h-1.5 w-10 overflow-hidden rounded-full bg-muted/70">
          <span
            className="block h-full rounded-full bg-gradient-to-r from-primary to-info transition-[width]"
            style={{ width: `${progress}%` }}
          />
        </span>
      )}
      <span className={cn("font-num font-semibold text-foreground", compact ? "text-[10px]" : "text-xs")}>
        {energy}/{max}
      </span>
    </span>
  );
}
