import type { DataPackageResult, DataPackageStatus, ModuleVersion, PackageImportOptions } from "@/types/api";

const countsFor: Record<string, string[]> = {
  basis: ["natures", "types"], rules: ["effects", "skill_rules"], evolution: ["chains", "stages"],
};

function versionLabel(item: ModuleVersion | null) {
  return item ? [item.package_version, item.season_id].filter(Boolean).join(" · ") : "未登记";
}

export function PackageVersions({ status }: { status: DataPackageStatus }) {
  return <details className="group text-sm">
    <summary className="cursor-pointer font-medium text-primary">
      本机模块版本 <span className="ml-2 text-xs font-normal text-muted-foreground">
        已登记 {Object.keys(status.versions).length} / {Object.keys(status.modules).length}
      </span>
    </summary>
    <div className="mt-2 divide-y">
      {Object.entries(status.modules).map(([key, name]) => {
        const item = status.versions[key];
        const source = status.source_versions[key];
        return <div key={key} className="grid gap-1 py-2 sm:grid-cols-[10rem_1fr]">
          <div>{name} <span className="text-xs text-muted-foreground">
            {(countsFor[key] ?? [key]).map(k => status.counts[k] ?? 0).join(" / ")}
          </span></div>
          <div className="min-w-0 break-all">
            {item ? <>
              <span className="font-medium">{versionLabel(item)}</span>
              <span className="ml-2 text-xs text-muted-foreground">{item.strategy === "replace" ? "替换" : "合并"} · {new Date(item.installed_at).toLocaleString()} 安装</span>
              <div className="text-xs text-muted-foreground">来源包 {item.package_id} · {new Date(item.created_at).toLocaleString()} 制作</div>
            </> : <span className="text-muted-foreground">未登记</span>}
            {source && <div className="text-xs text-muted-foreground">数据来源版本 · {source}</div>}
          </div>
        </div>;
      })}
    </div>
    <p className="text-xs text-muted-foreground">版本取自最近安装的公共包。合并会保留包外记录，旧库未登记时仅列出可核实的来源。</p>
  </details>;
}

export function PackageIssues({ result }: { result: DataPackageResult }) {
  const groups = Object.entries(result.issues ?? {});
  if (!groups.length) return result.image_count !== undefined
    ? <p className="text-success">未发现数据库引用或图片完整性问题。</p> : null;
  return <div className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3">
    <strong className="text-warning">{result.diff && !result.committed ? "导入后预计仍有以下问题" : "完整性检查发现问题"}</strong>
    {groups.map(([name, items]) => <details key={name}>
      <summary className="cursor-pointer">{name} · {items.length} 项</summary>
      <p className="mt-1 max-h-36 overflow-auto break-all text-muted-foreground">{items.join("、")}</p>
    </details>)}
    <p className="text-xs text-muted-foreground">缺图或损坏时，可从可信公共包单独导入图片资源或识屏模板，再检查一次。</p>
  </div>;
}

type Risk = Exclude<keyof PackageImportOptions, "season_mode" | "reset" | "reset_confirmation">;
export function risks(result: DataPackageResult): [Risk, string][] {
  const items: [Risk, string][] = [];
  if (result.active_battles?.length) items.push(["acknowledge_battles", result.reset
    ? "我确认清空上述未结束的对局及全部历史记录" : result.package?.kind === "public"
    ? "我知道现有对局后续计算会使用更新后的数据" : "我知道整库恢复将覆盖当前对局进度"]);
  if (result.version_changes?.some(v => v.older)) items.push(["acknowledge_downgrade", "我确认使用较旧的版本、赛季或更早制作的数据包"]);
  if (result.removed_presets?.length) items.push(["acknowledge_removal", "我确认清空名单中精灵的培养预设"]);
  return items;
}

export function PackageDetails({ result, modules, options, setOptions }: {
  result: DataPackageResult; modules: Record<string, string>;
  options: PackageImportOptions; setOptions: (options: PackageImportOptions) => void;
}) {
  const checks = risks(result);
  return <>
    {!!result.version_changes?.length && <details open={result.version_changes.some(v => v.older)}>
      <summary className="cursor-pointer font-medium">模块版本变化 · {result.version_changes.length}</summary>
      <div className="mt-2 divide-y">
        {result.version_changes.map(v => <div className="flex flex-wrap justify-between gap-x-2 py-1" key={v.module}>
          <span>{modules[v.module] ?? v.module}</span>
          <span className={v.older ? "break-all text-warning" : "break-all text-muted-foreground"}>
            {v.older && "可能降级 · "}{versionLabel(v.before)} → {versionLabel(v.after)}
            {v.after && v.before && versionLabel(v.after) === versionLabel(v.before) &&
              <span className="block text-xs">{v.before.package_id.slice(0, 8)} → {v.after.package_id.slice(0, 8)} · {v.after.strategy === "replace" ? "替换" : "合并"}</span>}
          </span>
        </div>)}
      </div>
    </details>}
    {!!result.details?.length && <details>
      <summary className="cursor-pointer font-medium">变更明细 · {result.details.length}{result.details.length === 200 && "（最多显示 200 项）"}</summary>
      <div className="mt-2 max-h-64 divide-y overflow-auto">
        {result.details.map((row, i) => <div key={i} className="grid gap-1 break-all py-2 sm:grid-cols-[1fr_2fr]">
          <span>{row.name} · {row.field}</span>
          <span><span className="text-muted-foreground">{row.before}</span> → <span className="text-primary">{row.after}</span></span>
        </div>)}
      </div>
    </details>}
    {!!result.removed_presets?.length && <div className="space-y-1">
      <strong className="text-warning">{result.committed ? "已清空" : "将清空"} {result.removed_presets.length} 只精灵的培养预设</strong>
      <div className="max-h-40 overflow-auto break-all">{result.removed_presets.map(r => r.elf_name).join("、")}</div>
    </div>}
    {!result.committed && !!result.active_battles?.length && <div className="space-y-1">
      <strong className="text-warning">{result.reset ? "将删除" : "影响"} {result.active_battles.length} 场未结束的对局 · 建议先结束战斗</strong>
      <ul className="max-h-32 overflow-auto">{result.active_battles.map(b => <li className="break-all" key={b.battle_id}>
        {b.battle_name || b.battle_id} · {b.phase === "preparation" ? "准备中" : "第 " + b.turn_number + " 回合"}
      </li>)}</ul>
    </div>}
    {!result.committed && checks.length > 0 && <div className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3">
      {checks.map(([key, text]) => <label key={key} className="flex cursor-pointer items-start gap-2">
        <input type="checkbox" className="mt-1 accent-primary" checked={!!options[key]}
          onChange={event => setOptions({ ...options, [key]: event.target.checked })} />{text}
      </label>)}
    </div>}
  </>;
}
