import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Trash2, ScanSearch } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { api } from "@/lib/api";
import type { LegacyGroup } from "@/types/api";
import { ErrorBox, formatBytes } from "./shared";

const names: Record<LegacyGroup, string> = {
  database: "旧数据库及日志", rocom: "旧图鉴与识别资源",
  packages: "旧数据包与归档", capture_agent: "旧截图资料",
};

function FileList({ files }: { files: string[] }) {
  const [limit, setLimit] = useState(60);
  return <details className="mt-1 pl-6 text-xs">
    <summary className="cursor-pointer text-primary">查看 {files.length} 个文件</summary>
    <div className="mt-2 max-h-48 overflow-auto rounded-md bg-background p-2">
      {files.slice(0, limit).map(name => <p key={name} className="break-all font-mono leading-5">{name}</p>)}
      {files.length > limit && <Button variant="ghost" size="sm" onClick={() => setLimit(n => n + 100)}>显示更多</Button>}
    </div>
  </details>;
}

export function LegacyCleanup({ token, refresh }: { token: string; refresh: () => void }) {
  const confirm = useConfirm();
  const [selected, setSelected] = useState<LegacyGroup[]>([]);
  const scan = useMutation({ mutationFn: () => api.dataPackages.legacy(token) });
  const recycle = useMutation({
    mutationFn: (plan: { groups: LegacyGroup[]; preview_token: string }) => api.dataPackages.legacy(token, plan),
    onSettled: () => { setSelected([]); scan.reset(); refresh(); },
  });
  const preview = scan.data;
  const chosen = preview?.groups.filter(item => selected.includes(item.group)) ?? [];
  const total = chosen.reduce((sum, item) => sum + item.size, 0);
  const count = chosen.reduce((sum, item) => sum + item.files.length, 0);
  const busy = scan.isPending || recycle.isPending;

  async function apply() {
    if (!preview?.preview_token || !count || busy) return;
    if (await confirm({
      title: "将 " + count + " 个旧文件移入回收站？",
      description: [chosen.map(item => names[item.group]).join("、") + "，共 " + formatBytes(total),
        preview.directory, "请确认新版资料完整且已关闭旧版。旧版程序将无法直接使用这些文件。当前用户库和迁移备份会保留。"].join("\n"),
      confirmText: "确认移入回收站", danger: true,
    })) recycle.mutate({ groups: selected, preview_token: preview.preview_token });
  }

  return <section className="space-y-3 rounded-xl border bg-raised/30 p-4" aria-label="旧版数据清理">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">旧版数据清理</h3>
      <Button size="sm" variant="outline" disabled={busy} onClick={() => {
        setSelected([]); recycle.reset(); scan.mutate();
      }}>
        <ScanSearch size={15} />{scan.isPending ? "正在比对…" : preview ? "重新扫描" : "预览清理"}
      </Button>
    </div>
    <p className="text-xs leading-5 text-muted-foreground">
      请先确认新版配置和对局正常，关闭旧版程序。预览只核对旧库与迁移快照、旧文件与当前副本。当前数据、升级备份、规则目录及未匹配的文件会保留。
    </p>
    {busy && <p role="status" className="text-xs text-primary">{scan.isPending
      ? "正在逐项核对内容，大型图鉴可能需要一些时间。"
      : "正在再次核对并移入回收站，请勿关闭程序。"}</p>}
    {scan.error && <ErrorBox text={scan.error.message} />}
    {recycle.error && <ErrorBox text={recycle.error.message} />}
    {recycle.data?.recycled && <p role="status" className="break-all text-xs leading-5 text-success">
      已移入 Windows 回收站「{recycle.data.recycled}」。清空该项后才能释放空间。若要找回，可还原该文件夹，再核对其中的原始相对路径。
    </p>}
    {preview && <>
      <p className="break-all text-xs">旧版目录　<code>{preview.directory}</code></p>
      {!preview.groups.some(item => item.files.length > 0) && <p role="status">未找到可安全清理的旧文件。</p>}
      {preview.groups.map(({ group, files, size, skipped, reason }) => (
        <div key={group} className="border-t pt-3">
          <label className="flex items-center gap-2">
            <input type="checkbox" aria-label={names[group]} checked={selected.includes(group)}
              disabled={!files.length || busy} onChange={event => setSelected(event.target.checked
                ? [...selected, group] : selected.filter(key => key !== group))} />
            <span className="flex-1">{names[group]}</span>
            <span className="font-mono text-xs">{formatBytes(size)}</span>
          </label>
          {skipped > 0 && <p className="mt-1 pl-6 text-xs text-warning">{reason || "保留 " + skipped + " 项，内容有变化、缺少副本或无法安全读取。"}</p>}
          {!!files.length && <FileList files={files} />}
        </div>
      ))}
      {!!count && <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3">
        <span className="text-xs">已选 {count} 个文件 · 清空回收项后预计释放 {formatBytes(total)}</span>
        <Button variant="destructive" size="sm" disabled={busy} onClick={apply}><Trash2 size={15} />移入回收站</Button>
      </div>}
    </>}
  </section>;
}
