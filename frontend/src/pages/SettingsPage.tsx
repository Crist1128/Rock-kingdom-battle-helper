import { lazy, Suspense, useId, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, HardDrive, Monitor, Plug, RefreshCw, Trash2, Wrench, type LucideIcon } from "lucide-react";
import { StorageSettings } from "@/components/settings/StorageSettings";
import { DataPackagePanel } from "@/components/DataPackagePanel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { API_BASE_URL, api } from "@/lib/api";
import { cn } from "@/lib/utils";

const CaptureSettings = lazy(() => import("@/components/settings/CaptureSettings"));
const ArchiveSettings = lazy(() => import("@/components/settings/ArchiveSettings"));
const MaintenanceTools = lazy(() => import("@/components/settings/MaintenanceTools"));

type Section = "storage" | "connection" | "capture" | "archive";
const sections: { id: Section; icon: LucideIcon; title: string; description: string }[] = [
  { id: "storage", icon: HardDrive, title: "数据存储", description: "本机数据位置、磁盘占用与数据库健康检查" },
  { id: "connection", icon: Plug, title: "连接与管理", description: "后端地址、连接检测和管理令牌" },
  { id: "capture", icon: Monitor, title: "桌面读取", description: "检查游戏窗口和实时截屏预览" },
  { id: "archive", icon: Trash2, title: "归档清理", description: "预览并永久删除已归档的战斗" },
];

function ConnectionSettings({ token, save, refresh, checking }: {
  token: string;
  save: (token: string) => void;
  refresh: () => void;
  checking: boolean;
}) {
  const [draft, setDraft] = useState(token);
  const [debug, setDebug] = useState(false);
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="break-all text-muted-foreground">后端地址 <code className="ml-2 text-foreground">{API_BASE_URL}</code></span>
        <Button size="sm" variant="outline" disabled={checking} onClick={refresh}>
          <RefreshCw size={14} className={checking ? "animate-spin" : ""} />重新检测
        </Button>
      </div>
      <form className="flex items-end gap-2" onSubmit={event => {
        event.preventDefault();
        save(draft.trim());
        setDraft(draft.trim());
        setDebug(false);
      }}>
        <label className="min-w-0 flex-1 space-y-2">
          <span className="font-medium">管理令牌</span>
          <Input type="password" autoComplete="off" value={draft}
            placeholder="后端未启用令牌时留空" onChange={e => setDraft(e.target.value)} />
        </label>
        <Button type="submit" disabled={draft === token}>保存</Button>
      </form>
      <p className="text-xs text-muted-foreground">令牌保存在当前浏览器，清空后保存即可移除。</p>
      {local && (
        <div className="space-y-3 border-t pt-3">
          <Button size="sm" variant="ghost" className="px-1" aria-expanded={debug}
            onClick={() => setDebug(!debug)}>
            <Wrench size={14} />{debug ? "收起维护工具" : "本机维护工具"}
            <ChevronDown size={14} className={cn("transition-transform", debug && "rotate-180")} />
          </Button>
          {debug && <>
            <p className="rounded-lg border border-warning/30 bg-warning/10 p-3 text-warning">
              仅供本机调试。试运行可能访问远端并保存文件，正式写库前请先创建个人备份。
            </p>
            <Suspense fallback={<p>正在加载维护工具…</p>}>
              <MaintenanceTools adminToken={token} />
            </Suspense>
          </>}
        </div>
      )}
    </div>
  );
}

function SectionRow({ section, open, toggle, children }: {
  section: typeof sections[number];
  open: boolean;
  toggle: () => void;
  children: ReactNode;
}) {
  const id = useId();
  const Icon = section.icon;
  return (
    <div id={section.id}>
      <button type="button" className="flex w-full items-center gap-3 rounded-xl p-4 text-left transition-colors hover:bg-muted/50"
        aria-expanded={open} aria-controls={id} onClick={toggle}>
        <span className={cn("rounded-lg bg-raised p-2", open ? "text-primary" : "text-muted-foreground")}>
          <Icon size={17} />
        </span>
        <span className="flex-1 space-y-1">
          <span className="block text-sm font-semibold">{section.title}</span>
          <span className="block text-xs text-muted-foreground">{section.description}</span>
        </span>
        <ChevronDown size={16} className={cn("text-muted-foreground transition-transform", open && "rotate-180")} />
      </button>
      <div id={id} hidden={!open} className="px-4 pb-4">
        {open && <Suspense fallback={<p className="text-sm text-muted-foreground">正在加载…</p>}>{children}</Suspense>}
      </div>
    </div>
  );
}

export function SettingsPage() {
  const client = useQueryClient();
  const [token, setToken] = useState(() => localStorage.getItem("adminToken") ?? "");
  const [section, setSection] = useState<Section | null>(
    () => window.location.hash === "#storage" ? "storage" : null,
  );
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, retry: false });
  const connected = health.data?.status === "ok" && !health.isError;

  function save(next: string) {
    if (next) localStorage.setItem("adminToken", next);
    else localStorage.removeItem("adminToken");
    setToken(next);
    client.removeQueries({ queryKey: ["data-updates"] });
    client.removeQueries({ queryKey: ["local-storage"] });
  }

  return (
    <div className="mx-auto max-w-5xl space-y-5">
      <div className="flex items-center justify-between gap-3">
        <h1 className="text-2xl font-bold">设置</h1>
        <Badge variant={connected ? "success" : health.isLoading ? "secondary" : "destructive"}>
          <span className="mr-1.5 h-1.5 w-1.5 rounded-full bg-current" />
          {connected ? "后端已连接" : health.isLoading ? "检测连接中" : "后端未连接"}
        </Badge>
      </div>
      <DataPackagePanel token={token} />
      <Card className="divide-y">
        {sections.map(item => (
          <SectionRow key={item.id} section={item} open={section === item.id}
            toggle={() => setSection(section === item.id ? null : item.id)}>
            {item.id === "storage" && <StorageSettings token={token} />}
            {item.id === "connection" && (
              <ConnectionSettings token={token} save={save} refresh={() => void health.refetch()} checking={health.isFetching} />
            )}
            {item.id === "capture" && <CaptureSettings />}
            {item.id === "archive" && <ArchiveSettings adminToken={token} />}
          </SectionRow>
        ))}
      </Card>
    </div>
  );
}
