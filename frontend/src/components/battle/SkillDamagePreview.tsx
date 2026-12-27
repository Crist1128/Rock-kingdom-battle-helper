import { useRef, useState, type ReactNode } from "react";
import { Check, Info, Swords, WandSparkles, Shield } from "lucide-react";
import { elementTypeColor } from "@/lib/elementTypeColors";
import { cn, elementTypeName, skillCategoryName } from "@/lib/utils";
import { SkillIcon } from "@/components/SkillIcon";
import type { BattleElfStateDict, BattleSkillSlotDict } from "@/types/api";
import { BenchDamagePreview, KnockoutBadge } from "./BenchDamagePreview";
import { SkillPowerEditor } from "./SkillPowerEditor";
import { damageBreakdown, damageDisplay, previewFor } from "./damageDisplay";

export interface SkillView {
  defender?: BattleElfStateDict;
  bench?: BattleElfStateDict[];
  selectedSkillId?: string | null;
  refreshing: boolean;
  canAct?: boolean;
  onSelect: (skill: Pick<BattleSkillSlotDict, "skill_id" | "skill_name" | "skill_category">) => void;
}

export function SkillDamagePreview({ slot, view, children }: {
  slot: BattleSkillSlotDict;
  view: SkillView;
  children: ReactNode;
}) {
  const [panel, setPanel] = useState<"power" | "info" | null>(null);
  const powerButton = useRef<HTMLButtonElement>(null);
  const recommended = slot.slot_kind === "recommended_virtual";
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
      "min-w-0 rounded-lg border bg-card text-xs [container-type:inline-size] [overflow-wrap:anywhere]",
      selected ? "border-primary ring-1 ring-primary/40" : "border-border hover:border-primary/45",
      recommended && !selected && "border-violet-400/50 bg-violet-500/[0.035] hover:border-violet-400/80",
    )}>
      <div className={cn(recommended && "relative hover:bg-primary/5")}>
        <button
          type="button"
          aria-pressed={selected}
          disabled={((recommended || slot.wish_attack) && view.canAct === false) || slot.wish_unavailable}
          aria-label={recommended ? `填入敌方本回合攻击 · ${name}` : `选为本回合行动 · ${name}`}
          className={cn("flex min-h-9 w-full items-center gap-1 px-1.5 py-1 text-left hover:bg-primary/10 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary",
            recommended && "after:absolute after:inset-0 disabled:cursor-default",
            selected && "bg-primary/10")}
          onClick={() => view.onSelect(slot)}
        >
          <span className="shrink-0 rounded-md p-0.5" title={elementTypeName(slot.element_type) + " · " + category}
            style={{ color, backgroundColor: `color-mix(in srgb, ${color} 15%, transparent)` }}>
            {slot.skill_icon ? <SkillIcon src={slot.skill_icon} name={slot.skill_name} alt="" className="h-5 w-5 border-0" /> : <Icon className="h-3.5 w-3.5" />}
          </span>
          <span className="flex-1 text-[13px] font-semibold">{name}</span>
          {slot.wish_attack && <span className="text-muted-foreground">{category} · {slot.effective_energy_cost ?? 2} 能量</span>}
          {recommended && !selected && slot.recommendation_rank != null && (
            <span className="shrink-0 text-[11px] font-semibold text-violet-700 dark:text-violet-300">#{slot.recommendation_rank}</span>
          )}
          {selected && <span className="inline-flex shrink-0 items-center text-[10px] font-medium text-primary"><Check className="h-3 w-3" /><span className="skill-wide">已选</span></span>}
          {!!slot.cooldown_remaining && <span className="text-[10px] text-warning">冷却 {slot.cooldown_remaining}</span>}
        </button>
        <div className="mx-1.5 flex min-h-[50px] flex-col justify-center border-y border-border/70 py-1" aria-busy={view.refreshing}>
          {passive ? (
            <span className="text-[11px] text-muted-foreground">{category} · 无直接伤害</span>
          ) : view.refreshing ? (
            <span className="animate-pulse text-[11px] text-info">理论伤害刷新中…</span>
          ) : knockout === "defeated" || (total === null && percent === null) ? (
            <span className="text-[11px] text-muted-foreground">{reason}</span>
          ) : (
            <div title={reason}>
              <div className="flex min-h-5 items-center justify-between text-[10px] text-muted-foreground">
                <span className={lethal || risky ? "skill-wide" : undefined}>理论伤害</span>
                <KnockoutBadge knockout={knockout} incoming={incoming} />
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-x-1 tabular-nums">
                <strong className={cn("text-base leading-5", lethal && (incoming ? "text-enemy" : "text-success"), risky && "text-warning")}>
                  {percent !== null ? `${percent}%` : "—"}
                </strong>
                {target?.wish_response_percent != null && (
                  <span className="text-xs font-medium text-primary" title={`${target.wish_response_damage} HP`}>
                    应对状态 {target.wish_response_percent}%
                  </span>
                )}
                {total !== null && <span className="text-[11px] text-muted-foreground">{total} HP</span>}
              </div>
            </div>
          )}
        </div>
      </div>
      {!!slot.trait_energy_cost_modifier?.items.length && (
        <div className="border-b border-border/70 px-2 py-1 text-[10px] text-info" aria-label="特性能耗修正">
          {slot.trait_energy_cost_modifier.items.map((item, index) => (
            <span key={`${item.source ?? "trait"}-${item.scope}-${index}`} className="mr-2">
              {item.source ?? "特性"} {item.energy_cost_delta > 0 ? "+" : ""}{item.energy_cost_delta} 能耗
            </span>
          ))}
        </div>
      )}
      {slot.trait_fixed_hit_count?.status === "resolved" && (
        <div className="border-b border-border/70 px-2 py-1 text-[10px] font-medium text-info" aria-label="特性固定连击数">
          固定连击 {slot.trait_fixed_hit_count.hit_count} 段
          {slot.trait_fixed_hit_count.items.length > 0 && (
            <span className="ml-1 text-muted-foreground">
              · {slot.trait_fixed_hit_count.items.some((item) => item.hit_count !== slot.trait_fixed_hit_count?.hit_count)
                ? "强制过滤优先"
                : slot.trait_fixed_hit_count.items.map((item) => item.source).filter(Boolean).join("、")}
            </span>
          )}
        </div>
      )}
      {slot.trait_fixed_hit_count?.status === "conflict" && (
        <div className="border-b border-warning/30 bg-warning/5 px-2 py-1 text-[10px] font-medium text-warning" role="status">
          固定连击特性冲突，伤害段数待确认
        </div>
      )}
      <div className="flex items-stretch divide-x whitespace-nowrap text-[11px]">
        {bench.length > 0 && <BenchDamagePreview slot={slot} elves={bench} refreshing={view.refreshing} />}
        {slot.slot_kind !== "resonance" && <button ref={powerButton} type="button" aria-label="调整技能威力" aria-expanded={panel === "power"}
          title={slot.current_power != null ? "调整技能威力（已手动修改）" : "调整技能威力"}
          className={cn("min-h-7 grow px-0.5 font-medium hover:bg-primary/10 aria-expanded:bg-primary/10",
            slot.current_power != null ? "text-warning" : "text-primary")}
          onClick={() => setPanel(panel === "power" ? null : "power")}>
          调<span className="skill-full">整技能</span>威力
        </button>}
        <button type="button" aria-label="技能信息" title="技能信息" aria-expanded={panel === "info"}
          className="flex min-h-7 min-w-6 grow items-center justify-center text-muted-foreground hover:bg-primary/10 aria-expanded:bg-primary/10"
          onClick={() => setPanel(panel === "info" ? null : "info")}>
          <Info className="skill-icon-only h-3.5 w-3.5" />
          <span className="skill-wide">技能信息</span>
        </button>
      </div>
      {panel === "power" && <SkillPowerEditor slot={slot} onClose={() => {
        setPanel(null);
        powerButton.current?.focus({ preventScroll: true });
      }} />}
      {panel === "info" && (
        <div className="space-y-2 border-t p-2 motion-safe:animate-fade-in-up">
          {target && !view.refreshing && !passive && (
            <div className="space-y-1 text-[11px] text-muted-foreground">
              <div>{view.defender?.effective_elf_name ?? target.elf_name ?? target.elf_id} · 最大 HP {target.defender_max_hp ?? "—"}</div>
              <div>{reason}</div>
              <div>{damageBreakdown(target)}</div>
              {!!slot.trait_hit_delta && <div>特性加成 · 连击 +{slot.trait_hit_delta}</div>}
              {!!slot.trait_power_add && <div>特性加成 · 威力 +{slot.trait_power_add}</div>}
              {!!slot.trait_power_percent && <div>特性加成 · 威力 +{slot.trait_power_percent}%</div>}
            </div>
          )}
          {children}
        </div>
      )}
    </article>
  );
}
