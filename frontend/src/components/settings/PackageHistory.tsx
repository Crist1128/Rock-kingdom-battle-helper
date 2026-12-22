import { useState } from "react";
import { HardDrive } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useConfirm } from "@/components/ui/confirm";
import type { ArchiveCleanup, DataPackageInfo, DataPackageResult, DataPackageStatus, PackageKind } from "@/types/api";

export const kindNames = { public: "公共包", personal: "个人备份", auto: "自动备份" };
export function prettySize(bytes: number) {
  if (bytes < 1024) return bytes + " B";
  const index = Math.min(Math.floor(Math.log2(bytes) / 10), 3);
  return (bytes / 1024 ** index).toFixed(1) + " " + ["B", "KiB", "MiB", "GiB"][index];
}

export function PackageHistory({ status, choose, download, clean, result, reset }: {
  status: DataPackageStatus; choose: (id: string) => void; download: (item: DataPackageInfo) => void;
  clean: (plan: ArchiveCleanup, previewToken?: string) => Promise<void>;
  result?: DataPackageResult; reset: () => void;
}) {
  const { storage, history, modules } = status;
  const confirm = useConfirm();
  const [filter, setFilter] = useState<PackageKind | "all">("all");
  const [selected, setSelected] = useState<string[]>([]);
  const [keep, setKeep] = useState(String(storage.auto_keep ?? 5));
  const [plan, setPlan] = useState<ArchiveCleanup>();
  const valid = Number.isInteger(+keep) && +keep >= 1 && +keep <= 999;
  const records = history.filter(item => filter === "all" || item.kind === filter);
  const items = result?.cleanup_items ?? [];
  const action = result?.save_policy
    ? result.keep == null ? "关闭自动清理" : "以后仅保留最近 " + result.keep + " 个自动备份"
    : "仅清理本次所列归档";
  function clear() {
    setPlan(undefined);
    if (result?.cleanup_items) reset();
  }
  function preview(next: ArchiveCleanup) {
    setPlan(next);
    void clean(next);
  }
  async function apply() {
    if (!plan || !result?.cleanup_token) return;
    if (!await confirm({
      title: items.length ? "永久删除 " + items.length + " 个归档？" : "更改自动清理设置？",
      description: action + "。删除后无法恢复归档文件，不影响当前数据库。", danger: !!items.length,
      confirmText: items.length ? "确认永久删除" : "确认保存设置",
    })) return;
    setSelected([]);
    await clean(plan, result.cleanup_token);
  }

  return <div className="space-y-3">
    <div className="space-y-3 rounded-xl border bg-raised/40 p-3">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h3 className="flex items-center gap-2 font-semibold"><HardDrive size={16} />归档占用 {prettySize(storage.total_bytes)}</h3>
        <span className="text-xs text-muted-foreground">磁盘可用 {prettySize(storage.free_bytes)}</span>
      </div>
      <div className="grid grid-cols-3 divide-x">
        {(["auto", "personal", "public"] as const).map(key => <div key={key} className="pl-3 first:pl-0">
          <div className="text-xs text-muted-foreground">{kindNames[key]}</div>
          <strong className="tabular-nums">{prettySize(storage.by_kind[key])}</strong>
        </div>)}
      </div>
      {storage.unmanaged_bytes > 0 && <p className="text-warning">另有 {prettySize(storage.unmanaged_bytes)} 无法识别，已跳过。</p>}
      <details className="border-t pt-2">
        <summary className="cursor-pointer text-primary">自动备份保留设置 · {storage.auto_keep ? "最近 " + storage.auto_keep + " 个" : "不限数量"}</summary>
        <div className="mt-3 space-y-2">
          <p className="text-xs text-muted-foreground">只处理自动备份。开启后，确认时先清理一次，以后每次成功导入或恢复后再清理。最新回滚点始终保留。</p>
          <label className="flex items-center gap-2">保留最近
            <Input aria-label="保留自动备份数量" className="h-8 w-20" type="number" min={1} max={999}
              value={keep} onChange={e => { clear(); setKeep(e.target.value); }} /> 个
          </label>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={!valid} onClick={() => preview({ keep: +keep })}>预览一次性清理</Button>
            <Button size="sm" disabled={!valid} onClick={() => preview({ keep: +keep, save_policy: true })}>预览并设置自动清理</Button>
            {storage.auto_keep && <Button size="sm" variant="ghost" onClick={() => preview({ keep: null, save_policy: true })}>关闭自动清理</Button>}
          </div>
        </div>
      </details>
    </div>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex flex-wrap gap-1">
        {(["all", "auto", "personal", "public"] as const).map(k => <Button key={k} size="sm"
          className="px-2" variant={filter === k ? "secondary" : "ghost"} aria-pressed={filter === k}
          onClick={() => { setSelected([]); clear(); setFilter(k); }}>
          {k === "all" ? "全部 " + history.length : kindNames[k]}
        </Button>)}
      </div>
      <Button size="sm" variant="outline" disabled={!selected.length} onClick={() => preview({ ids: selected })}>
        预览删除{selected.length ? " (" + selected.length + ")" : ""}
      </Button>
    </div>
    {result?.cleanup_token && plan && <div className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3" role="status">
      <strong>{action}</strong>
      <p>将删除 {items.length} 个归档，预计释放 {prettySize(result.cleanup_bytes ?? 0)}</p>
      <ul className="max-h-40 overflow-auto text-xs leading-6">{items.map(item => <li key={item.package_id} className="break-all">
        {kindNames[item.kind]} · {item.package_version} · {new Date(item.created_at).toLocaleString()} · {prettySize(item.size)}
      </li>)}</ul>
      <div className="flex gap-2">
        {(items.length > 0 || result.save_policy) && <Button size="sm" variant={items.length ? "destructive" : "default"} onClick={apply}>
          {items.length ? "执行清理" : "保存设置"}
        </Button>}
        <Button variant="ghost" size="sm" onClick={clear}>取消预览</Button>
      </div>
    </div>}
    {result?.cleaned !== undefined && <div className="text-success" role="status">已清理 {result.cleaned} 个归档{result.save_policy && " · 已保存保留设置"}</div>}
    <div className="max-h-80 divide-y overflow-auto">
      {!records.length && <p className="text-muted-foreground">{history.length ? "此类暂无归档。" : "还没有归档。首次写入前将自动创建备份。"}</p>}
      {records.map(item => {
        const id = item.package_id;
        const locked = id === storage.protected_id;
        return <div key={id} className="flex flex-wrap items-center justify-between gap-2 py-3">
          <label className="flex min-w-0 flex-1 basis-56 items-center gap-3">
            <input type="checkbox" className="accent-primary" disabled={locked} checked={selected.includes(id)}
              aria-label={"选择" + kindNames[item.kind] + " " + item.package_version}
              onChange={e => { clear(); setSelected(e.target.checked ? [...selected, id] : selected.filter(k => k !== id)); }} />
            <span className="min-w-0">
              <span className="break-all font-semibold">{kindNames[item.kind]} · {item.package_version} {item.season_id}</span>
              {locked && <span className="ml-2 inline-block whitespace-nowrap text-xs text-primary">最新回滚点</span>}
              <span className="block text-xs text-muted-foreground">{new Date(item.created_at).toLocaleString()} · {prettySize(item.size)} · {item.kind === "public" ? item.modules.map(k => modules[k]).join("、") : "私密 · 整库恢复"}</span>
            </span>
          </label>
          <div className="ml-auto flex gap-1">
            <Button size="sm" variant="ghost" onClick={() => download(item)}>下载</Button>
            <Button size="sm" variant="outline" onClick={() => choose(id)}>{item.kind === "public" ? "预览导入" : "预览恢复"}</Button>
          </div>
        </div>;
      })}
    </div>
  </div>;
}
