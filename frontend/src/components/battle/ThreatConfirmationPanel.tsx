import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { cn, sideName } from "@/lib/utils";
import type { BattleStateOut, ThreatConfirmationInput } from "@/types/api";

/** 服务端提供回合与入场凭据，玩家只确认局内事实。 */
export function ThreatConfirmationPanel({ state, disabled, onSubmit }: {
  state: BattleStateOut;
  disabled: boolean;
  onSubmit: (input: ThreatConfirmationInput) => void;
}) {
  if (state.battle.phase !== "battle") return null;
  return (["self", "enemy"] as const).map((side) => {
    const fact = state.threat_confirmations?.[side];
    if (!fact) return null;
    const elf = state.elves.find((item) => item.side === side && item.elf_id === fact.elf_id);
    const activeId = side === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
    if (fact.elf_id !== activeId || fact.turn_number !== state.battle.turn_number) return null;
    const confirmed = fact.lethal_threat !== null;
    const label = `${sideName(side)}${elf?.elf_name ?? "当前精灵"} · ${fact.ability_name}`;
    const bonus = [`速度 +${fact.speed_bonus}`,
      fact.dual_attack_bonus ? `双攻 +${fact.dual_attack_bonus}%` : ""].filter(Boolean).join(" · ");
    const submit = (lethal: boolean) => {
      if (disabled || !fact.can_confirm || !fact.entry_event_id) return;
      onSubmit({ side, elf_id: fact.elf_id, entry_event_id: fact.entry_event_id,
        turn_number: fact.turn_number, lethal_threat: lethal });
    };
    return (
      <section key={side} aria-label={label}
        className="space-y-1.5 rounded-lg border border-amber-500/40 bg-amber-500/5 p-2 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <strong>{label} · 第 {fact.turn_number} 回合</strong>
          <span role="status" className={cn(!confirmed && !fact.activated_this_entry && "text-warning")}>
            {confirmed ? fact.lethal_threat ? "已确认有致命威胁" : "已确认无致命威胁"
              : fact.activated_this_entry ? "本次入场已激活" : "尚未确认"}
          </span>
        </div>
        {fact.can_confirm ? <>
          <p className="text-muted-foreground">请按局内信息确认回合开始时敌方技能能否击败自己。存在威胁时{bonus}。</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={disabled || !fact.entry_event_id}
              onClick={() => submit(true)}>有致命威胁</Button>
            <Button size="sm" variant="outline" disabled={disabled || !fact.entry_event_id}
              onClick={() => submit(false)}>无致命威胁</Button>
          </div>
          <p className="text-muted-foreground">热门技能仅供参考，未确认前保留计算中的未知因素。</p>
        </> : <p className="text-muted-foreground">
          {fact.reason}
          {fact.confirmation_event_id && <Link to="/events" className="ml-2 text-primary underline">查看事件日志</Link>}
        </p>}
        {fact.activated_this_entry && <p className="text-muted-foreground">哨兵本次入场不再重复加速，行动结束后按实际结果录入离场和替补。</p>}
      </section>
    );
  });
}
