import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Select } from "@/components/ui/select";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { sideName } from "@/lib/utils";
import type { BattleStateOut, ReturnBonus, StepChoiceInput } from "@/types/api";

function effectText(item: ReturnBonus["effects"][number]) {
  const changes = [
    Number(item.power_add) ? `威力 +${item.power_add}` : "",
    item.use_count_delta ? `使用次数 +${item.use_count_delta}` : "",
    item.energy_cost_delta ? `能耗 ${item.energy_cost_delta}` : "",
    item.opponent_cost ? `敌方全技能能耗 +${item.opponent_cost}` : "",
  ].filter(Boolean).join(" · ");
  return [item.label ?? item.effect_name, changes].filter(Boolean).join(" · ") || "未解析效果";
}

export function ReturnBonusPanel({ state, disabled }: { state: BattleStateOut; disabled: boolean }) {
  const { toast } = useToast();
  const client = useQueryClient();
  const id = state.battle.battle_id;
  const submit = useMutation({
    mutationKey: ["step-choice", id],
    mutationFn: (input: StepChoiceInput) => api.battles.confirmStep(id, input),
    onSuccess: (next) => {
      client.setQueryData(["battle-state", id], next);
      return client.invalidateQueries({ queryKey: ["timeline", id] });
    },
    onError: (error) => toast(error.message, "error"),
  });
  if (state.battle.phase !== "battle") return null;
  return (["self", "enemy"] as const).map((side) => {
    const bonus = state.return_bonuses?.[side];
    if (!bonus || (!bonus.inherit && !bonus.next_use_count)) return null;
    const attacks = state.skill_slots.filter((slot) =>
      slot.side === side && slot.elf_id === bonus.elf_id
      && (slot.skill_category === "magic" || slot.skill_category === "physical")
      && (bonus.eligible_skill_ids?.includes(slot.skill_id) ??
        (slot.slot_kind === "confirmed_virtual" || (slot.slot_index < 4
          && (!slot.slot_kind || slot.slot_kind === "carried")))));
    const confirmed = attacks.filter((slot) => bonus.choices[slot.skill_id]).length;
    const entry = bonus.entry_id;
    const manual = bonus.inherit === "manual" && entry && bonus.effects.length > 0;
    return (
      <section key={side} className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <strong>{sideName(side)}返场 · 仅本回合</strong>
          {bonus.next_use_count > 0 && <span>下次所选技能使用次数 +{bonus.next_use_count}</span>}
          {bonus.inherit && <span>{!bonus.effects.length ? "踏雷 · 暂无已触发的迸发"
            : manual ? `踏雷 · 已确认 ${confirmed}/${attacks.length} 招，未确认的效果不计入预估`
            : `踏雷 · 已继承全部 ${bonus.effects.length} 种迸发`}</span>}
        </div>
        {manual && !attacks.length && <p>尚未记录携带的攻击技能，热门推荐不会当作已知技能。</p>}
        {manual && <div className="grid gap-2 @lg:grid-cols-2">
          {attacks.map((slot) => (
            <label key={slot.slot_id} className="flex min-w-0 items-center gap-2">
              <span className="shrink-0">{slot.skill_name}</span>
              <Select className="h-8 min-w-0 text-xs" disabled={disabled || submit.isPending}
                value={bonus.choices[slot.skill_id] ?? ""}
                onChange={(event) => submit.mutate({
                  entry_id: entry, skill_id: slot.skill_id, effect_key: event.target.value || null,
                })}>
                <option value="">未确认</option>
                {bonus.effects.map((effect) => (
                  <option key={effect.effect_key} value={effect.effect_key}>{effectText(effect)}</option>
                ))}
              </Select>
            </label>
          ))}
        </div>}
      </section>
    );
  });
}
