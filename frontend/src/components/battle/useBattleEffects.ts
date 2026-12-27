import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { BattleEffectInstanceDict } from "@/types/api";

export function useBattleEffects(battleId: string, turnNumber: number) {
  const queryClient = useQueryClient();
  const definitions = useQuery({
    queryKey: ["effects", "all"],
    queryFn: () => api.effects.list({ limit: 500 }),
    staleTime: 60_000,
  });
  const mutationKey = ["battle-effects", battleId];
  const onSuccess = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["battle-state", battleId] }),
      queryClient.invalidateQueries({ queryKey: ["timeline", battleId] }),
    ]);
  };
  const applyMutation = useMutation({ mutationKey, mutationFn: api.effects.apply, onSuccess });
  const removeMutation = useMutation({
    mutationFn: (instanceId: string) => api.effects.remove(instanceId, { reason: "manual_remove" }),
    mutationKey,
    onSuccess,
  });
  const clearLayersMutation = useMutation({
    mutationFn: (payload: { effect: BattleEffectInstanceDict; layers: number }) =>
      api.battles.createEvent(battleId, {
        turn_number: turnNumber,
        event_type: "effect_dispel",
        actor_side: payload.effect.owner_side ?? "self",
        actor_elf_id: payload.effect.owner_elf_id ?? null,
        target_side: payload.effect.owner_side ?? null,
        target_elf_id: payload.effect.owner_elf_id ?? null,
        manual_override: true,
        payload_json: JSON.stringify({
          manual_effect_operations: [
            {
              op_type: "clear_effect_layers",
              target: payload.effect.owner_side ?? "field",
              selected_effect_instance_layers: [
                { instance_id: payload.effect.instance_id, layers: payload.layers },
              ],
            },
          ],
        }),
        notes: "手动指定消除状态层数",
      }),
    mutationKey,
    onSuccess,
  });
  const dedicationMutation = useMutation({
    mutationKey,
    mutationFn: ({ battleId: targetBattleId, payload }: {
      battleId: string;
      payload: Parameters<typeof api.battles.submitRandomDedication>[1];
    }) => api.battles.submitRandomDedication(targetBattleId, payload),
    onSuccess,
  });
  return { definitions, applyMutation, removeMutation, clearLayersMutation, dedicationMutation };
}
