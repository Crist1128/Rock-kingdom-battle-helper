import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import type { BattleSkillSlotDict } from "@/types/api";

export function SkillPowerEditor({ slot, onClose, onPreviewPower }: {
  slot: BattleSkillSlotDict;
  onClose: () => void;
  onPreviewPower?: (power: number | null) => void;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(() => String(slot.current_power ?? slot.static_base_power ?? ""));
  const random = slot.skill_name === "占星术" && slot.slot_kind !== "preview";
  const [cost, setCost] = useState(() => String(slot.current_energy_cost ?? ""));
  const invalid = !draft.trim() || (random && (!cost.trim() || !Number.isInteger(Number(cost))
    || Number(cost) < 0 || Number(cost) > 99));
  const update = useMutation({
    mutationFn: (power: number | null) =>
      api.battles.updateSkillSlotRuntime(slot.battle_id, slot.slot_id, {
        current_power: power,
        ...(random ? { current_energy_cost: power == null ? null : Number(cost) } : {}),
        notes: power === null ? "手动清除技能槽威力覆盖" : "手动填写技能槽威力覆盖",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["battle-state", slot.battle_id] });
      queryClient.invalidateQueries({ queryKey: ["timeline", slot.battle_id] });
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate"] });
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate-evidence"] });
      onClose();
    },
  });
  const apply = (power: number | null) => {
    if (slot.slot_kind === "preview") {
      onPreviewPower?.(power);
      onClose();
    } else {
      update.mutate(power);
    }
  };
  return (
    <form className="space-y-1 border-t bg-primary/5 p-1.5 motion-safe:animate-fade-in-up"
      noValidate
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.nativeEvent.isComposing && !update.isPending) onClose();
      }}
      onSubmit={(event) => {
        event.preventDefault();
        if (update.isPending || invalid) return;
        const power = Math.trunc(Number(draft));
        if (Number.isFinite(power)) apply(Math.max(0, Math.min(999, power)));
      }}>
      <Input
        aria-label="技能威力"
        className="h-7 px-1.5 text-center"
        type="number"
        min={0}
        max={999}
        value={draft}
        placeholder="威力"
        autoFocus
        onFocus={(event) => event.target.select()}
        onChange={(event) => setDraft(event.target.value)}
      />
      {random && <Input aria-label="占星术实际能耗" className="h-7 px-1.5 text-center"
        type="number" min={0} max={99} value={cost} placeholder="本次能耗"
        onChange={event => setCost(event.target.value)} />}
      <div className="grid grid-cols-2 gap-1">
        <Button type="submit" size="sm" className="h-7 px-0" disabled={update.isPending || invalid}>
          {slot.slot_kind === "preview" ? "试算" : "保存"}
        </Button>
        <Button type="button" size="sm" variant="outline" className="h-7 px-0"
          disabled={update.isPending || (slot.current_power == null && (!random || slot.current_energy_cost == null))}
          onClick={() => apply(null)}>清除</Button>
      </div>
      {update.error && <div className="text-[11px] text-destructive">保存失败：{update.error.message}</div>}
    </form>
  );
}
