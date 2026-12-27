import { HoverPreview } from "@/components/ui/HoverPreview";
import { Crosshair, Users } from "lucide-react";
import { AvatarImage } from "@/components/ui/avatar";
import { cn } from "@/lib/utils";
import { SkillIcon } from "@/components/SkillIcon";
import type { BattleElfStateDict, BattleSkillSlotDict } from "@/types/api";
import { damageBreakdown, damageDisplay, previewFor, type Knockout } from "./damageDisplay";

export function KnockoutBadge({ knockout, incoming }: { knockout: Knockout; incoming: boolean }) {
  if (knockout !== "estimated" && knockout !== "uncertain") return null;
  const risky = knockout === "uncertain";
  return (
    <span className={cn("inline-flex items-center gap-0.5 rounded px-1 py-0.5 text-[10px] font-semibold",
      risky ? "bg-warning/15 text-warning" : incoming ? "bg-enemy/15 text-enemy" : "bg-success/15 text-success")}>
      <Crosshair className="h-3 w-3" />{risky ? "可能斩杀" : incoming ? "斩杀威胁" : "理论斩杀"}
    </span>
  );
}

export function BenchDamagePreview({ slot, elves, refreshing }: {
  slot: BattleSkillSlotDict;
  elves: BattleElfStateDict[];
  refreshing: boolean;
}) {
  const incoming = slot.side === "enemy";
  return (
    <HoverPreview
      name="场下伤害"
      busy={refreshing}
      className="min-w-6 grow"
      buttonClassName="flex min-h-7 w-full items-center justify-center gap-1 rounded-bl-lg text-primary transition-colors hover:bg-primary/10 aria-expanded:bg-primary/10 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary"
      panelClassName="w-[min(21rem,calc(100vw-1rem))] text-xs"
      label={<><Users className="skill-icon-only h-3.5 w-3.5" /><span className="skill-wide">场下伤害</span></>}
    >
      <div className="flex items-center justify-between gap-2 border-b bg-raised px-3 py-2">
        <span className="flex items-center gap-1.5"><SkillIcon src={slot.skill_icon} name={slot.skill_name} alt="" className="h-6 w-6" /><strong>{slot.skill_name ?? slot.skill_id}</strong></span>
        <span className="text-[11px] text-muted-foreground">{incoming ? "我方" : "敌方"}场下 · 理论伤害</span>
      </div>
      <ul className="divide-y px-3">
        {elves.map((elf) => {
          const name = elf.effective_elf_name ?? elf.elf_name ?? elf.elf_id;
          const target = previewFor(slot, elf.elf_id);
          const { knockout, reason, percent, total } = damageDisplay(target, elf);
          const remaining = elf.current_hp_percent ?? target?.current_hp_percent;
          const unavailable = knockout === "defeated" || (total === null && percent === null);
          return (
            <li key={elf.elf_id} className="flex items-center gap-2 py-2 tabular-nums"
              title={refreshing ? undefined : [reason, target && damageBreakdown(target)].filter(Boolean).join(" · ")}>
              <AvatarImage src={elf.effective_avatar || elf.avatar} alt="" fallback={name} className="h-8 w-8 shrink-0" />
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{name}</div>
                <div className="text-[10px] text-muted-foreground">
                  {remaining != null ? `剩余 ${Number(remaining.toFixed(2))}%`
                    : elf.current_hp_value != null ? `剩余 ${elf.current_hp_value} HP` : "血量未知"}
                </div>
              </div>
              {refreshing ? <span className="animate-pulse text-info">刷新中…</span>
                : unavailable ? <span className="max-w-[55%] text-muted-foreground">{reason}</span>
                : <>
                  <KnockoutBadge knockout={knockout} incoming={incoming} />
                  <div className="min-w-14 text-right">
                    {percent !== null && <strong className="block text-sm">{percent}%</strong>}
                    {target?.wish_response_percent != null &&
                      <span className="block text-xs text-primary">应对状态 {target.wish_response_percent}%</span>}
                    {total !== null && <span className="text-[11px] text-muted-foreground">{total} HP</span>}
                  </div>
                </>}
            </li>
          );
        })}
      </ul>
    </HoverPreview>
  );
}
