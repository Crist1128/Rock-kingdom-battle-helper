import { ChevronDown } from "lucide-react";
import { Select } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { ElfDefinitionOut } from "@/types/api";

const levels = Array.from({ length: 99 }, (_, i) => {
  const level = 99 - i;
  return <option key={level} value={level}>{level} 级</option>;
});

export function initialLevel(elf: ElfDefinitionOut) {
  return elf.ability?.name === "恶龙的奢望" ? 99 : 60;
}

export function LevelField({ value, onChange, fixedPanel = false, compact = false, disabled = false }: {
  value: number;
  onChange: (level: number) => void;
  fixedPanel?: boolean;
  compact?: boolean;
  disabled?: boolean;
}) {
  const next = value === 99 ? 60 : 99;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs font-medium">
      <div className={cn(
        "inline-flex overflow-hidden rounded-lg border transition-colors focus-within:ring-2 focus-within:ring-ring/60",
        value === 99 ? "border-primary/40 bg-primary/10" : "bg-card/80",
        disabled && "opacity-60",
      )}>
        <button type="button" disabled={disabled} aria-pressed={value === 99}
          aria-label={compact ? `调整等级，当前 ${value} 级，切换到 ${next} 级` : "实际等级快捷切换"}
          title={`切换到 ${next} 级`} onClick={() => onChange(next)}
          className={cn(
            "flex items-center whitespace-nowrap enabled:hover:bg-primary/10 focus-visible:bg-primary/15 focus-visible:outline-none",
            compact ? "h-7 px-2" : "h-9 gap-2 px-3",
          )}>
          {!compact && "实际等级"}
          <span className={cn("font-num font-bold tabular-nums text-primary", !compact && "text-sm")}>{value} 级</span>
        </button>
        <span className={cn(
          "relative grid place-items-center border-l border-border/70 focus-within:bg-primary/15",
          compact ? "w-6" : "w-9", !disabled && "hover:bg-primary/15",
        )}>
          <ChevronDown aria-hidden="true" className="pointer-events-none h-4 w-4" />
          <Select aria-label="实际等级" title="选择 1–99 级" value={value} disabled={disabled}
            className="absolute inset-0 h-full min-w-0 cursor-pointer border-0 p-0 opacity-0 disabled:opacity-0"
            onChange={event => onChange(Number(event.target.value))}>
            {levels}
          </Select>
        </span>
      </div>
      {fixedPanel && <span className="font-normal text-muted-foreground">面板固定，等级只影响系数与特性</span>}
    </div>
  );
}
