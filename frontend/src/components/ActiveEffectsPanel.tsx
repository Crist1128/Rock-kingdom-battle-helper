import { useState } from "react";
import { useBattleEffects } from "./battle/useBattleEffects";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { buildEffectLayerSummary, effectRuleHint } from "@/lib/effectLayerSummary";
import { effectCategoryName, ownerScopeName, sideName } from "@/lib/utils";
import type { BattleEffectInstanceDict } from "@/types/api";

type EffectGroup = {
  key: string;
  label: string;
  match: (effect: BattleEffectInstanceDict) => boolean;
  hideWhenEmpty?: boolean;
};

export function ActiveEffectsPanel({
  battleId,
  effects,
  turnNumber,
  disabled = false,
}: {
  battleId: string;
  effects: BattleEffectInstanceDict[];
  turnNumber: number;
  disabled?: boolean;
}) {
  const [clearLayersByInstance, setClearLayersByInstance] = useState<Record<string, number>>({});
  const { definitions: { data: definitions = [] }, removeMutation, clearLayersMutation } = useBattleEffects(battleId, turnNumber);
  const defById = Object.fromEntries(definitions.map((item) => [item.effect_id, item]));
  const hiddenSkillSlotCount = effects.filter((effect) => effect.owner_scope === "skill_slot").length;

  const groups: EffectGroup[] = [
    {
      key: "elf:self",
      label: "我方精灵",
      match: (e) => e.owner_scope === "elf" && e.owner_side === "self",
    },
    {
      key: "elf:enemy",
      label: "敌方精灵",
      match: (e) => e.owner_scope === "elf" && e.owner_side === "enemy",
    },
    {
      key: "side:self",
      label: "我方队伍侧 / 印记",
      match: (e) => e.owner_scope === "side" && e.owner_side === "self",
    },
    {
      key: "side:enemy",
      label: "敌方队伍侧 / 印记",
      match: (e) => e.owner_scope === "side" && e.owner_side === "enemy",
    },
    {
      key: "side:unknown",
      label: "未指定队伍侧 / 印记",
      match: (e) => e.owner_scope === "side" && !e.owner_side,
      hideWhenEmpty: true,
    },
    { key: "field", label: "天气 / 战场", match: (e) => e.owner_scope === "field" },
    {
      key: "turn",
      label: "回合临时（高级）",
      match: (e) => e.owner_scope === "turn",
      hideWhenEmpty: true,
    },
  ];

  return (
    <div className="space-y-3">
      {(clearLayersMutation.error || removeMutation.error) && (
        <div role="alert" className="text-xs text-destructive">
          {clearLayersMutation.error?.message ?? removeMutation.error?.message}
        </div>
      )}
      {hiddenSkillSlotCount > 0 ? (
        <div className="rounded-xl border border-info/25 bg-info/10 p-2 text-xs text-info">
          有 {hiddenSkillSlotCount} 个技能槽侧修正已移到对应技能卡展示，不再混入普通状态栏。
        </div>
      ) : null}
      {groups.map((group) => {
        const items = effects.filter(group.match);
        if (group.hideWhenEmpty && items.length === 0) return null;
        return (
          <div key={group.key} className="rounded-2xl border bg-raised/60 p-3">
            <div className="mb-2 flex items-center justify-between">
              <div className="text-sm font-semibold">{group.label}</div>
              <Badge variant="outline">{items.length}</Badge>
            </div>
            {items.length === 0 ? <div className="text-xs text-muted-foreground">暂无状态</div> : null}
            <div className="space-y-2">
              {items.map((effect) => {
                const def = defById[effect.effect_id];
                const summary = buildEffectLayerSummary(def, effect.layers);
                return (
                  <div key={effect.instance_id} className="flex items-center justify-between gap-2 rounded-xl bg-raised/60 p-2 text-xs">
                    <div className="min-w-0 flex-1">
                      <div className="font-medium">{summary.displayName ?? def?.effect_name ?? effect.effect_id}</div>
                      <div className="text-muted-foreground">
                        {effectCategoryName(def?.category ?? effect.category)} / {ownerScopeName(effect.owner_scope)} / {effect.owner_side ? sideName(effect.owner_side) : "战场"} / {effect.owner_elf_id ?? effect.field_id ?? "--"}
                      </div>
                      {def && <div className="text-muted-foreground">{effectRuleHint(def, definitions)}</div>}
                      {summary.finalTexts.length > 0 ? (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {summary.finalTexts.map((text) => (
                            <Badge key={text} variant="outline" className="border-success/25 bg-success/10 text-success">
                              按层数 {text}
                            </Badge>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    <div className="flex flex-wrap items-center justify-end gap-2">
                      <Badge variant="secondary">{summary.layerText}</Badge>
                      <Input
                        className="h-8 w-20"
                        type="number"
                        min={1}
                        max={Number(effect.layers ?? 1)}
                        value={clearLayersByInstance[effect.instance_id] ?? 1}
                        onChange={(event) =>
                          setClearLayersByInstance((current) => ({
                            ...current,
                            [effect.instance_id]: Math.max(1, Number(event.target.value) || 1),
                          }))
                        }
                      />
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={disabled || clearLayersMutation.isPending}
                        onClick={() =>
                          clearLayersMutation.mutate({
                            effect,
                            layers: Math.min(
                              clearLayersByInstance[effect.instance_id] ?? 1,
                              Number(effect.layers ?? 1),
                            ),
                          })
                        }
                      >
                        消层
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={disabled || removeMutation.isPending}
                        onClick={() => removeMutation.mutate(effect.instance_id)}
                      >
                        移除
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}
