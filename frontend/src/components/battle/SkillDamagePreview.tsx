import type { ReactNode } from "react";
import { Check, ChevronDown, Swords, WandSparkles, Shield } from "lucide-react";
import { elementTypeColor } from "@/lib/elementTypeColors";
import { cn, elementTypeName, skillCategoryName } from "@/lib/utils";
import type { BattleElfStateDict, BattleSkillSlotDict } from "@/types/api";
import { BenchDamagePreview, KnockoutBadge } from "./BenchDamagePreview";
import { damageBreakdown, damageDisplay, previewFor } from "./damageDisplay";

export interface SkillView {
  defender?: BattleElfStateDict;
  bench?: BattleElfStateDict[];
  selectedSkillId?: string | null;
  refreshing: boolean;
  onSelect: (skill: Pick<BattleSkillSlotDict, "skill_id" | "skill_name" | "skill_category">) => void;
}

export function SkillDamagePreview({ slot, view, children }: {
  slot: BattleSkillSlotDict;
  view: SkillView;
  children: ReactNode;
}) {
  const name = slot.skill_name ?? slot.skill_id;
  const selected = view.selectedSkillId === slot.skill_id;
  const target = previewFor(slot, view.defender?.elf_id);
  const { total, percent, knockout, reason } = damageDisplay(target, view.defender);
  const passive = slot.damage_preview?.status === "not_attack_skill";
  const Icon = passive ? Shield : slot.skill_category === "magic" ? WandSparkles : Swords;
  const lethal = knockout === "estimated";
  const incoming = slot.side === "enemy";
  const risky = knockout === "uncertain";
  const color = elementTypeColor(slot.element_type);
  const category = skillCategoryName(slot.skill_category);
  const bench = passive ? [] : view.bench ?? [];

  return (
    <article className={cn(
      "min-w-0 rounded-lg border bg-card text-xs [overflow-wrap:anywhere]",
      selected ? "border-primary ring-1 ring-primary/40" : "border-border hover:border-primary/45",
    )}>
      <button
        type="button"
        aria-pressed={selected}
        aria-label={`选为本回合行动 · ${name}`}
        className={cn("flex w-full items-center gap-1.5 px-2 py-1.5 text-left hover:bg-primary/10 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary",
          selected && "bg-primary/10")}
        onClick={() => view.onSelect(slot)}
      >
        <span className="shrink-0 rounded-md p-1" title={elementTypeName(slot.element_type) + " · " + category}
          style={{ color, backgroundColor: `color-mix(in srgb, ${color} 15%, transparent)` }}>
          <Icon className="h-3.5 w-3.5" />
        </span>
        <span className="flex-1 text-[13px] font-semibold">{name}</span>
        {selected && <span className="inline-flex items-center text-[10px] font-medium text-primary"><Check className="h-3 w-3" />已选</span>}
        {!!slot.cooldown_remaining && <span className="text-[10px] text-warning">冷却 {slot.cooldown_remaining}</span>}
      </button>
      <div className="mx-2 flex min-h-14 flex-col justify-center border-y border-border/70 py-1.5" aria-busy={view.refreshing}>
        {passive ? (
          <span className="text-[11px] text-muted-foreground">{category} · 无直接伤害</span>
        ) : view.refreshing ? (
          <span className="animate-pulse text-[11px] text-info">理论伤害刷新中…</span>
        ) : knockout === "defeated" || (total === null && percent === null) ? (
          <span className="text-[11px] text-muted-foreground">{reason}</span>
        ) : (
          <div title={reason} className="space-y-1">
            <div className="flex min-h-5 flex-wrap items-center justify-between gap-1 text-[10px] text-muted-foreground">
              <span>理论伤害</span>
              <KnockoutBadge knockout={knockout} incoming={incoming} />
            </div>
            <div className="flex flex-wrap items-baseline justify-between gap-x-1 tabular-nums">
              <strong className={cn("text-base leading-5", lethal && (incoming ? "text-enemy" : "text-success"), risky && "text-warning")}>
                {percent !== null ? `${percent}%` : "—"}
              </strong>
              {total !== null && <span className="text-[11px] text-muted-foreground">{total} HP</span>}
            </div>
          </div>
        )}
      </div>
      <div className="relative">
        {bench.length > 0 && <BenchDamagePreview slot={slot} elves={bench} refreshing={view.refreshing} />}
        <details className="group/info">
          <summary className={cn("flex min-h-7 cursor-pointer list-none items-center justify-between gap-1 px-2 text-[11px] text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden",
            bench.length > 0 && "ml-auto w-1/2 justify-center px-1")}>
            技能信息 <ChevronDown className="h-3 w-3 group-open/info:rotate-180" />
          </summary>
          <div className="space-y-2 border-t p-2">
            {target && !view.refreshing && !passive && (
              <div className="space-y-1 text-[11px] text-muted-foreground">
                <div>{view.defender?.effective_elf_name ?? target.elf_name ?? target.elf_id} · 最大 HP {target.defender_max_hp ?? "—"}</div>
                <div>{reason}</div>
                <div>{damageBreakdown(target)}</div>
              </div>
            )}
            {children}
          </div>
        </details>
      </div>
    </article>
  );
}
