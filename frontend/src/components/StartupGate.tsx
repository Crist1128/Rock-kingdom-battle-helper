import { useCallback, useEffect, useState, type ReactNode } from "react";
import { AlertTriangle, Database, RefreshCw, Server, ShieldCheck } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { StartupStatus } from "@/types/api";
import { Button } from "./ui/button";

const connecting: StartupStatus = { status: "connecting" };
const mib = (bytes: number) => (bytes / 1024 ** 2).toFixed(1);

function MigrationNotice() {
  const [dismissed, setDismissed] = useState(() => localStorage.getItem("legacy-cleanup-seen") === "1");
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const dismiss = useCallback(() => {
    localStorage.setItem("legacy-cleanup-seen", "1");
    setDismissed(true);
  }, []);

  useEffect(() => {
    if (dismissed || hovered || focused) return;
    const timer = window.setTimeout(dismiss, 8000);
    return () => window.clearTimeout(timer);
  }, [dismissed, hovered, focused, dismiss]);

  if (dismissed) return null;
  return (
    <aside role="status" onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
      className="fixed bottom-5 right-5 z-50 max-w-[min(24rem,90vw)] rounded-xl border bg-card p-4 text-sm shadow-lg">
      <strong>迁移完成，旧版资料已保留</strong>
      <p className="mt-1 text-xs leading-5 text-muted-foreground">确认配置、队伍和对局正常后，可在「设置 → 数据存储」检查重复文件。</p>
      <div className="mt-3 flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={dismiss}>知道了</Button>
        <a href="/settings#storage" onClick={dismiss}
          className="rounded-lg bg-primary px-3 py-2 text-xs font-medium text-primary-foreground">查看旧数据</a>
      </div>
    </aside>
  );
}

/** 原地址保持不变。确认数据库可用后才挂载路由、查询和战斗轮询。 */
export function StartupGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<StartupStatus>(connecting);
  const [message, setMessage] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [retrying, setRetrying] = useState(false);

  useEffect(() => {
    let disposed = false;
    let timer: number | undefined;
    let pending: AbortController | undefined;
    let offlineSince = Date.now();

    async function poll() {
      pending = new AbortController();
      const timeout = window.setTimeout(() => pending?.abort(), 4000);
      let next = connecting;
      try {
        next = await api.startup(pending.signal);
      } catch (error) {
        if (disposed) return;
        if (error instanceof ApiError && error.status === 404) {
          setMessage("当前后端缺少启动状态接口，请更新后端并重新启动。");
          return;
        }
      } finally {
        window.clearTimeout(timeout);
      }
      if (disposed) return;
      setState(next);
      if (next.status === "ready" || next.status === "failed") return;
      const offline = next.status === "connecting";
      if (!offline) offlineSince = Date.now();
      const delayed = offline && Date.now() - offlineSince > 15000;
      setMessage(delayed ? "还没有连接到后端。请确认后端已启动，页面会继续尝试连接。" : "");
      timer = window.setTimeout(poll, delayed ? 3000 : 600);
    }
    void poll();
    return () => {
      disposed = true;
      pending?.abort();
      window.clearTimeout(timer);
    };
  }, [attempt]);

  async function retry() {
    setRetrying(true);
    setMessage("");
    try {
      if (state.status === "failed") {
        await api.retryStartup(localStorage.getItem("adminToken") ?? "");
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        setMessage("仅允许本机重试。若已配置管理令牌，请确认令牌有效或直接重启后端。");
        return;
      }
      // 后端已被手动重启或其他标签页先重试时，重新读取当前状态。
    } finally {
      setRetrying(false);
    }
    setState(connecting);
    setAttempt(value => value + 1);
  }

  if (state.status === "ready") {
    const local = ["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname);
    return <>
      {local && state.legacy_available && <MigrationNotice />}
      {children}
    </>;
  }
  const failed = state.status === "failed";
  const waiting = state.status === "connecting";
  const copying = !waiting && state.total_bytes > 0;
  const Icon = failed ? AlertTriangle : waiting ? Server : Database;
  return (
    <main className="grid min-h-dvh place-items-center bg-background px-5 py-10">
      <section className="w-full max-w-md space-y-6" aria-labelledby="startup-title">
        <div className="flex items-center gap-3">
          <span className="grid h-10 w-10 place-items-center rounded-xl bg-gradient-to-br from-primary to-indigo-500 text-lg font-bold text-primary-foreground">R</span>
          <div>
            <div className="font-semibold tracking-wide">Rock PVP Helper</div>
            <p className="text-xs text-muted-foreground">洛克王国战斗推算</p>
          </div>
        </div>
        <div className="space-y-5 rounded-2xl border bg-card p-6 shadow-sm">
          <div className="flex items-center gap-3">
            <Icon aria-hidden className={cn("h-5 w-5 shrink-0", failed ? "text-destructive" : "text-primary")} />
            <h1 id="startup-title" className="flex-1 text-lg font-semibold" aria-live="polite">
              {failed ? "启动未完成" : waiting ? "正在连接本地服务" : state.stage}
            </h1>
            {!waiting && <span className="font-mono text-lg font-semibold tabular-nums">{state.percent}%</span>}
          </div>
          <div role="progressbar" aria-label="启动进度" aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={waiting ? undefined : state.percent} className="h-2 overflow-hidden rounded-full bg-muted">
            <div className={cn("h-full rounded-full", failed ? "bg-destructive" : "bg-primary",
              waiting ? "startup-wait w-1/3" : "motion-safe:transition-[width] motion-safe:duration-500")}
              style={waiting ? undefined : { width: state.percent + "%" }} />
          </div>
          {failed ? (
            <div className="space-y-2 text-sm" role="alert">
              <p className="font-medium">停在「{state.stage}」</p>
              <p className="leading-6 text-muted-foreground">{state.error}</p>
            </div>
          ) : copying ? (
            <div className="space-y-2 text-sm">
              <p className="font-mono tabular-nums">{mib(state.copied_bytes)} / {mib(state.total_bytes)} MiB</p>
              <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <ShieldCheck size={15} className="text-success" />旧版资料会保留，复制期间请勿关闭后端。
              </p>
            </div>
          ) : <p className="text-sm leading-6 text-muted-foreground">
            {message || (waiting ? "服务就绪后会自动进入助手。" : "首次升级可能需要一些时间，请保持后端运行。")}
          </p>}
          {failed && message && <p className="text-sm text-warning">{message}</p>}
          {(failed || message) && <Button className="w-full" disabled={retrying} onClick={retry}>
            <RefreshCw size={16} />{failed ? "重新尝试启动" : "重新连接"}
          </Button>}
        </div>
      </section>
    </main>
  );
}
