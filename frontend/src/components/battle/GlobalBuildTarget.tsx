import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { api } from "@/lib/api";
import { safeJsonParse, statName } from "@/lib/utils";
import type { BattleElfStateDict, NatureDefinitionOut, PlayerElfBuildOut, SelfBuildChangeInput } from "@/types/api";
import { STAT_KEYS } from "./TalentGrid";

export function GlobalBuildTarget({ elf, draft, natures, pending, disabled, onBack, onApply }: {
  elf: BattleElfStateDict; draft: SelfBuildChangeInput; natures: NatureDefinitionOut[]; pending: boolean; disabled: boolean;
  onBack: () => void; onApply: (id: string) => void;
}) {
  const [choice, setChoice] = useState("");
  const builds = useQuery({
    queryKey: ["player-builds", elf.elf_id], queryFn: () => api.playerBuilds.list(elf.elf_id), staleTime: 0,
  });
  const presets = useQuery({
    queryKey: ["team-presets", "self-build"], queryFn: () => api.teamPresets.list({ side_usage: "self" }),
    staleTime: 0,
  });
  const candidates = (builds.data ?? []).filter(b => b.elf_id === elf.elf_id &&
    (!elf.source_build_id || b.build_id === elf.source_build_id));
  const target = candidates.length === 1 ? candidates[0] : candidates.find(b => b.build_id === choice);
  const teams = presets.data?.filter(team => team.slots.some(s => s.build_id === target?.build_id));
  const previous = safeJsonParse<Record<string, number> | null>(target?.individual_talent_distribution_json, null);
  const changes = STAT_KEYS.filter(key => (previous?.[key] ?? 0) !== draft.individual_talent_distribution[key])
    .map(key => statName(key) + " " + (previous?.[key] ?? 0) + " → " + draft.individual_talent_distribution[key]);
  if (target && target.nature_id !== draft.nature_id) {
    const name = (id: string) => natures.find(n => n.nature_id === id)?.nature_name ?? id;
    changes.unshift(name(target.nature_id) + " → " + name(draft.nature_id));
  }
  function describe(build: PlayerElfBuildOut) {
    const nature = natures.find(n => n.nature_id === build.nature_id);
    return [build.build_name || build.elf_name || elf.elf_name, nature?.nature_name, build.is_default && "默认",
      candidates.length > 1 && "#" + build.build_id.slice(-6)].filter(Boolean).join(" · ");
  }

  return <div className="space-y-3">
    <div className="space-y-1.5 rounded-lg border border-primary/30 bg-primary/5 p-3 text-xs leading-5">
      <strong className="text-sm">同步到本场和己方配置</strong>
      {builds.isError ? <button className="block text-destructive" onClick={() => builds.refetch()}>配置读取失败，点击重试</button>
        : builds.isLoading ? <p>正在读取己方配置…</p>
        : !candidates.length ? <p className="text-warning">{elf.source_build_id ? "开局使用的配置已失效。" : "未找到这只精灵的配置。"}仍可只应用到本场。</p>
        : candidates.length === 1 ? <p className="break-all text-primary">目标配置 · {candidates[0].build_name || elf.elf_name || elf.elf_id}</p>
        : <Select aria-label="选择要同步的己方配置" value={choice} disabled={pending}
            className="h-9 py-1 text-xs" onChange={e => setChoice(e.target.value)}>
            <option value="">旧对局有多套可选配置，请选择</option>
            {candidates.map(b => <option key={b.build_id} value={b.build_id}>{describe(b)}</option>)}
          </Select>}
      {target && <>
        <p>{changes.length ? changes.join("　") : "己方配置已一致，本次只需更新本场。"}</p>
        {teams?.length ? <p className="max-h-16 overflow-y-auto break-all">关联配队 · {teams.map(t => t.preset_name).join("、")}</p> : null}
        <p className="text-muted-foreground">关联配队下次出战时使用新培养。技能和其他对局保持原样。</p>
      </>}
    </div>
    <div className="flex justify-end gap-2">
      <Button variant="outline" disabled={pending} onClick={onBack}>返回修改</Button>
      <Button disabled={!target || builds.isFetching || builds.isError || pending || disabled}
        onClick={() => target && onApply(target.build_id)}>{pending ? "正在同步…" : "确认同步"}</Button>
    </div>
  </div>;
}
