import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DialogLayer } from "@/components/ui/DialogLayer";
import { Select } from "@/components/ui/select";
import { api } from "@/lib/api";
import { safeJsonParse, statName } from "@/lib/utils";
import type { BattleElfStateDict, IndividualTalentInput, SelfBuildChangeInput } from "@/types/api";
import { GlobalBuildTarget } from "./GlobalBuildTarget";
import { SelfNaturePicker } from "./SelfNaturePicker";
import { EMPTY_TALENTS, STAT_KEYS, TalentGrid } from "./TalentGrid";

function buildOf(elf: BattleElfStateDict): SelfBuildChangeInput {
  const raw = safeJsonParse<Partial<IndividualTalentInput> | null>(elf.individual_talent_distribution_json, null);
  const talents = { ...EMPTY_TALENTS };
  for (const key of STAT_KEYS) {
    const value = raw?.[key];
    if (typeof value === "number") talents[key] = value;
  }
  return { nature_id: elf.nature_id ?? "", individual_talent_distribution: talents };
}

/** 只在打开草稿时将已加点项预填为 10，原始快照用于比较、重置和取消。 */
function initialDraft(elf: BattleElfStateDict) {
  const draft = buildOf(elf);
  for (const key of STAT_KEYS) {
    if (draft.individual_talent_distribution[key] > 0) draft.individual_talent_distribution[key] = 10;
  }
  return draft;
}

function sameBuild(a: SelfBuildChangeInput, b: SelfBuildChangeInput) {
  return a.nature_id === b.nature_id && STAT_KEYS.every(
    key => a.individual_talent_distribution[key] === b.individual_talent_distribution[key],
  );
}

export function SelfBuildEditor({ active, team, disabled }: {
  active: BattleElfStateDict; team: BattleElfStateDict[]; disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="inline-flex min-h-7 items-center gap-1 rounded-md px-1 text-self hover:bg-self/10 disabled:text-muted-foreground"
      disabled={disabled} onClick={() => setOpen(true)} aria-haspopup="dialog"
      title="调整本局我方精灵的性格与资质">
      <Pencil size={12} />{active.nature_name || "性格"} · 资质
    </button>
    {open && <BuildDialog active={active} team={team} disabled={disabled} close={() => setOpen(false)} />}
  </>;
}

function BuildDialog({ active, team, disabled, close }: {
  active: BattleElfStateDict; team: BattleElfStateDict[]; disabled: boolean; close: () => void;
}) {
  const client = useQueryClient();
  const [selected, setSelected] = useState(active);
  const [draft, setDraft] = useState(() => initialDraft(active));
  const [review, setReview] = useState(false);
  const [pickerKey, setPickerKey] = useState(0);
  const current = team.find(elf => elf.state_id === selected.state_id);
  const original = buildOf(selected);
  const changed = !sameBuild(draft, original);
  const edited = changed && !sameBuild(draft, initialDraft(selected));
  const filled = STAT_KEYS.filter(k => original.individual_talent_distribution[k] > 0 &&
    original.individual_talent_distribution[k] < 10 && draft.individual_talent_distribution[k] === 10);
  const stale = !current || !sameBuild(buildOf(current), buildOf(selected));
  const natures = useQuery({ queryKey: ["natures"], queryFn: () => api.natures.list({ limit: 100 }) });
  const validNature = natures.data?.some(item => item.nature_id === draft.nature_id);
  const update = useMutation({
    mutationFn: (buildId?: string) => api.battles.changeSelfBuild(selected.battle_id, selected.state_id!,
      buildId ? { ...draft, scope: "global", build_id: buildId } : draft),
    onSuccess: async (state, buildId) => {
      if (buildId) {
        void client.invalidateQueries({ queryKey: ["player-builds"] });
        void client.invalidateQueries({ queryKey: ["team-presets"] });
      }
      const queryKey = ["battle-state", selected.battle_id];
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, state);
      void client.invalidateQueries({ queryKey: ["timeline", selected.battle_id] });
      close();
    },
  });
  const blocked = disabled || stale || !validNature || update.isPending;
  function select(elf: BattleElfStateDict, reset = false) {
    setSelected(elf);
    setDraft(reset ? buildOf(elf) : initialDraft(elf));
    setPickerKey(k => k + 1);
    update.reset();
  }
  function dismiss() {
    if (!update.isPending) close();
  }
  return <DialogLayer title="调整本局培养" onDismiss={dismiss}>
    <div className="grid h-full w-full place-items-center overflow-y-auto bg-black/45 p-4 text-sm text-foreground"
      onClick={event => { if (event.target === event.currentTarget) dismiss(); }}>
      <div className="w-full max-w-md space-y-3 rounded-xl border bg-card p-4 shadow-xl motion-safe:animate-fade-in-up">
        <header className="flex items-center justify-between">
          <h3 className="text-base font-semibold">调整本局培养</h3>
          <Button variant="ghost" size="sm" aria-label="关闭" disabled={update.isPending} onClick={dismiss}><X size={16} /></Button>
        </header>
        <fieldset className="min-w-0 space-y-3" disabled={disabled || update.isPending || review}>
          <label className="block space-y-1">
            <span>我方精灵</span>
            <Select data-initial-focus value={selected.state_id} disabled={edited && !stale}
              onChange={e => {
                const target = team.find(elf => elf.state_id === e.target.value);
                if (target) select(target);
              }}>
              {team.filter(elf => elf.side === "self" && elf.state_id).map(elf =>
                <option key={elf.state_id} value={elf.state_id}>
                  {elf.state_id === active.state_id ? "上场" : "场下"} · {elf.elf_name ?? elf.elf_id}
                  {elf.runtime_form_elf_name && " → " + elf.runtime_form_elf_name}
                </option>)}
            </Select>
          </label>
          {natures.isLoading ? <p>正在加载性格…</p> : <SelfNaturePicker
            key={pickerKey} natures={natures.data ?? []} value={draft.nature_id}
            onChange={nature_id => setDraft({ ...draft, nature_id })} />}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span>资质加点</span>
              <button type="button" className="text-xs text-primary disabled:text-muted-foreground" disabled={!current || (!changed && !stale)}
                onClick={() => current && select(current, true)}>还原本场数值</button>
            </div>
            <div className="px-1.5">
              <TalentGrid values={draft.individual_talent_distribution} onChange={(key, value) =>
                setDraft({ ...draft, individual_talent_distribution: { ...draft.individual_talent_distribution, [key]: value } })} />
            </div>
          </div>
        </fieldset>
        {filled.length > 0 && <p className="text-xs text-warning">
          {filled.map(k => statName(k) + " " + original.individual_talent_distribution[k]).join("、")} 已预填为 10，可用箭头微调。
        </p>}
        {!selected.individual_talent_distribution_json && <p className="text-xs text-warning">这场对局没有保存原资质，请核对全部六项。</p>}
        {natures.isError && <button className="text-destructive" onClick={() => natures.refetch()}>性格加载失败，点击重试</button>}
        {stale && <p role="alert" className="text-warning">本局培养已变化，请还原本场数值后再调整。</p>}
        {update.error && <p role="alert" className="text-destructive">{update.error.message}</p>}
        {review ? <GlobalBuildTarget elf={selected} draft={draft} natures={natures.data ?? []}
          pending={update.isPending} disabled={blocked}
          onBack={() => { setReview(false); update.reset(); }} onApply={id => update.mutate(id)} />
          : <>
            <p className="text-xs leading-5 text-muted-foreground">保留血量比例，重算速度与伤害。全局同步会同时修改己方配置。</p>
            <footer className="flex flex-wrap items-center justify-end gap-2">
              <Button className="mr-auto px-2" variant="ghost" disabled={update.isPending} onClick={dismiss}>取消</Button>
              <Button className="px-3" variant="outline" disabled={blocked}
                onClick={() => { setReview(true); update.reset(); }}>应用到全局</Button>
              <Button className="px-3" disabled={blocked || !changed} onClick={() => update.mutate(undefined)}>
                {update.isPending ? "正在重算…" : "应用到本场"}
              </Button>
            </footer>
          </>}
      </div>
    </div>
  </DialogLayer>;
}
