import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Download, Plus, RotateCcw, Save, Target, Trash2, Upload, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import type { EnemyLineupRecognitionOut, RecognitionBoxOut } from "@/types/api";
import {
  CAPTURE_ROI_BASE_SIZE,
  CAPTURE_ROI_KIND_CLASS,
  CAPTURE_ROI_TEMPLATES,
  type CaptureRoiRegion,
} from "@/lib/captureRoiTemplates";

const CALIBRATION_STORAGE_KEY = "rock-pvp-helper.capture-calibration.v1";

type RegionOverrides = Record<string, Record<string, Partial<Pick<CaptureRoiRegion, "x" | "y" | "w" | "h">>>>;
type CustomRegions = Record<string, CaptureRoiRegion[]>;
type CalibrationStorage = {
  overrides: RegionOverrides;
  customRegions: CustomRegions;
  deletedRegionIds: Record<string, string[]>;
};
type Point = { x: number; y: number };
type ResizeHandle = "n" | "ne" | "e" | "se" | "s" | "sw" | "w" | "nw";
type DragState =
  | { mode: "move"; regionId: string; offsetX: number; offsetY: number }
  | { mode: "resize"; regionId: string; handle: ResizeHandle; start: Point; origin: CaptureRoiRegion };

const MIN_REGION_SIZE = 12;
const RESIZE_HANDLES: Array<{ handle: ResizeHandle; className: string; cursor: string }> = [
  { handle: "nw", className: "-left-1.5 -top-1.5", cursor: "cursor-nw-resize" },
  { handle: "n", className: "left-1/2 -top-1.5 -translate-x-1/2", cursor: "cursor-n-resize" },
  { handle: "ne", className: "-right-1.5 -top-1.5", cursor: "cursor-ne-resize" },
  { handle: "e", className: "-right-1.5 top-1/2 -translate-y-1/2", cursor: "cursor-e-resize" },
  { handle: "se", className: "-bottom-1.5 -right-1.5", cursor: "cursor-se-resize" },
  { handle: "s", className: "-bottom-1.5 left-1/2 -translate-x-1/2", cursor: "cursor-s-resize" },
  { handle: "sw", className: "-bottom-1.5 -left-1.5", cursor: "cursor-sw-resize" },
  { handle: "w", className: "-left-1.5 top-1/2 -translate-y-1/2", cursor: "cursor-w-resize" },
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function numberValue(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value));
}

function readCalibrationStorage(): CalibrationStorage {
  try {
    const raw = JSON.parse(localStorage.getItem(CALIBRATION_STORAGE_KEY) ?? "{}");
    if (!isRecord(raw)) return { overrides: {}, customRegions: {}, deletedRegionIds: {} };
    if (isRecord(raw.overrides)) {
      return {
        overrides: raw.overrides as RegionOverrides,
        customRegions: isRecord(raw.customRegions) ? (raw.customRegions as CustomRegions) : {},
        deletedRegionIds: isRecord(raw.deletedRegionIds) ? (raw.deletedRegionIds as Record<string, string[]>) : {},
      };
    }
    return { overrides: raw as RegionOverrides, customRegions: {}, deletedRegionIds: {} };
  } catch {
    return { overrides: {}, customRegions: {}, deletedRegionIds: {} };
  }
}

function applyStoredRegions(templateKey: string, regions: readonly CaptureRoiRegion[]): CaptureRoiRegion[] {
  const storage = readCalibrationStorage();
  const overrides = storage.overrides[templateKey];
  const deletedIds = new Set(storage.deletedRegionIds[templateKey] ?? []);
  const builtIns = regions.filter((region) => !deletedIds.has(region.id)).map((region) => {
    const override = overrides?.[region.id];
    if (!isRecord(override)) return { ...region };
    return {
      ...region,
      x: numberValue(override.x) ?? region.x,
      y: numberValue(override.y) ?? region.y,
      w: numberValue(override.w) ?? region.w,
      h: numberValue(override.h) ?? region.h,
    };
  });
  const customRegions = (storage.customRegions[templateKey] ?? []).filter((region) => !deletedIds.has(region.id));
  return [...builtIns, ...customRegions];
}

function normalizeBaseUrl(value: string): string {
  return value.trim().replace(/\/+$/, "");
}

function recordString(value: unknown, key: string): string | null {
  if (!isRecord(value) || typeof value[key] !== "string") return null;
  return value[key] as string;
}

function recordNumber(value: unknown, key: string): number | null {
  if (!isRecord(value)) return null;
  return numberValue(value[key]);
}

function isCaptureRoiRegion(value: unknown): value is CaptureRoiRegion {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === "string" &&
    typeof value.kind === "string" &&
    numberValue(value.x) !== null &&
    numberValue(value.y) !== null &&
    numberValue(value.w) !== null &&
    numberValue(value.h) !== null &&
    typeof value.label === "string" &&
    typeof value.purpose === "string" &&
    typeof value.priority === "string"
  );
}

export function CaptureCalibrationPage() {
  const [baseUrl, setBaseUrl] = useState(
    () => localStorage.getItem("captureStreamBaseUrl") ?? "http://127.0.0.1:17631",
  );
  const [refreshMs, setRefreshMs] = useState(
    () => localStorage.getItem("captureStreamRefreshMs") ?? "250",
  );
  const [streamEnabled, setStreamEnabled] = useState(true);
  const [status, setStatus] = useState<Record<string, unknown> | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [frameUrl, setFrameUrl] = useState<string | null>(null);
  const [localFrameUrl, setLocalFrameUrl] = useState<string | null>(null);
  const [frameId, setFrameId] = useState<number | null>(null);
  const [templateKey, setTemplateKey] = useState("prep-enemy-avatar-slots");
  const [regions, setRegions] = useState<CaptureRoiRegion[]>(() => {
    const template = CAPTURE_ROI_TEMPLATES.find((item) => item.key === "prep-enemy-avatar-slots") ?? CAPTURE_ROI_TEMPLATES[0];
    return applyStoredRegions(template.key, template.regions);
  });
  const [selectedRegionId, setSelectedRegionId] = useState(regions[0]?.id ?? "");
  const [dragState, setDragState] = useState<DragState | null>(null);
  const [savedMessage, setSavedMessage] = useState<string | null>(null);
  const [recognitionResult, setRecognitionResult] = useState<EnemyLineupRecognitionOut | null>(null);
  const [recognitionError, setRecognitionError] = useState<string | null>(null);
  const [recognizing, setRecognizing] = useState(false);
  const imageRef = useRef<HTMLImageElement | null>(null);

  const template = useMemo(
    () => CAPTURE_ROI_TEMPLATES.find((item) => item.key === templateKey) ?? CAPTURE_ROI_TEMPLATES[0],
    [templateKey],
  );
  const selectedRegion = regions.find((region) => region.id === selectedRegionId) ?? regions[0] ?? null;
  const previewUrl = localFrameUrl ?? frameUrl;
  const selectedWindow = isRecord(status?.selected_window) ? status.selected_window : {};
  const windowTitle = recordString(selectedWindow, "title") ?? "未连接 Agent";
  const captureWidth = recordNumber(status, "width");
  const captureHeight = recordNumber(status, "height");
  const currentFrameId = recordNumber(status, "frame_id");

  useEffect(() => {
    localStorage.setItem("captureStreamBaseUrl", baseUrl);
  }, [baseUrl]);

  useEffect(() => {
    localStorage.setItem("captureStreamRefreshMs", refreshMs);
  }, [refreshMs]);

  useEffect(() => {
    const nextRegions = applyStoredRegions(templateKey, template.regions);
    setRegions(nextRegions);
    setSelectedRegionId(nextRegions[0]?.id ?? "");
    setSavedMessage(null);
  }, [template, templateKey]);

  useEffect(() => {
    return () => {
      if (frameUrl) URL.revokeObjectURL(frameUrl);
    };
  }, [frameUrl]);

  useEffect(() => {
    return () => {
      if (localFrameUrl) URL.revokeObjectURL(localFrameUrl);
    };
  }, [localFrameUrl]);

  useEffect(() => {
    if (!streamEnabled || localFrameUrl) return undefined;
    const interval = Math.min(2000, Math.max(100, Number(refreshMs) || 250));
    let cancelled = false;

    const refreshStatus = async () => {
      try {
        const response = await fetch(`${normalizeBaseUrl(baseUrl)}/status.json`, { cache: "no-store" });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = (await response.json()) as unknown;
        if (!cancelled && isRecord(payload)) {
          setStatus(payload);
          setStreamError(null);
        }
      } catch (error) {
        if (!cancelled) setStreamError(error instanceof Error ? error.message : String(error));
      }
    };

    refreshStatus();
    const timer = window.setInterval(refreshStatus, interval);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [baseUrl, localFrameUrl, refreshMs, streamEnabled]);

  useEffect(() => {
    if (!streamEnabled || localFrameUrl || currentFrameId === null) return undefined;
    let cancelled = false;

    const refreshFrame = async () => {
      try {
        const response = await fetch(
          `${normalizeBaseUrl(baseUrl)}/frame.bmp?frame_id=${currentFrameId}&t=${Date.now()}`,
          { cache: "no-store" },
        );
        if (!response.ok) throw new Error(`frame HTTP ${response.status}`);
        const blob = await response.blob();
        if (cancelled) return;
        const nextUrl = URL.createObjectURL(blob);
        setFrameUrl((previous) => {
          if (previous) URL.revokeObjectURL(previous);
          return nextUrl;
        });
        setFrameId(currentFrameId);
        setStreamError(null);
      } catch (error) {
        if (!cancelled) setStreamError(error instanceof Error ? error.message : String(error));
      }
    };

    refreshFrame();
    return () => {
      cancelled = true;
    };
  }, [baseUrl, currentFrameId, localFrameUrl, streamEnabled]);

  const updateRegion = (regionId: string, patch: Partial<Pick<CaptureRoiRegion, "x" | "y" | "w" | "h" | "label" | "purpose">>) => {
    setRegions((current) => current.map((region) => (region.id === regionId ? { ...region, ...patch } : region)));
    setSavedMessage(null);
  };

  const pointFromPointer = (event: ReactPointerEvent<HTMLDivElement>): Point | null => {
    const image = imageRef.current;
    if (!image) return null;
    const rect = image.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return {
      x: clamp(((event.clientX - rect.left) / rect.width) * CAPTURE_ROI_BASE_SIZE.width, 0, CAPTURE_ROI_BASE_SIZE.width),
      y: clamp(((event.clientY - rect.top) / rect.height) * CAPTURE_ROI_BASE_SIZE.height, 0, CAPTURE_ROI_BASE_SIZE.height),
    };
  };

  const handleRegionPointerDown = (event: ReactPointerEvent<HTMLDivElement>, region: CaptureRoiRegion) => {
    event.stopPropagation();
    const point = pointFromPointer(event);
    if (!point) return;
    setSelectedRegionId(region.id);
    setDragState({ mode: "move", regionId: region.id, offsetX: point.x - region.x, offsetY: point.y - region.y });
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const handleResizePointerDown = (
    event: ReactPointerEvent<HTMLSpanElement>,
    region: CaptureRoiRegion,
    handle: ResizeHandle,
  ) => {
    event.stopPropagation();
    const point = pointFromPointer(event as unknown as ReactPointerEvent<HTMLDivElement>);
    if (!point) return;
    setSelectedRegionId(region.id);
    setDragState({ mode: "resize", regionId: region.id, handle, start: point, origin: region });
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const handleOverlayPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragState) return;
    const point = pointFromPointer(event);
    if (!point) return;
    const region = regions.find((item) => item.id === dragState.regionId);
    if (!region) return;
    if (dragState.mode === "move") {
      updateRegion(region.id, {
        x: Math.round(clamp(point.x - dragState.offsetX, 0, CAPTURE_ROI_BASE_SIZE.width - region.w)),
        y: Math.round(clamp(point.y - dragState.offsetY, 0, CAPTURE_ROI_BASE_SIZE.height - region.h)),
      });
      return;
    }

    const { origin, handle, start } = dragState;
    const deltaX = point.x - start.x;
    const deltaY = point.y - start.y;
    let nextX = origin.x;
    let nextY = origin.y;
    let nextW = origin.w;
    let nextH = origin.h;
    if (handle.includes("e")) nextW = clamp(origin.w + deltaX, MIN_REGION_SIZE, CAPTURE_ROI_BASE_SIZE.width - origin.x);
    if (handle.includes("s")) nextH = clamp(origin.h + deltaY, MIN_REGION_SIZE, CAPTURE_ROI_BASE_SIZE.height - origin.y);
    if (handle.includes("w")) {
      nextX = clamp(origin.x + deltaX, 0, origin.x + origin.w - MIN_REGION_SIZE);
      nextW = origin.w + origin.x - nextX;
    }
    if (handle.includes("n")) {
      nextY = clamp(origin.y + deltaY, 0, origin.y + origin.h - MIN_REGION_SIZE);
      nextH = origin.h + origin.y - nextY;
    }
    updateRegion(region.id, {
      x: Math.round(nextX),
      y: Math.round(nextY),
      w: Math.round(nextW),
      h: Math.round(nextH),
    });
  };

  const saveCalibration = () => {
    const current = readCalibrationStorage();
    const builtInIds = new Set(template.regions.map((region) => region.id));
    const visibleIds = new Set(regions.map((region) => region.id));
    current.overrides[templateKey] = Object.fromEntries(
      regions
        .filter((region) => builtInIds.has(region.id))
        .map((region) => [region.id, { x: region.x, y: region.y, w: region.w, h: region.h }]),
    );
    current.customRegions[templateKey] = regions.filter((region) => !builtInIds.has(region.id));
    current.deletedRegionIds[templateKey] = template.regions
      .filter((region) => !visibleIds.has(region.id))
      .map((region) => region.id);
    localStorage.setItem(CALIBRATION_STORAGE_KEY, JSON.stringify(current));
    setSavedMessage("已保存到当前浏览器");
  };

  const resetTemplate = () => {
    const storage = readCalibrationStorage();
    setRegions([
      ...template.regions.map((region) => ({ ...region })),
      ...(storage.customRegions[templateKey] ?? []),
    ]);
    setSavedMessage("已恢复当前模板默认坐标，保存后才会写入本地");
  };

  const addCustomRegion = () => {
    const nextNumber = regions.filter((region) => region.id.startsWith("CUSTOM_ROI_")).length + 1;
    const region: CaptureRoiRegion = {
      id: `CUSTOM_ROI_${Date.now()}_${nextNumber}`,
      kind: "event",
      x: 480,
      y: 260,
      w: 180,
      h: 70,
      label: `自定义区域 ${nextNumber}`,
      purpose: "请填写这个区域要识别或观察的内容",
      priority: "high",
    };
    setRegions((current) => [...current, region]);
    setSelectedRegionId(region.id);
    setSavedMessage("已添加自定义框，编辑后点击保存校准");
  };

  const deleteSelectedRegion = () => {
    if (!selectedRegion) return;
    setRegions((current) => current.filter((region) => region.id !== selectedRegion.id));
    setSelectedRegionId(regions.find((region) => region.id !== selectedRegion.id)?.id ?? "");
    setSavedMessage("已移除当前框，点击保存校准后持久化");
  };

  const exportCalibration = () => {
    const payload = {
      schema_version: "capture_roi_calibration_v1",
      base_size: CAPTURE_ROI_BASE_SIZE,
      template_key: templateKey,
      regions,
      source: localFrameUrl ? "local_image" : "capture_agent_stream",
      frame_id: frameId,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${templateKey}-roi-calibration.json`;
    anchor.click();
    URL.revokeObjectURL(url);
  };

  const selectLocalImage = (file: File | undefined) => {
    if (!file) return;
    const nextUrl = URL.createObjectURL(file);
    setLocalFrameUrl((previous) => {
      if (previous) URL.revokeObjectURL(previous);
      return nextUrl;
    });
    setSavedMessage("已载入本地截图；点击清除本地截图可恢复实时帧");
  };

  const recognizeCurrentFrame = async () => {
    if (!previewUrl) {
      setRecognitionError("当前没有可识别的画面，请先连接 Agent 或载入截图");
      return;
    }
    setRecognizing(true);
    setRecognitionError(null);
    try {
      const response = await fetch(previewUrl);
      if (!response.ok) throw new Error(`读取当前画面失败：HTTP ${response.status}`);
      const blob = await response.blob();
      const file = new File([blob], "capture-calibration-frame.bmp", { type: blob.type || "image/bmp" });
      const sourceWidth = imageRef.current?.naturalWidth || captureWidth || CAPTURE_ROI_BASE_SIZE.width;
      const sourceHeight = imageRef.current?.naturalHeight || captureHeight || CAPTURE_ROI_BASE_SIZE.height;
      const calibratedSlotBoxes = templateKey === "prep-enemy-avatar-slots"
        ? regions
            .filter((region) => region.id.startsWith("PREP_ENEMY_AVATAR_"))
            .sort((left, right) => left.id.localeCompare(right.id, undefined, { numeric: true }))
            .map<RecognitionBoxOut>((region) => ({
              x1: Math.round((region.x / CAPTURE_ROI_BASE_SIZE.width) * sourceWidth),
              y1: Math.round((region.y / CAPTURE_ROI_BASE_SIZE.height) * sourceHeight),
              x2: Math.round(((region.x + region.w) / CAPTURE_ROI_BASE_SIZE.width) * sourceWidth),
              y2: Math.round(((region.y + region.h) / CAPTURE_ROI_BASE_SIZE.height) * sourceHeight),
            }))
        : [];
      setRecognitionResult(await api.recognition.enemyLineup(file, 5, true, calibratedSlotBoxes.length === 6 ? calibratedSlotBoxes : undefined));
    } catch (error) {
      setRecognitionError(error instanceof Error ? error.message : String(error));
    } finally {
      setRecognizing(false);
    }
  };

  const importCalibration = async (file: File | undefined) => {
    if (!file) return;
    try {
      const raw = JSON.parse(await file.text()) as unknown;
      if (!isRecord(raw) || raw.schema_version !== "capture_roi_calibration_v1") {
        throw new Error("不是支持的 capture_roi_calibration_v1 文件");
      }
      const importedRegions = Array.isArray(raw.regions) ? raw.regions.filter(isCaptureRoiRegion) : [];
      if (importedRegions.length === 0) throw new Error("文件中没有有效 ROI 区域");
      const importedTemplateKey = typeof raw.template_key === "string" ? raw.template_key : templateKey;
      const current = readCalibrationStorage();
      const builtInIds = new Set(
        (CAPTURE_ROI_TEMPLATES.find((item) => item.key === importedTemplateKey)?.regions ?? []).map((region) => region.id),
      );
      const visibleIds = new Set(importedRegions.map((region) => region.id));
      current.overrides[importedTemplateKey] = Object.fromEntries(
        importedRegions
          .filter((region) => builtInIds.has(region.id))
          .map((region) => [region.id, { x: region.x, y: region.y, w: region.w, h: region.h }]),
      );
      current.customRegions[importedTemplateKey] = importedRegions.filter((region) => !builtInIds.has(region.id));
      current.deletedRegionIds[importedTemplateKey] = Array.from(builtInIds).filter((id) => !visibleIds.has(id));
      localStorage.setItem(CALIBRATION_STORAGE_KEY, JSON.stringify(current));
      if (CAPTURE_ROI_TEMPLATES.some((item) => item.key === importedTemplateKey)) {
        setTemplateKey(importedTemplateKey);
      }
      setRegions(importedRegions);
      setSelectedRegionId(importedRegions[0].id);
      setSavedMessage(`已导入 ${importedRegions.length} 个 ROI；已保存到浏览器本地`);
    } catch (error) {
      setSavedMessage(`导入失败：${error instanceof Error ? error.message : String(error)}`);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">识屏位置校准</h1>
          <p className="mt-1 text-muted-foreground">先确认框的位置，再评估头像、血量和伤害数字识别。校准只保存在浏览器，不会写入战斗。</p>
        </div>
        <Badge variant={previewUrl ? "success" : "warning"}>{localFrameUrl ? "本地截图" : streamEnabled ? "实时帧" : "已暂停"}</Badge>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>画面来源</CardTitle>
          <CardDescription>实时预览保持逐帧更新；本地截图适合反复检查同一张画面的框选位置。</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_10rem_auto_auto_auto] md:items-end">
            <label className="space-y-1">
              <span className="text-sm font-medium">Agent 预览地址</span>
              <Input value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">刷新 ms</span>
              <Input value={refreshMs} inputMode="numeric" onChange={(event) => setRefreshMs(event.target.value)} />
            </label>
            <Button variant="outline" onClick={() => setStreamEnabled((value) => !value)} title="暂停或恢复实时帧">
              {streamEnabled ? "暂停实时帧" : "恢复实时帧"}
            </Button>
            <label className="inline-flex h-10 cursor-pointer items-center justify-center gap-2 rounded-md border border-border px-3 text-sm hover:bg-raised">
              <Upload className="h-4 w-4" />
              <span>载入截图</span>
              <input type="file" accept="image/*" className="sr-only" onChange={(event) => selectLocalImage(event.target.files?.[0])} />
            </label>
            {localFrameUrl ? (
              <Button
                variant="ghost"
                onClick={() => {
                  setLocalFrameUrl((previous) => {
                    if (previous) URL.revokeObjectURL(previous);
                    return null;
                  });
                  setSavedMessage(null);
                }}
                title="恢复实时帧"
              >
                <X className="mr-1 h-4 w-4" />
                恢复实时
              </Button>
            ) : null}
            <Button variant="secondary" onClick={recognizeCurrentFrame} disabled={!previewUrl || recognizing}>
              <Target className="mr-1 h-4 w-4" />{recognizing ? "识别中..." : "识别当前头像"}
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>{windowTitle}</span>
            {captureWidth && captureHeight ? <span>· {captureWidth}×{captureHeight}</span> : null}
            {frameId ?? currentFrameId ? <span>· frame #{frameId ?? currentFrameId}</span> : null}
            {streamError ? <span className="text-destructive">· {streamError}</span> : null}
          </div>
          {recognitionError ? <div className="rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive">头像识别失败：{recognitionError}</div> : null}
          {recognitionResult ? (
            <div className="rounded-lg border border-border bg-raised/40 p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-medium">头像识别候选</span>
                <span className="text-muted-foreground">
                  截图 {recognitionResult.source_image_size[0]}×{recognitionResult.source_image_size[1]} · 模板 {recognitionResult.icon_template_count}
                </span>
              </div>
              {recognitionResult.warnings.map((warning) => <div key={warning} className="mt-1 text-warning">{warning}</div>)}
              <div className="mt-2 grid gap-2 md:grid-cols-2 xl:grid-cols-3">
                {recognitionResult.slots.map((slot) => {
                  const top = slot.candidates[0];
                  return (
                    <div key={slot.slot_index} className="rounded border border-border p-2">
                      <div className="font-medium">槽位 {slot.slot_index}</div>
                      <div className="text-muted-foreground">框 ({slot.box.x1},{slot.box.y1})-({slot.box.x2},{slot.box.y2})</div>
                      {top ? <div className="mt-1">Top1：{top.dex_no} {top.elf_name} · {top.score.toFixed(3)} · {top.confidence_level}</div> : <div className="mt-1 text-warning">没有候选</div>}
                      <div className="mt-1 text-muted-foreground">TopK：{slot.candidates.map((candidate) => `${candidate.dex_no} ${candidate.elf_name}`).join("、") || "-"}</div>
                    </div>
                  );
                })}
              </div>
              {recognitionResult.debug_artifacts ? (
                <div className="mt-2 flex flex-wrap gap-3">
                  <a className="text-info underline" href={recognitionResult.debug_artifacts.annotated_image_url} target="_blank" rel="noreferrer">打开识别框选图</a>
                  <a className="text-info underline" href={recognitionResult.debug_artifacts.contact_sheet_url} target="_blank" rel="noreferrer">打开候选总览图</a>
                </div>
              ) : null}
            </div>
          ) : null}
        </CardContent>
      </Card>

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle>带框预览</CardTitle>
                <CardDescription>拖动框可调整位置；右侧面板可精确修改尺寸。</CardDescription>
              </div>
              <label className="flex items-center gap-2 text-sm">
                <span>ROI 模板</span>
                <select
                  className="h-9 rounded-md border border-border bg-background px-2 text-sm"
                  value={templateKey}
                  onChange={(event) => setTemplateKey(event.target.value)}
                >
                  {CAPTURE_ROI_TEMPLATES.map((item) => (
                    <option key={item.key} value={item.key}>{item.title}</option>
                  ))}
                </select>
              </label>
            </div>
          </CardHeader>
          <CardContent>
            {previewUrl ? (
              <div
                className="relative w-full overflow-hidden rounded-lg border border-border bg-black"
                onPointerMove={handleOverlayPointerMove}
                onPointerUp={() => setDragState(null)}
                onPointerLeave={() => setDragState(null)}
              >
                <img ref={imageRef} src={previewUrl} alt="识屏校准原始画面" className="block h-auto w-full select-none" draggable={false} />
                <div className="pointer-events-none absolute inset-0">
                  {regions.map((region) => {
                    const selected = selectedRegionId === region.id;
                    return (
                      <div
                        key={region.id}
                        className={`pointer-events-auto absolute cursor-move border-2 ${CAPTURE_ROI_KIND_CLASS[region.kind]} ${selected ? "z-20 ring-2 ring-white" : "z-10 opacity-80"}`}
                        style={{
                          left: `${(region.x / CAPTURE_ROI_BASE_SIZE.width) * 100}%`,
                          top: `${(region.y / CAPTURE_ROI_BASE_SIZE.height) * 100}%`,
                          width: `${(region.w / CAPTURE_ROI_BASE_SIZE.width) * 100}%`,
                          height: `${(region.h / CAPTURE_ROI_BASE_SIZE.height) * 100}%`,
                        }}
                        onPointerDown={(event) => handleRegionPointerDown(event, region)}
                        title={`${region.label} · ${region.x},${region.y},${region.w},${region.h}`}
                      >
                        <span className="absolute left-0 top-0 -translate-y-full whitespace-nowrap rounded bg-black/75 px-1 py-0.5 text-[10px] text-white">{region.label}</span>
                        {selected ? RESIZE_HANDLES.map(({ handle, className, cursor }) => (
                          <span
                            key={handle}
                            className={`absolute z-30 h-3 w-3 rounded-full border border-white bg-primary shadow ${className} ${cursor}`}
                            onPointerDown={(event) => handleResizePointerDown(event, region, handle)}
                            title={`拖动${handle}边缘调整大小`}
                          />
                        )) : null}
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : (
              <div className="flex min-h-80 items-center justify-center rounded-lg border border-dashed border-border bg-raised/40 text-sm text-muted-foreground">请先启动 capture-agent，或载入一张本地截图。</div>
            )}
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <Target className="h-4 w-4" />
              <span>坐标基准：{CAPTURE_ROI_BASE_SIZE.width}×{CAPTURE_ROI_BASE_SIZE.height}。实际画面请保持游戏内容区比例一致。</span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div className="flex items-start justify-between gap-2">
              <div>
                <CardTitle>区域列表</CardTitle>
                <CardDescription>{template.description}</CardDescription>
              </div>
              <Button size="sm" variant="outline" onClick={addCustomRegion} title="添加自定义框">
                <Plus className="mr-1 h-4 w-4" />添加框
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-2">
            {regions.map((region) => (
              <button
                key={region.id}
                type="button"
                className={`w-full rounded-lg border p-3 text-left transition-colors ${selectedRegionId === region.id ? "border-primary bg-primary/10" : "border-border hover:bg-raised"}`}
                onClick={() => setSelectedRegionId(region.id)}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium">{region.label}</span>
                  <Badge variant={region.priority === "high" ? "default" : "secondary"}>{region.priority}</Badge>
                </div>
                <div className="mt-1 text-xs text-muted-foreground">{region.x}, {region.y} · {region.w}×{region.h}</div>
                <div className="mt-1 text-[11px] text-muted-foreground">{region.purpose}</div>
              </button>
            ))}
          </CardContent>
        </Card>
      </div>

      {selectedRegion ? (
        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle>{selectedRegion.label}</CardTitle>
                <CardDescription>{selectedRegion.purpose}。调整后先观察裁剪图是否完整覆盖目标内容。</CardDescription>
              </div>
            <div className="flex flex-wrap gap-2">
                <Button variant="outline" onClick={resetTemplate} title="恢复当前模板默认坐标"><RotateCcw className="mr-1 h-4 w-4" />恢复默认</Button>
                <Button variant="outline" onClick={saveCalibration} title="保存到浏览器本地"><Save className="mr-1 h-4 w-4" />保存校准</Button>
                <Button variant="outline" onClick={exportCalibration} title="下载校准 JSON"><Download className="mr-1 h-4 w-4" />导出 JSON</Button>
                <Button variant="outline" onClick={deleteSelectedRegion} title="删除当前框"><Trash2 className="mr-1 h-4 w-4" />删除当前框</Button>
                <label className="inline-flex h-10 cursor-pointer items-center justify-center gap-1 rounded-md border border-border px-3 text-sm hover:bg-raised">
                  <Upload className="h-4 w-4" />导入 JSON
                  <input type="file" accept="application/json,.json" className="sr-only" onChange={(event) => importCalibration(event.target.files?.[0])} />
                </label>
              </div>
            </div>
          </CardHeader>
          <CardContent className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_18rem]">
            <div>
              {previewUrl ? (
                <div
                  className="relative w-full overflow-hidden rounded-lg border border-border bg-black"
                  style={{ aspectRatio: `${Math.max(1, selectedRegion.w)} / ${Math.max(1, selectedRegion.h)}` }}
                >
                  <img
                    src={previewUrl}
                    alt={`${selectedRegion.label}裁剪预览`}
                    className="absolute max-w-none"
                    style={{
                      width: `${(CAPTURE_ROI_BASE_SIZE.width / Math.max(1, selectedRegion.w)) * 100}%`,
                      height: `${(CAPTURE_ROI_BASE_SIZE.height / Math.max(1, selectedRegion.h)) * 100}%`,
                      left: `${(-selectedRegion.x / Math.max(1, selectedRegion.w)) * 100}%`,
                      top: `${(-selectedRegion.y / Math.max(1, selectedRegion.h)) * 100}%`,
                    }}
                  />
                </div>
              ) : (
                <div className="flex min-h-40 items-center justify-center rounded-lg border border-dashed border-border text-sm text-muted-foreground">暂无画面</div>
              )}
            </div>
            <div className="space-y-3">
              <label className="block space-y-1">
                <span className="text-sm font-medium">显示名称</span>
                <Input
                  value={selectedRegion.label}
                  onChange={(event) => updateRegion(selectedRegion.id, { label: event.target.value })}
                />
              </label>
              <label className="block space-y-1">
                <span className="text-sm font-medium">用途说明</span>
                <Input
                  value={selectedRegion.purpose}
                  onChange={(event) => updateRegion(selectedRegion.id, { purpose: event.target.value })}
                />
              </label>
              {(["x", "y", "w", "h"] as const).map((field) => (
                <label key={field} className="block space-y-1">
                  <span className="text-sm font-medium">{field.toUpperCase()}</span>
                  <Input
                    type="number"
                    min={0}
                    max={field === "x" ? CAPTURE_ROI_BASE_SIZE.width - selectedRegion.w : field === "y" ? CAPTURE_ROI_BASE_SIZE.height - selectedRegion.h : field === "w" ? CAPTURE_ROI_BASE_SIZE.width : CAPTURE_ROI_BASE_SIZE.height}
                    value={selectedRegion[field]}
                    onChange={(event) => {
                      const next = Number(event.target.value);
                      if (!Number.isFinite(next)) return;
                      const maximum = field === "x" ? CAPTURE_ROI_BASE_SIZE.width - selectedRegion.w : field === "y" ? CAPTURE_ROI_BASE_SIZE.height - selectedRegion.h : field === "w" ? CAPTURE_ROI_BASE_SIZE.width : CAPTURE_ROI_BASE_SIZE.height;
                      updateRegion(selectedRegion.id, { [field]: Math.round(clamp(next, 0, maximum)) });
                    }}
                  />
                </label>
              ))}
              {savedMessage ? <div className="text-xs text-success">{savedMessage}</div> : null}
            </div>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
