import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { CaptureAgentStatusOut } from "@/types/api";
import { api } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  CAPTURE_ROI_BASE_SIZE,
  CAPTURE_ROI_KIND_CLASS,
  CAPTURE_ROI_TEMPLATES,
} from "@/lib/captureRoiTemplates";
import { ErrorBox, InfoMini, getApiErrorText, toNumber, formatBytes } from "./shared";

export default function CaptureSettings() {
  const captureAgentStatus = useQuery({
    queryKey: ["recognition", "capture-agent", "status"],
    queryFn: api.recognition.captureAgentStatus,
  });
  const [captureStreamBaseUrl, setCaptureStreamBaseUrl] = useState(
    () => localStorage.getItem("captureStreamBaseUrl") ?? "http://127.0.0.1:17631",
  );
  const [captureStreamEnabled, setCaptureStreamEnabled] = useState(
    () => localStorage.getItem("captureStreamEnabled") !== "false",
  );
  const [captureStreamRefreshMs, setCaptureStreamRefreshMs] = useState(
    () => localStorage.getItem("captureStreamRefreshMs") ?? "250",
  );
  const [captureStreamStatus, setCaptureStreamStatus] = useState<Record<string, unknown> | null>(
    null,
  );
  const [captureStreamError, setCaptureStreamError] = useState<string | null>(null);
  const [captureStreamFrameUrl, setCaptureStreamFrameUrl] = useState<string | null>(null);
  const [captureStreamFrameUpdatedAt, setCaptureStreamFrameUpdatedAt] = useState<number | null>(
    null,
  );
  const [captureStreamFrameLoadedId, setCaptureStreamFrameLoadedId] = useState<number | null>(null);
  const [captureRoiTemplateKey, setCaptureRoiTemplateKey] = useState("priority-live");
  const captureStreamStatusFrameId = recordNumber(captureStreamStatus, "frame_id");
  const captureRoiTemplate = useMemo(
    () => CAPTURE_ROI_TEMPLATES.find((template) => template.key === captureRoiTemplateKey) ?? CAPTURE_ROI_TEMPLATES[0],
    [captureRoiTemplateKey],
  );

  useEffect(() => {
    localStorage.setItem("captureStreamBaseUrl", captureStreamBaseUrl);
  }, [captureStreamBaseUrl]);

  useEffect(() => {
    localStorage.setItem("captureStreamEnabled", String(captureStreamEnabled));
  }, [captureStreamEnabled]);

  useEffect(() => {
    localStorage.setItem("captureStreamRefreshMs", captureStreamRefreshMs);
  }, [captureStreamRefreshMs]);

  useEffect(() => {
    if (!captureStreamEnabled) return undefined;
    const refreshMs = Math.min(2000, Math.max(100, toNumber(captureStreamRefreshMs, 250)));
    let cancelled = false;

    const refreshStreamStatus = async () => {
      try {
        const response = await fetch(`${normalizeAgentBaseUrl(captureStreamBaseUrl)}/status.json`, {
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = (await response.json()) as unknown;
        if (!cancelled && isPlainRecord(payload)) {
          setCaptureStreamStatus(payload);
          setCaptureStreamError(null);
        }
      } catch (error) {
        if (!cancelled) {
          setCaptureStreamStatus(null);
          setCaptureStreamFrameLoadedId(null);
          setCaptureStreamFrameUpdatedAt(null);
          setCaptureStreamFrameUrl(null);
          setCaptureStreamError(error instanceof Error ? error.message : String(error));
        }
      }
    };

    refreshStreamStatus();
    const timer = window.setInterval(refreshStreamStatus, refreshMs);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [captureStreamBaseUrl, captureStreamEnabled, captureStreamRefreshMs]);

  useEffect(() => {
    if (!captureStreamEnabled) {
      setCaptureStreamFrameUpdatedAt(null);
      setCaptureStreamFrameLoadedId(null);
      setCaptureStreamFrameUrl(null);
      return undefined;
    }
    if (captureStreamStatusFrameId === null) return undefined;
    let cancelled = false;

    const refreshFrame = async () => {
      try {
        const response = await fetch(
          `${normalizeAgentBaseUrl(captureStreamBaseUrl)}/frame.bmp?frame_id=${captureStreamStatusFrameId}&t=${Date.now()}`,
          { cache: "no-store" },
        );
        if (!response.ok) throw new Error(`frame HTTP ${response.status}`);
        const blob = await response.blob();
        if (cancelled) return;
        const nextObjectUrl = URL.createObjectURL(blob);
        setCaptureStreamFrameUrl(nextObjectUrl);
        setCaptureStreamFrameLoadedId(captureStreamStatusFrameId);
        setCaptureStreamFrameUpdatedAt(Date.now());
      } catch (error) {
        if (!cancelled) {
          setCaptureStreamError(error instanceof Error ? error.message : String(error));
        }
      }
    };

    refreshFrame();
    return () => {
      cancelled = true;
    };
  }, [captureStreamBaseUrl, captureStreamEnabled, captureStreamStatusFrameId]);

  const captureAgentStatusError = getApiErrorText(captureAgentStatus.error);

  useEffect(() => () => {
    if (captureStreamFrameUrl) URL.revokeObjectURL(captureStreamFrameUrl);
  }, [captureStreamFrameUrl]);

  return (
    <div className="space-y-3">
      <Card id="settings-recognition" className="scroll-mt-36">
        <CardHeader>
          <CardTitle>桌面识屏读取测试</CardTitle>
          <CardDescription>
            这里展示 Rust capture-agent 最近一次窗口读取结果。该测试只验证能否读到桌面窗口画面，不会自动识别，也不会写入战斗事件。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => captureAgentStatus.refetch()}>
              刷新读取状态
            </Button>
            <Badge variant={captureAgentStatus.data?.probe_status === "captured" ? "success" : "secondary"}>
              {translateCaptureAgentStatus(captureAgentStatus.data?.probe_status)}
            </Badge>
            {typeof captureAgentStatus.data?.graphics_capture_supported === "boolean" ? (
              <Badge variant={captureAgentStatus.data.graphics_capture_supported ? "success" : "warning"}>
                WGC: {captureAgentStatus.data.graphics_capture_supported ? "支持" : "不可用"}
              </Badge>
            ) : null}
          </div>
          <div className="rounded-2xl border border-border/80 bg-raised/60 p-4 text-sm text-muted-foreground">
            <div>测试脚本：</div>
            <div className="mt-1 font-mono text-xs">
              scripts\test_capture_agent.cmd 窗口标题关键词
            </div>
            <div className="mt-2">
              例如游戏窗口打开后运行：
              <span className="ml-1 font-mono text-xs">scripts\test_capture_agent.cmd 洛克</span>
            </div>
          </div>
          {captureAgentStatusError ? <ErrorBox text={captureAgentStatusError} /> : null}
          {captureAgentStatus.data ? (
            <CaptureAgentStatusPanel status={captureAgentStatus.data} />
          ) : captureAgentStatus.isLoading ? (
            <div className="text-sm text-muted-foreground">正在读取 Agent 状态...</div>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>桌面连续截屏性能测试</CardTitle>
          <CardDescription>
            这里直连 Rust capture-agent 的内存预览服务，只拉取最新帧和性能统计；最新帧不落盘、不写后端、不写战斗事件。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_10rem_auto_auto] md:items-end">
            <label className="space-y-1">
              <span className="text-sm font-medium">Agent 预览地址</span>
              <Input
                value={captureStreamBaseUrl}
                onChange={(event) => setCaptureStreamBaseUrl(event.target.value)}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">前端刷新 ms</span>
              <Input
                value={captureStreamRefreshMs}
                inputMode="numeric"
                onChange={(event) => setCaptureStreamRefreshMs(event.target.value)}
              />
            </label>
            <Button
              variant={captureStreamEnabled ? "secondary" : "default"}
              onClick={() => setCaptureStreamEnabled((value) => !value)}
            >
              {captureStreamEnabled ? "暂停自动刷新" : "恢复自动刷新"}
            </Button>
            <Button
              variant="outline"
              onClick={() => {
                setCaptureStreamStatus(null);
                setCaptureStreamError(null);
                setCaptureStreamFrameUpdatedAt(null);
                setCaptureStreamFrameLoadedId(null);
                setCaptureStreamFrameUrl(null);
              }}
            >
              清空状态
            </Button>
          </div>
          <div className="rounded-2xl border border-border/80 bg-raised/60 p-4 text-sm text-muted-foreground">
            <div>启动脚本：</div>
            <div className="mt-1 font-mono text-xs">scripts\stream_capture_agent.cmd</div>
            <div className="mt-1 font-mono text-xs">scripts\stream_capture_vlc_agent.cmd</div>
            <div className="mt-2">
              默认匹配游戏进程 <span className="font-mono text-xs">NRC-Win64-Shipping</span>，
              VLC 素材测试可直接运行 <span className="font-mono text-xs">stream_capture_vlc_agent.cmd</span>。
              默认监听 <span className="font-mono text-xs">127.0.0.1:17631</span>，目标 15 FPS。
              收起桌面读取后暂停预览。停止 Agent 可在 CMD 中按 Ctrl+C。
            </div>
          </div>
          {captureStreamError ? <ErrorBox text={`连续预览连接失败：${captureStreamError}`} /> : null}
          <CaptureStreamPreviewPanel
            baseUrl={captureStreamBaseUrl}
            enabled={captureStreamEnabled}
            status={captureStreamStatus}
            frameObjectUrl={captureStreamFrameUrl}
            frameUpdatedAt={captureStreamFrameUpdatedAt}
            frameLoadedId={captureStreamFrameLoadedId}
            roiTemplate={captureRoiTemplate}
            roiTemplateKey={captureRoiTemplateKey}
            onRoiTemplateChange={setCaptureRoiTemplateKey}
          />
        </CardContent>
      </Card>
    </div>
  );
}

function CaptureAgentStatusPanel({ status }: { status: CaptureAgentStatusOut }) {
  const selectedWindow = status.selected_window ?? {};
  const capture = status.capture ?? {};
  const stats = isPlainRecord(capture.stats) ? capture.stats : {};
  const title = typeof selectedWindow.title === "string" ? selectedWindow.title : "未选择窗口";
  const processId = typeof selectedWindow.process_id === "number" ? selectedWindow.process_id : null;
  const width = typeof capture.width === "number" ? capture.width : null;
  const height = typeof capture.height === "number" ? capture.height : null;

  return (
    <div className="rounded-3xl border border-border/80 bg-card/80 p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="font-semibold">最近一次读取结果</div>
          <div className="mt-1 text-xs text-muted-foreground">
            {status.checked_at_unix_ms ? formatUnixMs(status.checked_at_unix_ms) : "尚无时间"} · {status.message}
          </div>
        </div>
        <Badge variant={status.probe_status === "captured" ? "success" : status.probe_status === "capture_failed" ? "destructive" : "secondary"}>
          {translateCaptureAgentStatus(status.probe_status)}
        </Badge>
      </div>
      <div className="mt-3 grid gap-2 text-sm md:grid-cols-4">
        <InfoMini label="匹配窗口" value={String(status.window_found_count)} />
        <InfoMini label="进程 ID" value={processId ? String(processId) : "-"} />
        <InfoMini label="截图尺寸" value={width && height ? `${width}×${height}` : "-"} />
        <InfoMini label="读取耗时" value={typeof capture.elapsed_ms === "number" ? `${capture.elapsed_ms} ms` : "-"} />
        <InfoMini
          label="非黑采样"
          value={typeof stats.non_black_ratio === "number" ? `${Math.round(stats.non_black_ratio * 100)}%` : "-"}
        />
      </div>
      <div className="mt-3 rounded-xl border bg-raised/60 p-3 text-sm">
        <div className="font-medium">选中窗口</div>
        <div className="mt-1 break-all text-xs text-muted-foreground">{title}</div>
      </div>
      {status.preview_image_url ? (
        <a href={status.preview_image_url} target="_blank" rel="noreferrer" className="mt-3 block rounded-xl border bg-raised/60 p-3">
          <div className="mb-2 text-xs text-muted-foreground">最近读取截图预览（点击打开原图）</div>
          <img
            src={status.preview_image_url}
            alt="capture-agent 最近读取截图"
            className="max-h-80 w-full rounded object-contain"
          />
        </a>
      ) : (
        <div className="mt-3 rounded-xl border border-warning/25 bg-warning/10 p-3 text-sm text-warning">
          暂无可展示截图。请先运行读取测试脚本，或检查窗口标题关键词是否匹配。
        </div>
      )}
      <details className="mt-3">
        <summary className="cursor-pointer text-sm text-muted-foreground">查看原始状态 JSON</summary>
        <pre className="mt-2 max-h-72 overflow-auto rounded-xl bg-raised/60 p-3 text-xs text-foreground">
          {JSON.stringify(status.raw_status, null, 2)}
        </pre>
      </details>
    </div>
  );
}


function CaptureStreamPreviewPanel({
  baseUrl,
  enabled,
  status,
  frameObjectUrl,
  frameUpdatedAt,
  frameLoadedId,
  roiTemplate,
  roiTemplateKey,
  onRoiTemplateChange,
}: {
  baseUrl: string;
  enabled: boolean;
  status: Record<string, unknown> | null;
  frameObjectUrl: string | null;
  frameUpdatedAt: number | null;
  frameLoadedId: number | null;
  roiTemplate: (typeof CAPTURE_ROI_TEMPLATES)[number];
  roiTemplateKey: string;
  onRoiTemplateChange: (value: string) => void;
}) {
  const selectedWindow = isPlainRecord(status?.selected_window) ? status.selected_window : {};
  const stats = isPlainRecord(status?.stats) ? status.stats : {};
  const frameId = recordNumber(status, "frame_id");
  const title = recordString(selectedWindow, "title") ?? "未连接";
  const processId = recordNumber(selectedWindow, "process_id");
  const actualFps = recordNumber(status, "actual_fps_last_second");
  const targetFps = recordNumber(status, "target_fps");
  const captureMs = recordNumber(status, "last_capture_ms");
  const encodeMs = recordNumber(status, "last_encode_ms");
  const frameBytes = recordNumber(status, "last_frame_bytes");
  const failedFrames = recordNumber(status, "failed_frames");
  const width = recordNumber(status, "width");
  const height = recordNumber(status, "height");
  const nonBlackRatio = recordNumber(stats, "non_black_ratio");
  const normalizedBaseUrl = normalizeAgentBaseUrl(baseUrl);
  const directFrameUrl = `${normalizedBaseUrl}/frame.bmp?frame_id=${frameLoadedId ?? frameId ?? 0}&t=${frameUpdatedAt ?? Date.now()}`;
  const frameLag =
    frameId !== null && frameLoadedId !== null ? Math.max(0, frameId - frameLoadedId) : null;
  const isBaseFrame = width === CAPTURE_ROI_BASE_SIZE.width && height === CAPTURE_ROI_BASE_SIZE.height;
  const priorityCount = roiTemplate.regions.filter((region) => region.priority === "high").length;
  const mediumCount = roiTemplate.regions.filter((region) => region.priority === "medium").length;
  const lowCount = roiTemplate.regions.filter((region) => region.priority === "low").length;

  return (
    <div className="rounded-3xl border border-border/80 bg-card/80 p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="font-semibold">连续预览状态</div>
          <div className="mt-1 text-xs text-muted-foreground">
            {status ? `frame #${frameId ?? "-"} · ${recordString(status, "message") ?? "运行中"}` : "尚未连接 Agent"}
            {frameUpdatedAt
              ? ` · 已加载图像帧 #${frameLoadedId ?? "-"} ${new Date(frameUpdatedAt).toLocaleTimeString()}`
              : ""}
          </div>
        </div>
        <Badge variant={enabled && status ? "success" : enabled ? "warning" : "secondary"}>
          {enabled && status ? "刷新中" : enabled ? "等待连接" : "未刷新"}
        </Badge>
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-[minmax(0,1fr)_16rem]">
        <label className="space-y-1">
          <span className="text-sm font-medium">ROI 模板</span>
          <select
            className="h-10 w-full rounded-md border border-border bg-background px-3 text-sm"
            value={roiTemplateKey}
            onChange={(event) => onRoiTemplateChange(event.target.value)}
          >
            {CAPTURE_ROI_TEMPLATES.map((template) => (
              <option key={template.key} value={template.key}>
                {template.title}
              </option>
            ))}
          </select>
        </label>
        <div className="rounded-xl border bg-raised/60 p-3 text-xs text-muted-foreground">
          <div className="font-medium text-foreground">{roiTemplate.title}</div>
          <div className="mt-1">{roiTemplate.description}</div>
          <div className="mt-2 flex flex-wrap gap-1">
            <Badge variant="secondary">高优先 {priorityCount}</Badge>
            <Badge variant="secondary">中优先 {mediumCount}</Badge>
            <Badge variant="secondary">低优先 {lowCount}</Badge>
          </div>
        </div>
      </div>

      <div className="mt-3 grid gap-2 text-sm md:grid-cols-4">
        <InfoMini label="实时 FPS" value={actualFps !== null ? actualFps.toFixed(1) : "-"} />
        <InfoMini label="目标 FPS" value={targetFps !== null ? String(targetFps) : "-"} />
        <InfoMini label="截图耗时" value={captureMs !== null ? `${captureMs} ms` : "-"} />
        <InfoMini label="编码耗时" value={encodeMs !== null ? `${encodeMs} ms` : "-"} />
        <InfoMini label="帧大小" value={frameBytes !== null ? formatBytes(frameBytes) : "-"} />
        <InfoMini label="失败帧" value={failedFrames !== null ? String(failedFrames) : "-"} />
        <InfoMini label="截图尺寸" value={width && height ? `${width}×${height}` : "-"} />
        <InfoMini label="前端滞后" value={frameLag !== null ? `${frameLag} 帧` : "-"} />
        <InfoMini
          label="非黑采样"
          value={nonBlackRatio !== null ? `${Math.round(nonBlackRatio * 100)}%` : "-"}
        />
      </div>

      <div className="mt-3 rounded-xl border bg-raised/60 p-3 text-sm">
        <div className="font-medium">锁定窗口</div>
        <div className="mt-1 break-all text-xs text-muted-foreground">
          {title}
          {processId !== null ? ` · PID ${processId}` : ""}
        </div>
        {width !== null && height !== null && !isBaseFrame ? (
          <div className="mt-2 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
            当前帧尺寸不是 1280×720，ROI 叠框按 1280×720 设定；请尽量让 VLC 播放窗口内容区保持固定尺寸或全屏。
          </div>
        ) : null}
      </div>

      {frameObjectUrl ? (
        <a href={directFrameUrl} target="_blank" rel="noreferrer" className="mt-3 block rounded-xl border bg-raised/60 p-3">
          <div className="mb-2 text-xs text-muted-foreground">内存最新帧预览（点击打开当前帧）</div>
          <div className="relative w-full overflow-hidden rounded bg-black/5">
            <img
              key={`${frameLoadedId ?? "unknown"}-${frameUpdatedAt ?? 0}`}
              src={frameObjectUrl}
              alt="capture-agent 连续截屏最新帧"
              className="block w-full max-h-96 rounded object-contain"
            />
            <div className="pointer-events-none absolute inset-0">
              {roiTemplate.regions.map((region) => {
                const left = (region.x / CAPTURE_ROI_BASE_SIZE.width) * 100;
                const top = (region.y / CAPTURE_ROI_BASE_SIZE.height) * 100;
                const regionWidth = (region.w / CAPTURE_ROI_BASE_SIZE.width) * 100;
                const regionHeight = (region.h / CAPTURE_ROI_BASE_SIZE.height) * 100;
                const kindClass = CAPTURE_ROI_KIND_CLASS[region.kind];
                return (
                  <div
                    key={region.id}
                    className={`absolute rounded border-2 ${kindClass}`}
                    style={{
                      left: `${left}%`,
                      top: `${top}%`,
                      width: `${regionWidth}%`,
                      height: `${regionHeight}%`,
                    }}
                  >
                    <div className="absolute left-0 top-0 -translate-y-full rounded px-1.5 py-0.5 text-[10px] font-semibold shadow-sm backdrop-blur-sm">
                      {region.id}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </a>
      ) : (
        <div className="mt-3 rounded-xl border border-warning/25 bg-warning/10 p-3 text-sm text-warning">
          请先运行 scripts\stream_capture_agent.cmd 或 scripts\stream_capture_vlc_agent.cmd，并点击“开始前端刷新”。
        </div>
      )}

      {frameObjectUrl ? (
        <div className="mt-4 rounded-xl border bg-raised/60 p-3">
          <div className="text-sm font-medium">关键 ROI 小图预览</div>
          <div className="mt-2 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
            {roiTemplate.regions
              .filter((region) => region.priority !== "low")
              .slice(0, 6)
              .map((region) => {
                const left = region.x;
                const top = region.y;
                const tileWidth = 220;
                const scale = tileWidth / CAPTURE_ROI_BASE_SIZE.width;
                const tileHeight = Math.max(72, Math.round(region.h * scale));
                return (
                  <div key={`thumb-${region.id}`} className="overflow-hidden rounded-lg border bg-background">
                    <div className="px-2 py-1 text-xs font-medium">
                      {region.id} ? {region.label}
                    </div>
                    <div
                      className="relative overflow-hidden border-t"
                      style={{ width: `${tileWidth}px`, height: `${tileHeight}px`, backgroundImage: `url(${frameObjectUrl})`, backgroundRepeat: "no-repeat", backgroundSize: `${CAPTURE_ROI_BASE_SIZE.width * scale}px ${CAPTURE_ROI_BASE_SIZE.height * scale}px`, backgroundPosition: `-${left * scale}px -${top * scale}px` }}
                    />
                  </div>
                );
              })}
          </div>
        </div>
      ) : null}

      {status ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm text-muted-foreground">查看连续预览原始 JSON</summary>
          <pre className="mt-2 max-h-72 overflow-auto rounded-xl bg-raised/60 p-3 text-xs text-foreground">
            {JSON.stringify(status, null, 2)}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function recordNumber(record: Record<string, unknown> | null | undefined, key: string): number | null {
  const value = record?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function recordString(record: Record<string, unknown> | null | undefined, key: string): string | null {
  const value = record?.[key];
  return typeof value === "string" ? value : null;
}

function normalizeAgentBaseUrl(value: string): string {
  const trimmed = value.trim() || "http://127.0.0.1:17631";
  return trimmed.replace(/\/+$/, "");
}

function formatUnixMs(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "未知时间";
  return new Date(value).toLocaleString();
}

function translateCaptureAgentStatus(status?: string): string {
  const dict: Record<string, string> = {
    not_run: "尚未测试",
    window_not_found: "未找到窗口",
    captured: "已读取截图",
    capture_failed: "读取失败",
  };
  return status ? (dict[status] ?? status) : "未知";
}
