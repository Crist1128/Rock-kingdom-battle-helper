import { useEffect, useRef, useState } from "react";
import { ArrowRight } from "lucide-react";
import { Input } from "@/components/ui/input";
import type { BattleElfStateDict, Side } from "@/types/api";

type Reading = number | "";

/** 血条与飘字独立记录。换目标或换招清空旧读数，同一笔录入期间刷新不覆盖人工输入。 */
export function useDamageEvidence(side: Side, elf: BattleElfStateDict | undefined, identity: string, multiplier = 1) {
  const percent = side === "enemy";
  const current = percent ? elf?.current_hp_percent : elf?.current_hp_value;
  const [before, setBefore] = useState<Reading | undefined>();
  const [after, setAfter] = useState<Reading>("");
  const [damage, setDamage] = useState<Reading>("");
  useEffect(() => {
    setBefore(undefined);
    setAfter("");
    setDamage("");
  }, [side, elf?.elf_id, identity]);
  const start: Reading = before ?? current ?? "";
  const delta = typeof start === "number" && typeof after === "number"
    ? Number((start - after).toFixed(4)) : null;
  const total = typeof damage === "number" ? damage * multiplier : null;
  // 击倒时飘字可能大于剩余 HP。敌方百分比差不能与伤害点数直接比较。
  const conflict = delta !== null && (delta < 0 || (total !== null && (
    percent ? total === 0 && delta > 0 : after === 0 ? total < delta : delta !== total
  )));
  return {
    percent, start, after, damage, total, multiplier, delta, conflict, setAfter, setDamage,
    prefilled: before === undefined && start !== "",
    setBefore,
    fields: percent
      ? { hp_percent_before: start === "" ? undefined : start, hp_percent_after: after === "" ? undefined : after }
      : { hp_value_before: start === "" ? undefined : start, hp_value_after: after === "" ? undefined : after },
  };
}

export function DamageEvidence({ evidence: e, label, autoFocus = false, minDamage = 0 }: {
  evidence: ReturnType<typeof useDamageEvidence>;
  label: string;
  autoFocus?: boolean;
  minDamage?: number;
}) {
  const beforeRef = useRef<HTMLInputElement>(null);
  const afterRef = useRef<HTMLInputElement>(null);
  const damageRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (autoFocus) (beforeRef.current?.value ? afterRef : beforeRef).current?.focus();
  }, [autoFocus]);
  const unit = e.percent ? "%" : "";
  const side = e.percent ? "敌方" : "我方";
  const hpInput = (before: boolean) => (
    <label className="min-w-0 space-y-1 text-xs font-medium">
      <span>{before ? "受击前" : "受击后"} HP{unit}</span>
      <Input ref={before ? beforeRef : afterRef} type="number" inputMode={e.percent ? "decimal" : "numeric"}
        aria-label={side + (before ? "受击前 HP" : "受击后 HP") + unit}
        min={0} max={e.percent ? 100 : undefined} step={e.percent ? "any" : 1}
        placeholder="未知留空" className="bg-background font-num text-base"
        value={before ? e.start : e.after} onFocus={event => event.target.select()}
        onKeyDown={event => {
          if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
          event.preventDefault();
          (before ? afterRef : damageRef).current?.focus();
        }}
        onChange={event => (before ? e.setBefore : e.setAfter)(
          event.target.value === "" ? "" : event.target.valueAsNumber
        )} />
    </label>
  );
  return (
    <section className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-3">
      <div className="flex items-center justify-between gap-2 text-sm font-semibold">
        <span>{side}受击</span>
        <span className="text-xs font-normal text-muted-foreground" aria-live="polite">
          {e.delta !== null ? `HP ${e.delta > 0 ? "−" : e.delta < 0 ? "+" : ""}${Math.abs(e.delta)}${e.percent ? " 个百分点" : ""}`
            : e.prefilled ? "已带入当前 HP，可改" : "按游戏读数填写"}
        </span>
      </div>
      <div className="grid grid-cols-[1fr_auto_1fr] items-end gap-2">
        {hpInput(true)}
        <ArrowRight aria-hidden className="mb-3 h-4 w-4 text-muted-foreground" />
        {hpInput(false)}
      </div>
      <label className="block space-y-1 text-xs font-medium">
        <span>{label}</span>
        <span className="block font-normal text-muted-foreground">
          等飘字停止变化后填写最终数字。看不清时可以只填 HP 前后变化。
        </span>
        <Input type="number" inputMode="numeric" min={minDamage} step={1} ref={damageRef}
          className="bg-background font-num text-base" value={e.damage} onFocus={event => event.target.select()}
          placeholder={minDamage ? "填写实际扣血" : "填写游戏飘字，无伤填 0"}
          onChange={event => e.setDamage(event.target.value === "" ? "" : event.target.valueAsNumber)} />
      </label>
      {e.multiplier > 1 && e.total !== null && (
        <p className="text-xs text-muted-foreground">{e.damage} × {e.multiplier} 段，共 {e.total} 点伤害</p>
      )}
      {!e.percent && e.damage === "" && e.delta !== null && e.delta > 0 && e.after !== 0 && e.multiplier === 1 && (
        <button type="button" className="text-xs font-medium text-primary hover:underline"
          onClick={() => { if (e.delta !== null) e.setDamage(e.delta); damageRef.current?.focus(); }}>
          确认仅有本次扣血，填入差值 {e.delta}
        </button>
      )}
      {e.conflict && <p role="alert" className="rounded-lg bg-warning/10 p-2 text-xs text-warning">
        血量变化与伤害不符。保存时保留两项读数，按受击后 HP 更新血条，本笔暂停反推。
      </p>}
    </section>
  );
}
