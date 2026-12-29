import { useEffect, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { SkillSearchSelect } from "@/components/EntitySearchSelect";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { BattleElfStateDict, BattleSkillSlotDict, SkillDefinitionOut } from "@/types/api";
import type { SkillView } from "./SkillDamagePreview";

export function TemporarySkillPreview({ owner, view, children }: {
  owner: BattleElfStateDict;
  view: SkillView;
  children: (slot: BattleSkillSlotDict, view: SkillView) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [skill, setSkill] = useState<SkillDefinitionOut | null>(null);
  const [power, setPower] = useState<number | null>(null);
  const enemy = owner.side === "enemy";
  const payload = { side: owner.side, elf_id: owner.elf_id, skill_id: skill?.skill_id ?? "", power };
  const preview = useQuery({
    queryKey: ["skill-preview", owner.battle_id, payload, view.stateUpdatedAt],
    queryFn: ({ signal }) => api.battles.previewSkill(owner.battle_id, payload, signal),
    enabled: open && Boolean(skill) && !view.refreshing,
    retry: false,
    gcTime: 0,
    // 工作台刷新时保留同一技能卡的展开状态，计算中不展示上一轮伤害。
    placeholderData: (last) => last?.skill_id === skill?.skill_id ? last : undefined,
  });
  const onTemporary = view.onTemporary;
  useEffect(() => {
    onTemporary?.(preview.isPlaceholderData ? null : preview.data ?? null);
    return () => onTemporary?.(null);
  }, [onTemporary, preview.data, preview.isPlaceholderData]);
  return (
    <details className="rounded-lg border bg-raised/50 p-2 text-xs"
      onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">
        {enemy ? "预览敌方额外技能" : "预览临时技能"}{skill && ` · ${skill.skill_name}`}
      </summary>
      <SkillSearchSelect
        elfId={owner.effective_elf_id ?? owner.elf_id}
        label={enemy ? "选择敌方额外技能" : "选择临时技能"}
        value={skill?.skill_id}
        onChange={(_, next) => { setSkill(next); setPower(null); }}
        placeholder="搜索变换、复制或额外获得的技能"
        resultsMode="focus"
      />
      <div className="mt-2 space-y-2">
        {skill && (preview.isError ? (
          <div role="alert" className="flex items-center justify-between gap-2 text-destructive">
            {preview.error.message}
            <Button type="button" size="sm" variant="outline" onClick={() => preview.refetch()}>重试</Button>
          </div>
        ) : preview.data ? (
          <div key={skill.skill_id}>
            {children(preview.data, {
              ...view,
              refreshing: view.refreshing || preview.isPlaceholderData,
              onPreviewPower: setPower,
            })}
          </div>
        ) : <p role="status">正在计算技能预览…</p>)}
        <p className="text-muted-foreground">
          {skill ? "点击技能名可填入本回合行动。威力调整仅用于试算。" :
            enemy ? "试算不会将技能记为敌方已知技能。" : "按当前对局试算，不占用携带技能槽。"}
        </p>
      </div>
    </details>
  );
}
