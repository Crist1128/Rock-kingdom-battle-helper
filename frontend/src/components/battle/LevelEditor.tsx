import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { api } from "@/lib/api";
import type { BattleElfStateDict } from "@/types/api";

export function LevelEditor({ elf, disabled }: { elf: BattleElfStateDict; disabled: boolean }) {
  const client = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const level = elf.level ?? 60;
  const save = useMutation({
    mutationKey: ["battle-effects", elf.battle_id, "level"],
    mutationFn: (value: number) => api.battles.changeLevel(elf.battle_id, elf.state_id!, value),
    onSuccess: async state => {
      setDraft(null);
      client.setQueryData(["battle-state", elf.battle_id], state);
      await Promise.all(["timeline", "enemy-estimate", "enemy-estimate-evidence"].map(key =>
        client.invalidateQueries({ queryKey: [key, elf.battle_id] })));
    },
  });
  if (draft === null) return (
    <button type="button" disabled={disabled || !elf.state_id} aria-label={`调整等级，当前 ${level} 级`}
      className="inline-flex flex-wrap items-center gap-1 rounded-lg border bg-background/60 px-2 py-1 text-xs tabular-nums enabled:hover:border-primary"
      onClick={() => { save.reset(); setDraft(String(level)); }}>
      {level} 级
      {!!elf.pending_level_gain && <span className="text-primary">下次入场 +{elf.pending_level_gain}</span>}
      {!disabled && <Pencil className="h-3 w-3 text-primary" />}
    </button>
  );
  const value = Number(draft);
  const valid = Number.isInteger(value) && value >= 1 && value <= 99;
  return (
    <form className="flex flex-wrap items-center gap-1 text-xs" onSubmit={event => {
      event.preventDefault();
      if (valid && !disabled && !save.isPending) save.mutate(value);
    }} onKeyDown={event => { if (event.key === "Escape" && !save.isPending) setDraft(null); }}>
      <label>等级 <input autoFocus type="number" min={1} max={99} required value={draft}
        className="w-16 rounded border bg-background p-1 text-center" disabled={save.isPending}
        onFocus={event => event.target.select()} onChange={event => setDraft(event.target.value)} /></label>
      <button type="submit" disabled={!valid || disabled || save.isPending}
        className="rounded bg-primary px-2 py-1 text-primary-foreground disabled:opacity-50">确定</button>
      <button type="button" className="p-1" disabled={save.isPending} onClick={() => setDraft(null)}>取消</button>
      <span className="basis-full text-muted-foreground">仅本局 · 保留已损失生命{valid && value < level && "，降级可能力竭"}</span>
      {save.error && <span role="alert" className="basis-full text-destructive">{save.error.message}</span>}
    </form>
  );
}
