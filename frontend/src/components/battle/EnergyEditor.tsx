import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { EnergyPips } from "@/components/EnergyPips";
import { api } from "@/lib/api";
import type { BattleElfStateDict } from "@/types/api";

export function EnergyEditor({ battleId, elf, turn, disabled }: {
  battleId: string;
  elf: BattleElfStateDict;
  turn: number;
  disabled: boolean;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const client = useQueryClient();
  const save = useMutation({
    mutationKey: ["battle-effects", battleId, "energy"],
    mutationFn: (value: number) => api.battles.createResourceEvent(battleId, {
      turn_number: turn, target_side: elf.side, target_elf_id: elf.elf_id,
      resource_type: "energy", change_type: "manual_set", value_type: "value", value,
    }),
    onSuccess: async () => {
      setDraft(null);
      await Promise.all(["battle-state", "timeline"].map(key =>
        client.invalidateQueries({ queryKey: [key, battleId] })));
    },
  });

  if (draft === null) return (
    <button type="button" disabled={disabled} aria-label={`调整能量，当前 ${elf.energy ?? "未知"}`}
      className="inline-flex items-center gap-1 rounded-lg border bg-background/60 px-2 py-1 enabled:hover:border-primary"
      onClick={() => { save.reset(); setDraft(String(elf.energy ?? "")); }}>
      {elf.energy == null ? <span className="text-xs">能量未知</span> : <EnergyPips value={elf.energy} />}
      {!disabled && <Pencil className="h-3 w-3 text-primary" />}
    </button>
  );
  const value = Number(draft);
  const valid = draft !== "" && Number.isInteger(value) && value >= 0 && value <= 99;
  return (
    <form className="flex flex-wrap items-center gap-1 text-xs"
      onSubmit={event => { event.preventDefault(); if (valid && !disabled && !save.isPending) save.mutate(value); }}
      onKeyDown={event => { if (event.key === "Escape" && !save.isPending) setDraft(null); }}>
      <label className="flex items-center gap-1">能量
        <input autoFocus type="number" min={0} max={99} required value={draft} disabled={save.isPending}
          onFocus={event => event.target.select()} onChange={event => setDraft(event.target.value)}
          className="w-16 rounded border bg-background p-1 text-center" />
      </label>
      <button type="submit" className="rounded bg-primary px-2 py-1 text-primary-foreground disabled:opacity-50"
        disabled={disabled || !valid || save.isPending}>{save.isPending ? "保存中" : "确定"}</button>
      <button type="button" className="p-1 text-muted-foreground" disabled={save.isPending} onClick={() => setDraft(null)}>取消</button>
      {save.error && <span role="alert" className="basis-full text-destructive">{save.error.message}</span>}
    </form>
  );
}
