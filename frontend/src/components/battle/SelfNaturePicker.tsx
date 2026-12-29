import { useState } from "react";
import { cn, statName } from "@/lib/utils";
import type { NatureDefinitionOut } from "@/types/api";
import { STAT_KEYS } from "./TalentGrid";

export function NatureModifiers({ nature }: { nature: NatureDefinitionOut }) {
  const percent = (multiplier: number) => Math.round((multiplier - 1) * 100);
  return <span className="inline-flex flex-wrap gap-x-2 text-xs">
    <span className="text-success">{statName(nature.positive_stat)} +{percent(nature.positive_multiplier)}%</span>
    <span className="text-enemy">{statName(nature.negative_stat)} {percent(nature.negative_multiplier)}%</span>
  </span>;
}

export function SelfNaturePicker({ natures, value, onChange }: {
  natures: NatureDefinitionOut[]; value: string; onChange: (natureId: string) => void;
}) {
  const selected = natures.find(n => n.nature_id === value);
  const [filter, setFilter] = useState<string>();
  const groups = STAT_KEYS.filter(key => natures.some(n => n.positive_stat === key));
  const positive = filter ?? selected?.positive_stat ?? groups[0];
  const choices = natures.filter(n => n.positive_stat === positive);
  return <section className="space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-1">
      <span>性格</span>
      {selected ? <button type="button" className="flex items-center gap-2 text-xs" title="定位当前性格"
        onClick={() => setFilter(selected.positive_stat)}>
        <strong>{selected.nature_name}</strong>
        <NatureModifiers nature={selected} />
      </button> : <span className="text-xs text-muted-foreground">请选择性格</span>}
    </div>
    <div role="group" aria-label="按正面加成筛选性格" className="grid grid-cols-3 gap-1 rounded-lg bg-background/60 p-1 min-[460px]:grid-cols-6">
      {groups.map(key => <button key={key} type="button" aria-pressed={positive === key}
        onClick={() => setFilter(key)}
        className={cn("rounded-md py-1.5 text-xs font-medium transition-colors", positive === key
          ? "bg-primary/15 text-primary ring-1 ring-inset ring-primary/40"
          : "text-muted-foreground hover:bg-raised hover:text-foreground")}>
        {statName(key)} ↑
      </button>)}
    </div>
    <div role="group" aria-label={statName(positive) + "加成性格"} className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,4.6rem),1fr))] gap-1.5">
      {choices.map(n => <button key={n.nature_id} type="button" aria-pressed={n.nature_id === value}
        aria-label={n.nature_name + "，加" + statName(n.positive_stat) + "减" + statName(n.negative_stat)}
        onClick={() => onChange(n.nature_id)}
        className={cn("rounded-lg border px-0.5 py-2 text-center transition-colors", n.nature_id === value
          ? "border-primary/60 bg-primary/10 text-primary" : "bg-raised/50 hover:border-primary/40")}>
        <span className="block text-sm font-medium">{n.nature_name}</span>
        <span className="mt-0.5 flex flex-wrap justify-center gap-x-1 text-[11px]">
          <span className="text-success">+{statName(n.positive_stat)}</span>
          <span className="text-enemy">−{statName(n.negative_stat)}</span>
        </span>
      </button>)}
    </div>
  </section>;
}
