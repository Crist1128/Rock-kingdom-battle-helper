import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { LevelField } from "@/components/LevelField";
import { api } from "@/lib/api";
import type { BattleElfStateDict } from "@/types/api";

export function LevelEditor({ elf, disabled }: { elf: BattleElfStateDict; disabled: boolean }) {
  const client = useQueryClient();
  const [lowerTo, setLowerTo] = useState<number | null>(null);
  const level = elf.level ?? 60;
  const save = useMutation({
    mutationKey: ["battle-effects", elf.battle_id, "level"],
    mutationFn: (value: number) => api.battles.changeLevel(elf.battle_id, elf.state_id!, value),
    onSuccess: async state => {
      setLowerTo(null);
      client.setQueryData(["battle-state", elf.battle_id], state);
      await Promise.all(["timeline", "enemy-estimate", "enemy-estimate-evidence"].map(key =>
        client.invalidateQueries({ queryKey: [key, elf.battle_id] })));
    },
  });
  const locked = disabled || !elf.state_id || save.isPending;
  const choose = (value: number) => {
    if (locked || value === level || !Number.isInteger(value) || value < 1 || value > 99) return;
    save.reset();
    // 降级保留已损失生命，受伤时需要防止误点导致力竭。
    if (value < level && elf.current_hp_percent !== 100 && !elf.is_defeated) {
      setLowerTo(value);
      return;
    }
    setLowerTo(null);
    save.mutate(value);
  };
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-1 text-xs">
      <LevelField compact value={level} disabled={locked} onChange={choose} />
      {!!elf.pending_level_gain && <span className="text-primary">下次入场 +{elf.pending_level_gain}</span>}
      {save.isPending && <span role="status">保存中</span>}
      {lowerTo !== null && (
        <div className="flex basis-full flex-wrap items-center gap-1">
          <span className="text-warning">降至 {lowerTo} 级可能力竭</span>
          <button type="button" disabled={locked}
            className="rounded bg-primary px-2 py-1 text-primary-foreground disabled:opacity-50"
            onClick={() => { setLowerTo(null); save.mutate(lowerTo); }}>确定</button>
          <button type="button" className="p-1" onClick={() => setLowerTo(null)}>取消</button>
        </div>
      )}
      {save.error && <span role="alert" className="basis-full text-destructive">{save.error.message}</span>}
    </div>
  );
}
