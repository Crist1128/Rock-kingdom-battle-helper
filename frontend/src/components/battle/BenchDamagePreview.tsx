import { useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Crosshair, Users } from "lucide-react";
import { AvatarImage } from "@/components/ui/avatar";
import { cn } from "@/lib/utils";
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
  const [open, setOpen] = useState(false);
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const incoming = slot.side === "enemy";

  useLayoutEffect(() => {
    const button = trigger.current;
    const popup = panel.current;
    if (!open || !button || !popup) return;

    // 浮层挂在 body，避免分屏布局中的卡片和滚动容器裁剪预览。
    const place = () => {
      const rect = button.getBoundingClientRect();
      const above = rect.top - 8;
      const below = window.innerHeight - rect.bottom - 8;
      const up = below < popup.scrollHeight + 2 && above > below;
      const left = Math.min(rect.left, document.documentElement.clientWidth - popup.offsetWidth - 8);
      Object.assign(popup.style, {
        left: Math.max(8, left) + "px",
        top: up ? "auto" : rect.bottom + "px",
        bottom: up ? window.innerHeight - rect.top + "px" : "auto",
        maxHeight: Math.max(0, up ? above : below) + "px",
      });
    };
    const dismiss = (event: Event) => {
      if (event.target instanceof Node && (popup.contains(event.target) || button.contains(event.target))) return;
      setOpen(false);
    };
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    place();
    window.addEventListener("resize", place);
    document.addEventListener("scroll", dismiss, true);
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      window.removeEventListener("resize", place);
      document.removeEventListener("scroll", dismiss, true);
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open, elves, refreshing]);

  return (
    <div className="absolute inset-x-0 top-0 w-1/2"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onBlur={(event) => {
        if (!panel.current?.contains(event.relatedTarget)) setOpen(false);
      }}>
      <button type="button" ref={trigger} aria-expanded={open} aria-describedby={open ? id : undefined}
        className="flex min-h-7 w-full items-center justify-center gap-1 rounded-bl-lg border-r text-[11px] text-primary hover:bg-primary/10 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary"
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)}>
        <Users className="h-3 w-3" />场下伤害
      </button>
      {open && createPortal(
        <div id={id} ref={panel} role="tooltip" aria-busy={refreshing}
          className="fixed z-50 w-[min(21rem,calc(100vw-1rem))] overflow-y-auto overscroll-contain rounded-xl border bg-card text-xs shadow-xl">
          <div className="flex items-center justify-between gap-2 border-b bg-raised px-3 py-2">
            <strong>{slot.skill_name ?? slot.skill_id}</strong>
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
                        {total !== null && <span className="text-[11px] text-muted-foreground">{total} HP</span>}
                      </div>
                    </>}
                </li>
              );
            })}
          </ul>
        </div>,
        document.body,
      )}
    </div>
  );
}
