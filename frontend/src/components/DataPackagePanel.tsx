import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, Download, FileUp, ShieldCheck, Upload, PackageOpen, DatabaseBackup } from "lucide-react";
import { PackageHistory, kindNames, prettySize } from "./settings/PackageHistory";
import { PackageVersions, PackageDetails, PackageIssues, risks } from "./settings/PackageVersions";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useConfirm } from "@/components/ui/confirm";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { clearPreparationDrafts } from "@/lib/preparationDraft";
import { useAppStore } from "@/store/useAppStore";
import type { DataPackageInfo, DataPackageResult, PackageImportOptions, RocomDataUpdateAccepted } from "@/types/api";

const tabs = ["导入数据", "导出公共包", "个人备份与历史"] as const;
const resetPhrase = "清空并重新开始";
const labels: Record<string, string> = {
  package_module_version: "模块版本", elves: "精灵", skills: "技能", learnsets: "可学技能关系", natures: "性格", types: "系别克制",
  effects: "状态", skill_rules: "技能规则", chains: "新版进化链", stages: "进化阶段",
  season: "培养预设", assets: "图片", recognition: "识屏模板", battle: "战斗",
  battle_event: "战斗事件", battle_effect_snapshot: "状态快照", team_preset: "队伍",
  player_elf_build: "己方配置", team_preset_slot: "队伍成员", battle_elf_state: "精灵状态",
  elf_definition: "精灵图鉴", skill_definition: "技能图鉴", elf_learnable_skill: "技能池",
  elf_evolution_chain: "进化链（含历史）", elf_evolution_stage: "进化阶段（含历史）",
  nature_definition: "性格", type_effectiveness_rule: "系别克制", effect_definition: "状态定义",
  battle_effect_instance: "战斗状态", battle_skill_slot: "技能槽", damage_event: "伤害事件",
  effect_change_event: "状态变化", resource_change_event: "资源变化", player_elf_build_skill: "配置技能",
  enemy_panel_estimate: "敌方面板推算", enemy_panel_estimate_evidence: "推算证据",
};
const errorText = (e: unknown) => e instanceof Error ? e.message : String(e);

function ModulePicker({ names, selected, change }: {
  names: Record<string, string>; selected: string[]; change: (keys: string[]) => void;
}) {
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2">
      <span className="font-medium">选择模块</span>
      <Button variant="ghost" size="sm" onClick={() => change(Object.keys(names))}>全选</Button>
      {names.assets && <Button variant="ghost" size="sm" onClick={() => change(["assets"])}>仅图片资源</Button>}
      {names.season && <Button variant="ghost" size="sm" onClick={() => change(["season"])}>仅培养预设</Button>}
      {names.evolution && <Button variant="ghost" size="sm" onClick={() => change(["evolution"])}>仅新版进化链</Button>}
    </div>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      {Object.entries(names).map(([key, title]) => (
        <label key={key} className="flex cursor-pointer items-center gap-2 rounded-lg border p-2 has-[:checked]:border-primary/40 has-[:checked]:bg-primary/5">
          <input type="checkbox" className="accent-primary" checked={selected.includes(key)}
            onChange={(event) => change(event.target.checked ? [...selected, key] : selected.filter(k => k !== key))} />
          {title}
        </label>
      ))}
    </div>
  </div>;
}

function Changes({ diff, showSummary }: {
  diff: NonNullable<DataPackageResult["diff"]>; showSummary: boolean;
}) {
  const rows = Object.entries(diff);
  const totals = { added: 0, updated: 0, removed: 0 };
  for (const [, row] of rows) {
    totals.added += row.added;
    totals.updated += row.updated;
    totals.removed += row.removed;
  }
  const changed = (row: typeof totals) => row.added + row.updated + row.removed > 0;
  rows.sort(([, a], [, b]) => Number(changed(b)) - Number(changed(a)));
  return <>
    {showSummary && changed(totals) && <p className="font-medium tabular-nums">
      新增 {totals.added} 项 · 覆盖更新 {totals.updated} 项 · 移除 {totals.removed} 项
    </p>}
    <div className="max-h-72 overflow-auto rounded-lg border">
    <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
      <thead className="sticky top-0 bg-raised text-muted-foreground">
        <tr>{["数据", "新增", "更新", "移除", "相同"].map(k =>
          <th key={k} className="px-3 py-2 font-medium first:text-left">{k}</th>)}</tr>
      </thead>
      <tbody>{rows.map(([key, row]) => (
        <tr className="border-t" key={key}>
          <td className="px-3 py-1.5 text-left">{labels[key] ?? key}</td>
          <td className="px-3 text-success">{row.added || "·"}</td>
          <td className="px-3 text-primary">{row.updated || "·"}</td>
          <td className="px-3 text-destructive">{row.removed || "·"}</td>
          <td className="px-3 text-muted-foreground">{row.unchanged}</td>
        </tr>
      ))}</tbody>
    </table>
    </div>
  </>;
}

export function DataPackagePanel({ token }: { token: string }) {
  const client = useQueryClient();
  const confirm = useConfirm();
  const input = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [tab, setTab] = useState<typeof tabs[number]>(tabs[0]);
  const [source, setSource] = useState<File | string>();
  const [result, setResult] = useState<DataPackageResult>();
  const [selection, setSelection] = useState<string[]>();
  const [options, setOptions] = useState<PackageImportOptions>({ season_mode: "merge" });
  const [season, setSeason] = useState("");
  const [version, setVersion] = useState("");
  const [error, setError] = useState("");
  const [progress, setProgress] = useState<{ value: number; text: string }>();
  const busy = Boolean(progress);
  const status = useQuery({
    queryKey: ["data-packages", Boolean(token)],
    queryFn: () => api.dataPackages.status(token), retry: false,
  });
  const refetch = status.refetch;
  const lastToken = useRef(token);
  useEffect(() => {
    if (lastToken.current === token) return;
    lastToken.current = token;
    void refetch();
  }, [token, refetch]);

  const modules = status.data?.modules ?? {};
  const info = result?.package;
  const privatePackage = Boolean(info && info.kind !== "public");
  const fullPackage = info?.kind === "public" && !!status.data &&
    Object.keys(modules).every(key => info.modules.includes(key));
  const resetBlocked = !!result?.reset && options.reset_confirmation !== resetPhrase;
  const keys = selection ?? Object.keys(modules);
  const preview = result?.preview_token;
  const names = info ? Object.fromEntries(info.modules.map(k => [k, modules[k] ?? k])) : modules;
  const counts = status.data?.counts;
  const empty = counts?.elves === 0;
  const ready = Boolean(counts && counts.elves && counts.learnsets && counts.skills);
  const tabIcons = [Upload, PackageOpen, DatabaseBackup];

  function switchTab(next: typeof tabs[number]) {
    setTab(next);
    setOptions({ season_mode: "merge" });
    setResult(undefined);
    setError("");
    setSelection(undefined);
    setSource(undefined);
  }

  async function run(start: () => Promise<RocomDataUpdateAccepted>, newSource = false,
    expectReset = !newSource && options.reset) {
    setError("");
    setOptions(newSource ? { season_mode: "merge" } : {
      season_mode: options.season_mode, ...(options.reset && { reset: true }),
    });
    setResult(!newSource && source && info && tab === tabs[0] ? { package: info, warnings: [] } : undefined);
    setProgress({ value: 0, text: "正在提交任务…" });
    try {
      const job = await start();
      for (;;) {
        const state = await api.adminDataUpdates.getRocomJob(job.job_id, token);
        if (state.status === "failed") throw new Error(state.error ?? "任务失败");
        if (state.status === "succeeded") {
          const output = state.result as unknown as DataPackageResult;
          if (expectReset && output.preview_token && !output.reset) {
            throw new Error("当前后端不支持重置，请先更新程序并重启。");
          }
          setResult(output);
          if (output.selected) setSelection(output.selected);
          if (output.season_mode) setOptions({
            season_mode: output.season_mode, ...(output.reset && { reset: true }),
          });
          if (output.image_count !== undefined) {
            setSource(undefined);
            setSelection(undefined);
          }
          if (output.committed && output.changed) {
            if (output.reset || output.package?.kind !== "public") {
              useAppStore.getState().setCurrentBattleId(null);
              useAppStore.getState().clearRecentBattles();
              if (output.reset) clearPreparationDrafts();
              client.removeQueries({ type: "inactive" });
            }
            await client.invalidateQueries();
          }
          break;
        }
        setProgress({ value: state.progress?.percent ?? 0, text: state.progress?.message ?? "处理中" });
        await new Promise(resolve => window.setTimeout(resolve, 450));
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      await refetch();
      setProgress(undefined);
      void client.invalidateQueries({ queryKey: ["data-updates", "rocom", "jobs"] });
    }
  }

  function sourceIsInvalid(file: File | string) {
    if (typeof file === "string") return false;
    if (!file.name.toLowerCase().endsWith(".zip") || !file.size) {
      setError("请选择有效的 ZIP 数据包，无需解压。");
      return true;
    }
    if (file.size > 256 * 1024 * 1024) {
      setError("文件超过 256 MiB，请选择较小的数据包。");
      return true;
    }
    return false;
  }

  function choose(file: File | string) {
    if (busy) return;
    switchTab(tabs[0]);
    if (sourceIsInvalid(file)) return;
    setSource(file);
    panel.current?.scrollIntoView?.({ block: "start", behavior: "smooth" });
    void run(() => api.dataPackages.load(file, token), true);
  }

  const registerOnly = !result?.changed && !!result?.version_changes?.length;
  function updateSelection(next: string[], mode = options.season_mode) {
    setSelection(next);
    setOptions({ season_mode: next.includes("season") ? mode : "merge" });
    setResult({ package: info, warnings: [] });
    setError("");
  }

  async function apply() {
    if (!source || !preview || !result || resetBlocked || risks(result).some(([key]) => !options[key])) return;
    const accepted = await confirm(result.reset ? {
      title: "确定清空所有旧数据并重新开始？",
      description: `将先创建并校验个人备份，再删除全部配置、队伍和对局，只安装公共包 ${info?.package_version}。恢复备份会覆盖重置后的新进度。`,
      confirmText: "确认清空并导入",
      danger: true,
    } : {
      title: registerOnly ? "登记所选模块的版本？" : privatePackage ? "恢复整个个人数据库？" : "写入所选公共数据？",
      description: registerOnly ? "当前数据内容一致，仅记录来源包和安装信息，写入前会自动备份。" : privatePackage
        ? "备份之后的战斗、配置、队伍和图片将被替换。系统会先保存当前状态，可从历史中恢复。"
        : "系统会先备份，再按预览新增或覆盖所选资料。个人配置、队伍和对局均保留。",
      confirmText: privatePackage ? "确认整库恢复" : "确认导入",
      danger: privatePackage || !!result.removed_presets?.length,
    });
    if (accepted) void run(() => api.dataPackages.load(source, token, selection, preview, options));
  }

  async function download(item: DataPackageInfo) {
    setError("");
    try {
      const blob = await api.dataPackages.download(item.package_id, token);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = ["RockPVP", item.kind === "public" ? "公共包" : "私密备份", item.package_version].join("_") + ".zip";
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e) {
      setError(errorText(e));
    }
  }

  return <div id="settings-packages" ref={panel} className="scroll-mt-16">
    <Card className="overflow-hidden">
      <CardHeader className="space-y-4 border-b p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <Archive size={19} className="text-primary" />离线数据包
          </CardTitle>
          <Button size="sm" variant="outline" disabled={busy || !status.data} onClick={() => run(() => api.dataPackages.audit(token))}>
            <ShieldCheck size={15} />检查本地完整性
          </Button>
        </div>
        <div className="grid grid-cols-2 gap-y-3 rounded-xl border bg-raised/50 py-3 min-[560px]:grid-cols-4">
          {["elves", "skills", "season", "chains"].map(k => (
            <div key={k} className="space-y-1 px-4 even:border-l min-[560px]:[&:nth-child(3)]:border-l">
              <div className="text-xs text-muted-foreground">{labels[k]}</div>
              <div className="text-xl font-semibold leading-tight tabular-nums">{counts?.[k]?.toLocaleString() ?? "—"}</div>
            </div>
          ))}
        </div>
        {status.data && <PackageVersions status={status.data} />}
      </CardHeader>
      <CardContent className="space-y-4 p-4 text-sm sm:p-5">
        <div className="grid grid-cols-3 gap-1 rounded-xl bg-muted/60 p-1">
          {tabs.map((t, index) => {
            const Icon = tabIcons[index];
            return (
              <Button key={t} variant={t === tab ? "secondary" : "ghost"} size="sm"
                className={`h-auto min-h-9 px-1 py-2 text-xs sm:text-sm ${t === tab ? "border border-primary/30 bg-primary/10 text-primary" : ""}`}
                aria-label={t} aria-pressed={t === tab} disabled={busy} onClick={() => { if (t !== tab) switchTab(t); }}>
                <Icon size={15} className="hidden min-[560px]:block" />
                {t === tabs[2] ? <><span className="min-[460px]:hidden">备份历史</span><span className="hidden min-[460px]:inline">{t}</span></> : t}
              </Button>
            );
          })}
        </div>
        {status.error && <p role="alert" className="text-destructive">{errorText(status.error)} · 请在下方「连接与管理」检查后端和令牌</p>}
        <fieldset className="min-w-0 space-y-3" disabled={busy}>
          {tab === tabs[0] && <>
            <input hidden ref={input} type="file" accept=".zip,application/zip" onChange={e => {
              const file = e.target.files?.[0];
              if (file) choose(file);
              e.target.value = "";
            }} />
            <button type="button" onClick={() => input.current?.click()} onDragOver={e => e.preventDefault()}
              onDrop={e => { e.preventDefault(); if (e.dataTransfer.files[0]) choose(e.dataTransfer.files[0]); }}
              className="flex w-full flex-col items-center gap-2 rounded-xl border border-dashed border-primary/40 bg-primary/5 px-3 py-6 transition-colors hover:border-primary hover:bg-primary/10">
              <span className="rounded-xl bg-primary/10 p-2.5 text-primary"><FileUp size={23} /></span>
              <span className="break-all font-semibold">{source instanceof File ? source.name : "选择或拖入 ZIP 数据包"}</span>
              <span className="text-xs text-muted-foreground">{empty ? "首次使用建议导入完整公共包" : ready ? "可导入整包或单独更新模块" : "支持公共包和个人备份"} · 无需解压，先预览再写入</span>
            </button>
            {source && info && !privatePackage && !result?.committed && !busy && <>
              {fullPackage && <label className={`flex cursor-pointer items-start gap-2 rounded-lg border p-3 ${options.reset ? "border-destructive/60 bg-destructive/5" : ""}`}>
                <input type="checkbox" className="mt-1 accent-destructive" checked={!!options.reset}
                  aria-label="清空并重新开始" onChange={event => {
                    setOptions(event.target.checked ? { season_mode: "merge", reset: true } : { season_mode: "merge" });
                    setSelection(info.modules);
                    setResult({ package: info, warnings: [] });
                    setError("");
                  }} />
                <span>
                  <strong className="text-destructive">清空并重新开始（危险）</strong>
                  <span className="mt-1 block text-xs text-muted-foreground">
                    仅用于从零开始。删除旧图鉴、包外图片和识屏模板、全部个人配置、队伍及对局（含已归档），再安装完整公共包。日常更新请勿勾选。
                  </span>
                </span>
              </label>}
              {options.reset ? <p className="text-sm">
                将先校验重置前个人备份，备份失败会停止。保留备份历史、识屏校准和程序设置。当前标签页的备战草稿会清除，不在备份内。
              </p> : <>
              <p className="text-muted-foreground">确认导入后自动覆盖所选模块中相同 ID 的公共资料和同路径图片，无需清空旧库。</p>
              <ModulePicker names={names} selected={keys} change={updateSelection} />
              {keys.includes("season") && <div className="space-y-2 rounded-lg border p-3">
                <div className="flex flex-wrap items-center gap-3">
                  <strong>赛季预设</strong>
                  {(["merge", "replace"] as const).map(mode => <label className="flex cursor-pointer items-center gap-1.5" key={mode}>
                    <input type="radio" className="accent-primary" name="season-mode" checked={options.season_mode === mode}
                      onChange={() => updateSelection(keys, mode)} />{mode === "merge" ? "增量合并" : "完整替换"}
                  </label>)}
                </div>
                {options.season_mode === "replace"
                  ? <p className="text-warning">包中未收录的精灵会清空热门技能、性格、血脉和天分。个人配置不受影响。</p>
                  : <p className="text-xs text-muted-foreground">更新包内精灵的培养预设，保留其余精灵的旧预设。</p>}
              </div>}
              </>}
            </>}
            {source && !busy && !preview && !result?.committed &&
              <Button disabled={!keys.length} onClick={() => run(() => api.dataPackages.load(source, token, selection, undefined, options))}>
                {options.reset ? "预览清空范围" : "重新预览"}
              </Button>}
            {source && !info && error && !busy && <div className="space-y-2 rounded-lg border border-destructive/40 p-3">
              <p>若旧库与新版图鉴冲突，可用完整公共包单独预览重置。重置将删除所有个人配置、队伍和对局，预览不会写入。</p>
              <Button variant="outline" onClick={() => run(() =>
                api.dataPackages.load(source, token, undefined, undefined, { reset: true }), false, true)}>
                仅预览清空范围
              </Button>
            </div>}
          </>}
          {tab === tabs[1] && <>
            <p className="text-muted-foreground">只包含公共游戏资料和所选资源。首次分发建议全选，赛季调整可单独导出培养预设。</p>
            <ModulePicker names={modules} selected={keys} change={next => { setSelection(next); setResult(undefined); }} />
            <div className="grid gap-3 sm:grid-cols-2">
              <Input aria-label="数据包版本" maxLength={80} value={version} placeholder="版本号（默认按时间生成）" onChange={e => setVersion(e.target.value)} />
              <Input aria-label="赛季" maxLength={80} value={season} placeholder="赛季标签（选填）" onChange={e => setSeason(e.target.value)} />
            </div>
            <Button disabled={!keys.length} onClick={() => run(() => api.dataPackages.export({ kind: "public", modules: keys, version, season }, token))}>生成公共包</Button>
          </>}
          {tab === tabs[2] && <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="max-w-xl text-muted-foreground">个人备份含战斗、快照、队伍、配置和本地图片，请勿分享。浏览器识屏校准需单独备份。</p>
              <Button onClick={() => run(() => api.dataPackages.export({ kind: "personal" }, token))}>创建个人备份</Button>
            </div>
            {status.data && <PackageHistory status={status.data} result={busy ? undefined : result} choose={choose} download={download}
              reset={() => { setResult(undefined); setError(""); }}
              clean={(plan, proof) => run(() => api.dataPackages.cleanup(plan, token, proof))} />}
          </>}
        </fieldset>
        {progress && <div role="status" className="space-y-2">
          <div className="flex justify-between"><span>{progress.text}</span><b>{progress.value}%</b></div>
          <progress aria-label="数据包任务进度" className="h-2 w-full accent-primary" value={progress.value} max={100} />
        </div>}
        {error && <p className="break-words text-destructive" role="alert">{error}</p>}
        {result && !busy && (!result.cleanup_items || !!result.warnings.length) && <div className="space-y-3 rounded-xl border bg-raised/40 p-4" aria-live="polite">
          {info && <div className="flex flex-wrap items-center justify-between gap-2">
            <strong className="break-all">{kindNames[info.kind]} · {info.package_version} {info.season_id}</strong>
            {tab !== tabs[0] && info.size && <Button variant="outline" size="sm" onClick={() => download(info)}>
              <Download size={14} />下载{privatePackage ? "私密备份" : "公共包"} · {prettySize(info.size)}
            </Button>}
          </div>}
          {result.image_count !== undefined && <strong>已检查数据库引用和 {result.image_count} 张图片</strong>}
          <PackageIssues result={result} />
          {result.diff && <>
            {result.reset ? <div className="space-y-2 rounded-lg border border-destructive/40 p-3">
              <strong className="text-destructive">
                {result.committed ? "已清空" : "仅预览 · 将清空"} {result.diff.player_elf_build?.removed ?? 0} 个配置、
                {result.diff.team_preset?.removed ?? 0} 支队伍、{result.diff.battle?.removed ?? 0} 场对局
              </strong>
              <p>新包包含 {info?.counts.elves ?? "—"} 只精灵、{info?.counts.skills ?? "—"} 招技能、{info?.counts.effects ?? "—"} 条状态定义。</p>
              {result.committed ? <>
                <p>已安装完整公共包。可在「个人备份与历史」中选择「重置前备份」恢复，该备份不会自动清理。</p>
                {result.backup_id && <Button variant="outline" size="sm"
                  onClick={() => choose(result.backup_id!)}>预览恢复重置前备份</Button>}
              </> : <p>数据库的移除列包含所有旧记录，新增列是重建后的条数。图片只列实际变化。</p>}
            </div> : <p className={privatePackage ? "font-medium text-warning" : "text-muted-foreground"}>
              {privatePackage ? "整库恢复会替换个人记录和图片。" : "公共包保留个人配置、队伍和对局，不自动归档。"}
              {result.committed ? "已写入，回滚点已保存到本机历史。" : registerOnly ? "数据内容一致，可登记来源版本。" : result.changed ? "当前仅预览，尚未写入。" : "与本机一致，无需写入。"}
            </p>}
            <Changes diff={result.diff} showSummary={info?.kind === "public" && !result.reset} />
            <PackageDetails result={result} modules={modules} options={options} setOptions={setOptions} />
          </>}
          {!!result.warnings.length && <ul className="space-y-1 text-xs text-muted-foreground">{result.warnings.map(w => <li key={w}>{w}</li>)}</ul>}
          {preview && result.reset && <label className="block space-y-2">
            <span>确认删除全部旧记录，请输入「<strong>{resetPhrase}</strong>」</span>
            <Input aria-label="重置确认文字" autoComplete="off" value={options.reset_confirmation ?? ""}
              onChange={event => setOptions({ ...options, reset_confirmation: event.target.value })} />
          </label>}
          {preview && (result.changed || registerOnly) && <Button variant={privatePackage || result.reset ? "destructive" : "default"}
            disabled={resetBlocked || risks(result).some(([key]) => !options[key])} onClick={apply}>
            {result.reset ? "备份并清空旧数据" : registerOnly ? "登记模块版本" : privatePackage ? "恢复个人备份" : "导入所选数据"}
          </Button>}
        </div>}
        <p className="text-xs text-muted-foreground">数据来源 · BWIKI NRC、BWIKI rocom、Candymo<span className="mt-1 block sm:ml-3 sm:mt-0 sm:inline">仅导入可信的 ZIP，最大 256 MiB。</span></p>
      </CardContent>
    </Card>
  </div>;
}
