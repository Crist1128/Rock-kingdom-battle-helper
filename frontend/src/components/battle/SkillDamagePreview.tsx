import { useRef, useState, type ReactNode } from "react";
import { Check, Info, Swords, WandSparkles, Shield } from "lucide-react";
import { elementTypeColor } from "@/lib/elementTypeColors";
import { cn, elementTypeName, skillCategoryName } from "@/lib/utils";
import { SkillIcon } from "@/components/SkillIcon";
import type { BattleElfStateDict, BattleSkillSlotDict, BurstInheritance } from "@/types/api";
import { BenchDamagePreview, KnockoutBadge } from "./BenchDamagePreview";
import { DamageLayersView } from "./DamageLayersView";
import { SkillPowerEditor } from "./SkillPowerEditor";
import { attackPreview, damageBreakdown, damageDisplay, previewFor, skillCost } from "./damageDisplay";
import { projectHealth, projectionColor } from "./healthProjection";

export interface SkillView {
  stateUpdatedAt?: number;
  onPreviewPower?: (power: number | null) => void;
  defender?: BattleElfStateDict;
  bench?: BattleElfStateDict[];
  selectedSkillId?: string | null;
  refreshing: boolean;
  canAct?: boolean;
  onSelect: (skill: BattleSkillSlotDict) => void;
  onHighlight?: (slotId: string | null) => void;
  onTemporary?: (slot: BattleSkillSlotDict | null) => void;
}

function BurstSummary({ bonus }: { bonus?: BurstInheritance }) {
  if (!bonus) return null;
  const { step, thunder_effect_keys: thunder } = bonus;
  if (!step && !thunder) return null;
  const parts = [
    thunder && `雷暴 ${thunder.length} 种`,
    step && (step.pending ? "踏雷待确认" : !step.effect_keys.length ? "踏雷暂无可继承效果" : step.mode === "all"
      ? `踏雷全继承 ${step.effect_keys.length} 种` : "踏雷已确认"),
    bonus.power_add && `威力 +${bonus.power_add}`,
    bonus.energy_cost_delta && `能耗 ${bonus.energy_cost_delta > 0 ? "+" : ""}${bonus.energy_cost_delta}`,
    bonus.use_count_delta && `使用次数 +${bonus.use_count_delta}`,
    bonus.opponent_cost && `敌方能耗 +${bonus.opponent_cost}`,
  ];
  return (
    <div aria-label="迸发继承" className={cn("border-b border-border/70 px-2 py-1 text-[11px]",
      step?.pending ? "text-warning" : "text-info")}>
      {parts.filter(Boolean).join(" · ")}
    </div>
  );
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
  const attack = attackPreview(slot, view.defender);
  const hp = view.defender?.current_hp_percent ?? target?.current_hp_percent;
  const forecast = attack && hp != null ? projectHealth(hp, view.defender?.ailment_preview, attack) : null;
  const passive = slot.damage_preview?.status === "not_attack_skill";
  const Icon = passive ? Shield : slot.skill_category === "magic" ? WandSparkles : Swords;
  const lethal = knockout === "estimated";
  const incoming = slot.side === "enemy";
  const risky = knockout === "uncertain";
  const color = elementTypeColor(slot.element_type);
  const category = skillCategoryName(slot.skill_category);
  const bench = passive ? [] : view.bench ?? [];
  const bonus = slot.dedication_bonus;
  const charge = slot.charge_preview;
  const burst = target?.burst_inheritance ?? slot.power_preview?.burst_inheritance;
  const sources = burst?.effects?.map((item) => item.label || item.effect_name).filter(Boolean);
  const dedication = bonus && [
    bonus.power_add && `威力 +${bonus.power_add}`,
    bonus.hit_count_delta && (slot.trait_fixed_hit_count?.status === "resolved"
      ? "增段被固定连击覆盖" : `连击 +${bonus.hit_count_delta}`),
    bonus.energy_cost_delta && `能耗 ${bonus.energy_cost_delta}`,
    bonus.poison_layers && `整招结束中毒 +${bonus.poison_layers} 层`,
    bonus.lifesteal_percent && `每段吸血 ${bonus.lifesteal_percent}%`,
  ].filter(Boolean).join(" · ");

  return (
    <article onMouseEnter={() => view.onHighlight?.(slot.slot_id)}
      onMouseLeave={() => view.onHighlight?.(null)} className={cn(
      "min-w-0 rounded-lg border bg-card text-xs [container-type:inline-size] [overflow-wrap:anywhere]",
      selected ? "border-primary ring-1 ring-primary/40" : "border-border hover:border-primary/45",
      recommended && !selected && "border-violet-400/50 bg-violet-500/[0.035] hover:border-violet-400/80",
    )}>
      <div className={cn(recommended && "relative hover:bg-primary/5")}>
        <button
          type="button"
          aria-pressed={selected}
          disabled={((recommended || slot.wish_attack || slot.slot_kind === "preview") && view.canAct === false)
            || slot.wish_unavailable || (!selected && (charge?.phase === "locked" || charge?.phase === "waiting"))}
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
          <span className="shrink-0 rounded bg-info/10 px-1 text-[11px] font-medium text-info" title="当前单次使用的能量消耗">
            {skillCost(slot) ?? "?"} 费
          </span>
          {slot.wish_attack && <span className="text-muted-foreground">{category}</span>}
          {recommended && !selected && slot.recommendation_rank != null && (
            <span className="shrink-0 text-[11px] font-semibold text-violet-700 dark:text-violet-300">#{slot.recommendation_rank}</span>
          )}
          {selected && <span className="inline-flex shrink-0 items-center text-[10px] font-medium text-primary"><Check className="h-3 w-3" /><span className="skill-wide">已选</span></span>}
          {!!slot.cooldown_remaining && <span className="text-[10px] text-warning">冷却 {slot.cooldown_remaining}</span>}
        </button>
        {slot.element_locked && <div className="mx-1.5 text-[11px] text-warning">画地为牢 · 限本系技能</div>}
        {slot.skill_name === "占星术" && slot.current_energy_cost == null &&
          <div className="mx-1.5 text-[11px] text-warning">待填本次威力和能耗</div>}
        {charge && (
          <div className="mx-1.5 mb-1 text-[11px] font-medium text-info">
            {{ prepare: "本回合蓄力", release: "本回合释放 · 0 费", waiting: "下回合释放",
              locked: "蓄力中，暂不可选", bypass: "免蓄力", cancel: "改选会取消原蓄力" }[charge.phase]}
            {charge.threshold != null && ` · 已蓄力 ${charge.count}/${charge.threshold}`}
            {charge.hits != null && ` · 基础 ${charge.hits} 段`}
          </div>
        )}
        <div className="mx-1.5 flex min-h-[50px] flex-col justify-center border-y border-border/70 py-1" aria-busy={view.refreshing}>
          {charge?.pending_power ? (
            <span className="text-[11px] text-muted-foreground">释放时确认蓄力受击威力</span>
          ) : passive ? (
            <span className="text-[11px] text-muted-foreground">{category} · 无直接伤害</span>
          ) : view.refreshing ? (
            <span className="animate-pulse text-[11px] text-info">理论伤害刷新中…</span>
          ) : knockout === "defeated" || (total === null && percent === null) ? (
            <span className="text-[11px] text-muted-foreground">{reason}</span>
          ) : (
            <div title={reason}>
              <div className="flex min-h-5 items-center justify-between text-[10px] text-muted-foreground">
                <span className={lethal || risky ? "skill-wide" : undefined}>理论伤害</span>
                {forecast ? (
                  <span className={cn("rounded px-1 text-[10px] font-semibold", projectionColor(forecast.kind))}
                    title="按当前血量和已有异常预估，不含未来行动和新施加的异常">
                    {forecast.label}
                  </span>
                ) : <KnockoutBadge knockout={knockout} incoming={incoming} />}
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-x-1 tabular-nums">
                <strong className={cn("text-base leading-5", lethal && (incoming ? "text-enemy" : "text-success"), risky && "text-warning")}>
                  {percent !== null ? `${percent}%` : "—"}
                </strong>
                {target?.attack_options?.map((option, index) => (
                  <span key={option.option_id} className="text-[11px] text-primary" title={option.label}>
                    {option.option_id === "status" ? "应对状态" : `选项 ${index + 1}${option.requires_response ? " 应对成功" : ""}`}
                    {" · "}{option.percent != null ? option.percent + "%" : option.damage + " HP"}
                  </span>
                ))}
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
      {!view.refreshing && <BurstSummary bonus={burst} />}
      {!view.refreshing && bonus !== undefined && (
        <div className="border-b border-border/70 px-2 py-1 text-[11px] text-info" aria-label="队伍奉献">
          {bonus ? `奉献 · ${dedication}` : "奉献未确认，按无加成试算"}
        </div>
      )}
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
        {slot.slot_kind !== "resonance" && (slot.slot_kind !== "preview" || (!passive && view.onPreviewPower)) && <button ref={powerButton} type="button" aria-label="调整技能威力" aria-expanded={panel === "power"}
          title={slot.current_power != null ? "调整技能威力（已手动修改）" : "调整技能威力"}
          className={cn("min-h-7 grow px-0.5 font-medium hover:bg-primary/10 aria-expanded:bg-primary/10",
            slot.current_power != null ? "text-warning" : "text-primary")}
          onClick={() => setPanel(panel === "power" ? null : "power")}>
          {name === "占星术" && slot.slot_kind !== "preview" ? "填威力和能耗" : <>调<span className="skill-full">整技能</span>威力</>}
        </button>}
        <button type="button" aria-label="技能信息" title="技能信息" aria-expanded={panel === "info"}
          className="flex min-h-7 min-w-6 grow items-center justify-center text-muted-foreground hover:bg-primary/10 aria-expanded:bg-primary/10"
          onClick={() => setPanel(panel === "info" ? null : "info")}>
          <Info className="skill-icon-only h-3.5 w-3.5" />
          <span className="skill-wide">技能信息</span>
        </button>
      </div>
      {panel === "power" && <SkillPowerEditor slot={slot} onPreviewPower={view.onPreviewPower} onClose={() => {
        setPanel(null);
        powerButton.current?.focus({ preventScroll: true });
      }} />}
      {panel === "info" && (
        <div className="space-y-2 border-t p-2 motion-safe:animate-fade-in-up">
          {target && !view.refreshing && !passive && (
            <div className="space-y-1 text-[11px] text-muted-foreground">
              <div>{view.defender?.effective_elf_name ?? target.elf_name ?? target.elf_id} · 最大 HP {target.defender_max_hp ?? "—"}</div>
              <div>{reason}</div>
              {target.damage_layers && target.status === "calculated" ? <>
                {target.damage_by_use?.length ? <>
                  <div className="font-medium text-foreground">{damageBreakdown(target)}</div>
                  {target.damage_by_use.map(({ use_index, damage, layers }) => (
                    <details key={use_index}>
                      <summary className="cursor-pointer py-1 font-medium text-primary">
                        第 {use_index} 次 · 威力 {Number(layers.power?.effective ?? layers.settlement.display_power)} · {damage} HP
                      </summary>
                      <DamageLayersView layers={layers} />
                    </details>
                  ))}
                </> : <DamageLayersView layers={target.damage_layers} uses={target.effective_use_count} total={total} />}
                {target.attack_options?.map(option => (
                  <details key={option.option_id}>
                    <summary className="cursor-pointer py-1 font-medium text-primary">{option.label} · {option.damage} HP</summary>
                    {option.layers && <DamageLayersView layers={option.layers} uses={target.effective_use_count} total={option.damage} />}
                  </details>
                ))}
                {target.wish_response_layers && <details>
                  <summary className="cursor-pointer py-1 font-medium text-primary">应对状态 · {target.wish_response_damage} HP</summary>
                  <DamageLayersView layers={target.wish_response_layers} uses={target.effective_use_count} total={target.wish_response_damage} />
                </details>}
                {!!target.unknown_factors?.length && <div className="text-warning">待确认 · {target.unknown_factors.join("、")}</div>}
              </> : target.status === "calculated" ? <div>{damageBreakdown(target)}</div>
                : <div className="text-warning">伤害待确认 · {target.unknown_factors?.join("、") || reason}</div>}
              {!!sources?.length && <div>继承来源 · {sources.join("、")}</div>}
              {!!slot.trait_hit_delta && <div>特性加成 · 连击 +{slot.trait_hit_delta}</div>}
              {!!slot.trait_power_add && <div>特性加成 · 威力 +{slot.trait_power_add}</div>}
              {!target.damage_layers && !!slot.trait_power_percent && <div>特性加成 · 威力 +{slot.trait_power_percent}%</div>}
            </div>
          )}
          {children}
        </div>
      )}
    </article>
  );
}
