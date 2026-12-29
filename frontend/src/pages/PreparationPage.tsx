import { useEffect, useRef, useState } from "react";
import type { MouseEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Crown } from "lucide-react";
import { api } from "@/lib/api";
import { useAppStore } from "@/store/useAppStore";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { BloodlineSelect, MagicSelect } from "@/components/battle/ResonancePanel";
import { Select } from "@/components/ui/select";
import { Badge } from "@/components/ui/badge";
import { AvatarImage } from "@/components/ui/avatar";
import { BuildSearchSelect, ElfSearchSelect } from "@/components/EntitySearchSelect";
import { cn, compactId, elementTypeNames, parseElementTypes, phaseName } from "@/lib/utils";
import { useToast } from "@/components/ui/toast";
import type {
  EnemyAvatarMatchedElfOut,
  EnemyLineupRecognitionOut,
  LineupElfInput,
  PlayerElfBuildOut,
  TeamPresetOut,
} from "@/types/api";
import { useConfirm } from "@/components/ui/confirm";
import { emptyDraft, readDraft, saveDraft, type EnemySlot, type SelfSlot } from "@/lib/preparationDraft";

interface PreparationValidationResult {
  issues: string[];
  elves: LineupElfInput[];
  selfActiveElfId?: string;
  enemyActiveElfId?: string;
}

interface ScreenCapturePreview {
  file: File;
  url: string;
  width: number;
  height: number;
}

interface CropSelection {
  x: number;
  y: number;
  width: number;
  height: number;
}

const wait = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

function leadText(slots: EnemySlot[], name?: string | null) {
  const index = slots.findIndex((slot) => slot.active && slot.elf_id);
  return index < 0 ? "未设首发" : `首发 ${name ?? `${index + 1} 号位`}`;
}

const isSelfSlotComplete = (slot: SelfSlot) => Boolean(slot.build_id && slot.elf_id);
const isEnemySlotComplete = (slot: EnemySlot) => Boolean(slot.elf_id);

function slotCardClass(active: boolean) {
  return cn(
    "space-y-2 rounded-xl border p-3 transition-colors motion-safe:animate-fade-in-up",
    active ? "border-amber-500 bg-amber-400/10 ring-1 ring-amber-500" : "bg-raised/60",
  );
}

// 保留预设与识别结果的原始位置，只开放一个空位。
function visibleSlots<T extends EnemySlot>(slots: T[]) {
  const empty = slots.findIndex((slot) => !slot.elf_id);
  return slots.map((slot, index) => ({ slot, index })).filter(({ slot, index }) =>
    slot.elf_id || index === empty);
}

function replaceSlot<T extends EnemySlot>(slots: T[], index: number, replacement: T) {
  const next = [...slots];
  next[index] = replacement;
  if (!next.some((slot) => slot.active)) {
    const first = next.findIndex((slot) => slot.elf_id);
    if (first >= 0) next[first] = { ...next[first], active: true };
  }
  return next;
}

type BuildSummary = Pick<PlayerElfBuildOut, "elf_id" | "elf_name" | "avatar" | "element_types_json" | "build_name"> & {
  bloodline?: PlayerElfBuildOut["bloodline"] | null;
  retained?: boolean;
};

function duplicateIssues(team: string, slots: EnemySlot[]) {
  const positions = new Map<string, number[]>();
  slots.forEach(({ elf_id }, index) => {
    if (elf_id) positions.set(elf_id, [...(positions.get(elf_id) ?? []), index + 1]);
  });
  return [...positions.values()]
    .filter((indices) => indices.length > 1)
    .map((indices) => `${team}槽位 ${indices.join("、")} 选择了同一只精灵，请更换或清空重复项。`);
}

function preparationRequiredMessage(issues: string[]) {
  return `提交前请先完成：\n${issues.map((item) => `- ${item}`).join("\n")}`;
}

async function canvasToPngFile(canvas: HTMLCanvasElement, fileName: string): Promise<File> {
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("截图生成失败：浏览器未能导出 PNG");
  return new File([blob], fileName, { type: "image/png" });
}

async function loadImage(url: string): Promise<HTMLImageElement> {
  const image = new Image();
  image.src = url;
  await image.decode();
  return image;
}

export function PreparationPage() {
  const { currentBattleId, setCurrentBattleId } = useAppStore();
  const [battleIdInput, setBattleIdInput] = useState(currentBattleId ?? "");
  const navigate = useNavigate();
  const battle = useQuery({
    queryKey: ["battle", currentBattleId],
    queryFn: () => api.battles.get(currentBattleId!),
    enabled: Boolean(currentBattleId),
    retry: false,
  });
  const preparing = battle.data?.phase === "preparation";
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <h1 className="text-2xl font-bold">准备阶段</h1>
        <details className="max-w-lg">
          <summary className="cursor-pointer text-sm text-muted-foreground">按战斗 ID 切换</summary>
          <form className="mt-2 flex gap-2" onSubmit={(event) => {
            event.preventDefault();
            if (battleIdInput.trim()) setCurrentBattleId(battleIdInput.trim());
          }}>
            <Input aria-label="战斗 ID" value={battleIdInput} onChange={(event) => setBattleIdInput(event.target.value)} />
            <Button disabled={!battleIdInput.trim()} type="submit">使用此战斗</Button>
          </form>
        </details>
      </div>
      {currentBattleId && preparing ? (
        <PreparationForm key={currentBattleId} battleId={currentBattleId} />
      ) : (
        <Card><CardContent className="flex items-center gap-3 pt-5 text-sm">
          {!currentBattleId ? "请先选择或创建一场战斗。" : battle.isLoading ? "正在读取战斗…" :
            battle.isError ? `战斗读取失败：${battle.error.message}` :
            `当前战斗处于“${phaseName(battle.data?.phase)}”阶段，无法重新录入阵容。`}
          {battle.isError && <Button variant="outline" onClick={() => battle.refetch()}>重试</Button>}
          {battle.data && <Button onClick={() => navigate("/battle")}>查看战斗</Button>}
          <Button variant="outline" onClick={() => navigate("/")}>返回战斗首页</Button>
        </CardContent></Card>
      )}
    </div>
  );
}

function PreparationForm({ battleId }: { battleId: string }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const confirm = useConfirm();
  const [initial] = useState(() => readDraft(battleId));
  const [selfSlots, setSelfSlots] = useState<SelfSlot[]>(initial.selfSlots);
  const [enemySlots, setEnemySlots] = useState<EnemySlot[]>(initial.enemySlots);
  const [selfMagic, setSelfMagic] = useState(initial.selfMagic);
  const [enemyMagic, setEnemyMagic] = useState(initial.enemyMagic);
  const [selfPreset, setSelfPreset] = useState("");
  const [enemyPreset, setEnemyPreset] = useState("");
  const [editingSelf, setEditingSelf] = useState<number | null>(null);
  const [editingEnemy, setEditingEnemy] = useState<number | null>(null);
  const [canSaveDraft, setCanSaveDraft] = useState(true);
  useEffect(() => {
    setCanSaveDraft(saveDraft(battleId, { selfSlots, enemySlots, selfMagic, enemyMagic }));
  }, [battleId, selfSlots, enemySlots, selfMagic, enemyMagic]);

  const [recognitionFile, setRecognitionFile] = useState<File | null>(null);
  const [recognitionResult, setRecognitionResult] = useState<EnemyLineupRecognitionOut | null>(null);
  const [hidePageBeforeCapture, setHidePageBeforeCapture] = useState(false);
  const [screenCapture, setScreenCapture] = useState<ScreenCapturePreview | null>(null);
  const [cropSelection, setCropSelection] = useState<CropSelection | null>(null);
  const [cropDragStart, setCropDragStart] = useState<{ x: number; y: number } | null>(null);
  const [captureError, setCaptureError] = useState<string | null>(null);
  const [showIssues, setShowIssues] = useState(false);
  const capturePreviewRef = useRef<HTMLImageElement | null>(null);

  useEffect(() => {
    return () => {
      if (screenCapture) URL.revokeObjectURL(screenCapture.url);
    };
  }, [screenCapture]);

  const builds = useQuery({ queryKey: ["player-builds"], queryFn: () => api.playerBuilds.list() });
  const selfTeamPresets = useQuery({
    queryKey: ["team-presets", "preparation", "self"],
    queryFn: () => api.teamPresets.list({ side_usage: "self" }),
  });
  const enemyTeamPresets = useQuery({
    queryKey: ["team-presets", "preparation", "enemy"],
    queryFn: () => api.teamPresets.list({ side_usage: "enemy" }),
  });

  const recognizeEnemyLineup = useMutation({
    mutationFn: (file: File) => api.recognition.enemyLineup(file, 5),
    onSuccess: (result) => setRecognitionResult(result),
  });

  const resolveBuild = (slot: SelfSlot): BuildSummary | undefined => {
    const build = builds.data?.find((item) => item.build_id === slot.build_id && item.elf_id === slot.elf_id);
    if (build || !slot.source_preset_id) return build;
    const retained = selfTeamPresets.data?.find((team) => team.preset_id === slot.source_preset_id)
      ?.slots.find((item) => item.build_retained && item.build_id === slot.build_id && item.elf_id === slot.elf_id);
    if (retained) return { ...retained, bloodline: retained.build_bloodline, retained: true };
  };

  const validatePreparation = (): PreparationValidationResult => {
    const issues: string[] = [];
    const completeSelfSlots = selfSlots
      .map((slot, index) => ({ slot, index }))
      .filter(({ slot }) => isSelfSlotComplete(slot));
    const completeEnemySlots = enemySlots
      .map((slot, index) => ({ slot, index }))
      .filter(({ slot }) => isEnemySlotComplete(slot));
    const selfActiveSlots = selfSlots.map((slot, index) => ({ slot, index })).filter(({ slot }) => slot.active);
    const enemyActiveSlots = enemySlots.map((slot, index) => ({ slot, index })).filter(({ slot }) => slot.active);
    const validSelfActiveSlots = completeSelfSlots.filter(({ slot }) => slot.active);
    const validEnemyActiveSlots = completeEnemySlots.filter(({ slot }) => slot.active);

    if (builds.isLoading) issues.push("正在读取己方配置，请稍后再提交。");
    if (builds.isError) issues.push("己方配置加载失败，请重新读取。");
    if (builds.data) {
      for (const { slot, index } of completeSelfSlots) {
        if (!resolveBuild(slot)) {
          issues.push(`己方槽位 ${index + 1} 的配置不可用，请重新选择或清空。`);
        }
      }
    }
    if (completeSelfSlots.length === 0) {
      issues.push("己方阵容至少需要选择 1 个完整配置。");
    }
    if (completeEnemySlots.length === 0) {
      issues.push("敌方阵容至少需要选择 1 只精灵。");
    }
    if (completeSelfSlots.length > 6 || completeEnemySlots.length > 6) {
      issues.push("每个阵营最多只能录入 6 只精灵。");
    }

    const incompleteSelfActiveSlots = selfActiveSlots.filter(({ slot }) => !isSelfSlotComplete(slot));
    if (incompleteSelfActiveSlots.length > 0) {
      issues.push(
        `己方槽位 ${incompleteSelfActiveSlots.map(({ index }) => index + 1).join("、")} 被设为首发，但还没有选择完整配置。`,
      );
    }
    const incompleteEnemyActiveSlots = enemyActiveSlots.filter(({ slot }) => !isEnemySlotComplete(slot));
    if (incompleteEnemyActiveSlots.length > 0) {
      issues.push(
        `敌方槽位 ${incompleteEnemyActiveSlots.map(({ index }) => index + 1).join("、")} 被设为首发，但还没有选择精灵。`,
      );
    }
    if (validSelfActiveSlots.length === 0) {
      issues.push("请把 1 个已选择配置的己方槽位设为首发。");
    } else if (validSelfActiveSlots.length > 1) {
      issues.push("己方只能有 1 个首发槽位。");
    }
    if (validEnemyActiveSlots.length === 0) {
      issues.push("请把 1 个已选择精灵的敌方槽位设为首发。");
    } else if (validEnemyActiveSlots.length > 1) {
      issues.push("敌方只能有 1 个首发槽位。");
    }

    issues.push(...duplicateIssues("己方", selfSlots), ...duplicateIssues("敌方", enemySlots));

    const elves: LineupElfInput[] = [
      ...completeSelfSlots.map(({ slot }) => ({
        side: "self" as const,
        bloodline: slot.bloodline,
        elf_id: slot.elf_id,
        build_id: slot.build_id,
        source_preset_id: slot.source_preset_id,
        is_active_elf: slot.active,
      })),
      ...completeEnemySlots.map(({ slot }) => ({
        side: "enemy" as const,
        bloodline: slot.bloodline,
        elf_id: slot.elf_id,
        is_active_elf: slot.active,
      })),
    ];

    return {
      issues,
      elves,
      selfActiveElfId: validSelfActiveSlots[0]?.slot.elf_id,
      enemyActiveElfId: validEnemyActiveSlots[0]?.slot.elf_id,
    };
  };

  const submitAndStartBattle = useMutation({
    mutationFn: async () => {
      if (!battleId) throw new Error("缺少 battle_id");
      const preparation = validatePreparation();
      if (preparation.issues.length > 0) {
        throw new Error(`准备阶段必做项未完成：${preparation.issues.join("；")}`);
      }
      await api.battles.setupLineup(battleId, {
        elves: preparation.elves, self_resonance: selfMagic, enemy_resonance: enemyMagic,
      });
      return api.battles.start(battleId, {
        self_active_elf_id: preparation.selfActiveElfId,
        enemy_active_elf_id: preparation.enemyActiveElfId,
      });
    },
    onError: (error) => toast(`提交阵容失败：${error.message}`, "error"),
    onSuccess: (started) => {
      saveDraft(battleId, null);
      queryClient.setQueryData(["battle", battleId], started);
      queryClient.invalidateQueries({ queryKey: ["battles"] });
      queryClient.invalidateQueries({ queryKey: ["battle-state", battleId] });
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate"] });
      const store = useAppStore.getState();
      if (store.currentBattleId === battleId) {
        store.addRecentBattle(started);
        navigate("/battle");
      }
    },
  });

  const handleSubmitAndStart = () => {
    const preparation = validatePreparation();
    if (preparation.issues.length > 0) {
      submitAndStartBattle.reset();
      setShowIssues(true);
      toast(preparationRequiredMessage(preparation.issues), "error");
      return;
    }
    submitAndStartBattle.reset();
    setShowIssues(false);
    submitAndStartBattle.mutate();
  };

  const applySelfTeamPreset = (preset: TeamPresetOut) => {
    if (!preset.slots.length || preset.slots.some((slot) => !slot.build_id)) {
      toast("这支配队没有完整的己方配置，请先编辑配队。当前阵容已保留。", "error");
      return;
    }
    setEditingSelf(null);
    setSelfPreset(preset.preset_id);
    const next = Array.from({ length: 6 }, (_, index) => {
      const slot = preset.slots.find((item) => item.slot_index === index);
      return {
        build_id: slot?.build_id ?? "",
        source_preset_id: slot ? preset.preset_id : undefined,
        elf_id: slot?.elf_id ?? "",
        bloodline: slot?.bloodline,
        active: index === 0 && Boolean(slot?.build_id),
      };
    });
    if (!next.some((slot) => slot.active)) {
      const firstFilledIndex = next.findIndex((slot) => slot.build_id && slot.elf_id);
      if (firstFilledIndex >= 0) next[firstFilledIndex].active = true;
    }
    setSelfSlots(next);
    setSelfMagic(preset.resonance ?? undefined);
  };

  const applyEnemyTeamPreset = (preset: TeamPresetOut) => {
    if (!preset.slots.length) {
      toast("这支配队没有精灵，当前阵容已保留。", "error");
      return;
    }
    setEditingEnemy(null);
    setEnemyPreset(preset.preset_id);
    const next = Array.from({ length: 6 }, (_, index) => {
      const slot = preset.slots.find((item) => item.slot_index === index);
      return {
        elf_id: slot?.elf_id ?? "",
        bloodline: slot?.bloodline,
        active: index === 0 && Boolean(slot?.elf_id),
      };
    });
    if (!next.some((slot) => slot.active)) {
      const firstFilledIndex = next.findIndex((slot) => slot.elf_id);
      if (firstFilledIndex >= 0) next[firstFilledIndex].active = true;
    }
    setEnemySlots(next);
    setEnemyMagic(preset.resonance ?? undefined);
  };

  const applyRecognizedEnemy = (slotIndex: number, elf: EnemyAvatarMatchedElfOut) => {
    setEnemyPreset("");
    setEditingEnemy(null);
    setEnemySlots((current) =>
      current.map((slot, index) =>
        index === slotIndex
          ? {
              ...slot,
              elf_id: elf.elf_id,
              bloodline: slot.elf_id === elf.elf_id ? slot.bloodline : undefined,
              active: slot.active || !current.some((item) => item.active),
            }
          : slot,
      ),
    );
  };

  const applyTopRecognitionCandidates = () => {
    if (!recognitionResult) return;
    setEnemyPreset("");
    setEditingEnemy(null);
    const next = [...enemySlots];
    recognitionResult.slots.forEach((slot) => {
      const matched = slot.candidates[0]?.matched_elves[0];
      const index = slot.slot_index - 1;
      if (!matched || index < 0 || index >= next.length) return;
      next[index] = {
        ...next[index],
        elf_id: matched.elf_id,
        bloodline: next[index].elf_id === matched.elf_id ? next[index].bloodline : undefined,
      };
    });
    if (!next.some((slot) => slot.active)) {
      const firstFilledIndex = next.findIndex((slot) => slot.elf_id);
      if (firstFilledIndex >= 0) next[firstFilledIndex].active = true;
    }
    setEnemySlots(next);
  };

  const captureScreenFrame = async () => {
    setCaptureError(null);
    setRecognitionResult(null);
    if (!navigator.mediaDevices?.getDisplayMedia) {
      setCaptureError("当前浏览器不支持屏幕捕获，请改用上传截图。");
      return;
    }

    let stream: MediaStream | null = null;
    const oldOpacity = document.documentElement.style.opacity;
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      const video = document.createElement("video");
      video.srcObject = stream;
      video.muted = true;
      video.playsInline = true;
      await video.play();

      if (hidePageBeforeCapture) {
        document.documentElement.style.opacity = "0";
        await wait(600);
      }

      const width = video.videoWidth;
      const height = video.videoHeight;
      if (!width || !height) throw new Error("截图失败：未获取到有效画面尺寸");

      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext("2d");
      if (!context) throw new Error("截图失败：浏览器未能创建画布");
      context.drawImage(video, 0, 0, width, height);

      const file = await canvasToPngFile(canvas, "screen-capture.png");
      const url = URL.createObjectURL(file);
      setScreenCapture({ file, url, width, height });
      setCropSelection(null);
      setRecognitionFile(file);
    } catch (error) {
      setCaptureError(error instanceof Error ? error.message : "屏幕捕获已取消或失败");
    } finally {
      document.documentElement.style.opacity = oldOpacity;
      stream?.getTracks().forEach((track) => track.stop());
    }
  };

  const getCapturePoint = (event: MouseEvent<HTMLDivElement>) => {
    const image = capturePreviewRef.current;
    if (!image || !screenCapture) return null;
    const rect = image.getBoundingClientRect();
    const rawX = ((event.clientX - rect.left) / rect.width) * screenCapture.width;
    const rawY = ((event.clientY - rect.top) / rect.height) * screenCapture.height;
    return {
      x: Math.max(0, Math.min(screenCapture.width, rawX)),
      y: Math.max(0, Math.min(screenCapture.height, rawY)),
    };
  };

  const startCropDrag = (event: MouseEvent<HTMLDivElement>) => {
    const point = getCapturePoint(event);
    if (!point) return;
    setCropDragStart(point);
    setCropSelection({ x: point.x, y: point.y, width: 0, height: 0 });
  };

  const updateCropDrag = (event: MouseEvent<HTMLDivElement>) => {
    if (!cropDragStart) return;
    const point = getCapturePoint(event);
    if (!point) return;
    setCropSelection({
      x: Math.min(cropDragStart.x, point.x),
      y: Math.min(cropDragStart.y, point.y),
      width: Math.abs(point.x - cropDragStart.x),
      height: Math.abs(point.y - cropDragStart.y),
    });
  };

  const recognizeCapturedImage = async (useSelection: boolean) => {
    if (!screenCapture) return;
    setCaptureError(null);
    try {
      let file = screenCapture.file;
      const shouldCrop =
        useSelection && cropSelection && cropSelection.width >= 16 && cropSelection.height >= 16;

      if (shouldCrop) {
        const image = await loadImage(screenCapture.url);
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(cropSelection.width);
        canvas.height = Math.round(cropSelection.height);
        const context = canvas.getContext("2d");
        if (!context) throw new Error("裁剪失败：浏览器未能创建画布");
        context.drawImage(
          image,
          cropSelection.x,
          cropSelection.y,
          cropSelection.width,
          cropSelection.height,
          0,
          0,
          canvas.width,
          canvas.height,
        );
        file = await canvasToPngFile(canvas, "game-window-crop.png");
      }

      setRecognitionFile(file);
      recognizeEnemyLineup.mutate(file);
    } catch (error) {
      setCaptureError(error instanceof Error ? error.message : "裁剪截图失败");
    }
  };

  const clearDraft = async () => {
    if (!await confirm({
      title: "清空本场阵容？",
      description: "清空双方已选槽位和首发，已保存的配置和配队仍会保留。",
      confirmText: "清空阵容",
      danger: true,
    })) return;
    const empty = emptyDraft();
    setSelfMagic(undefined);
    setEnemyMagic(undefined);
    setSelfSlots(empty.selfSlots);
    setSelfPreset("");
    setEnemyPreset("");
    setEditingSelf(null);
    setEditingEnemy(null);
    setEnemySlots(empty.enemySlots);
    setShowIssues(false);
    submitAndStartBattle.reset();
  };
  const preparationIssues = showIssues ? validatePreparation().issues : [];
  const selfCount = selfSlots.filter(isSelfSlotComplete).length;
  const enemyCount = enemySlots.filter(isEnemySlotComplete).length;
  const selfLead = selfSlots.find((slot) => slot.active);
  const selfLeadName = selfLead && resolveBuild(selfLead)?.elf_name;
  const enemyLeadId = enemySlots.find((slot) => slot.active)?.elf_id;
  const enemyLead = useQuery({
    queryKey: ["elf", enemyLeadId],
    queryFn: () => api.elves.get(enemyLeadId!),
    enabled: Boolean(enemyLeadId),
    retry: false,
  });
  const submitButton = (
    <Button disabled={submitAndStartBattle.isPending} onClick={handleSubmitAndStart}>
      {submitAndStartBattle.isPending ? "正在开战…" : "提交阵容并进入战斗"}
    </Button>
  );

  return (
    <fieldset className="min-w-0 space-y-4" disabled={submitAndStartBattle.isPending}>
      <div className="sticky top-12 z-20 flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3 shadow-sm">
        <div className="flex-1 text-sm" aria-live="polite">
          <div className="flex flex-wrap gap-x-5 gap-y-1 font-semibold">
            <span className="inline-flex items-center gap-1.5">
              {selfLead && <Crown aria-hidden className="h-4 w-4 fill-amber-400 text-amber-700 dark:text-amber-300" />}
              己方 {selfCount}/6 · {leadText(selfSlots, selfLeadName)}
            </span>
            <span className="inline-flex items-center gap-1.5">
              {enemyLeadId && <Crown aria-hidden className="h-4 w-4 fill-amber-400 text-amber-700 dark:text-amber-300" />}
              敌方 {enemyCount}/6 · {leadText(enemySlots, enemyLead.data?.elf_name)}
            </span>
          </div>
          <div className={canSaveDraft ? "mt-1 text-xs text-muted-foreground" : "mt-1 text-xs text-warning"}>
            {!canSaveDraft ? "无法暂存阵容，请勿刷新或离开页面。" : selfCount + enemyCount ?
              "本标签页已暂存阵容，开战后清除。请核对双方首发。" : "双方各选至少 1 只精灵，第一只自动设为首发，可随时更改。"}
          </div>
        </div>
        <Button variant="ghost" size="sm" disabled={!selfCount && !enemyCount && !selfMagic && !enemyMagic} onClick={clearDraft}>清空阵容</Button>
        {submitButton}
      </div>
      {builds.isError && <div role="alert">己方配置读取失败 <Button onClick={() => builds.refetch()}>重新读取</Button></div>}
      <Card>
        <CardHeader>
          <CardTitle>配队快速填充</CardTitle>
          <CardDescription>选择配队可一次填入整队，也可以在下方逐只添加。标有“配队保留”的成员沿用删除前的配置。</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4 md:grid-cols-2">
          <div>
            <label className="text-sm font-medium">己方配队</label>
            <Select
              aria-label="己方配队"
              value={selfPreset}
              onChange={(event) => {
                const preset = selfTeamPresets.data?.find((item) => item.preset_id === event.target.value);
                if (preset) applySelfTeamPreset(preset);
              }}
            >
              <option disabled value="">{selfTeamPresets.isLoading ? "读取中…" : selfTeamPresets.data?.length ? "选择后填充己方阵容" : "暂无己方配队"}</option>
              {selfTeamPresets.data?.map((preset) => (
                <option key={preset.preset_id} value={preset.preset_id}>
                  {preset.preset_name} · {preset.slots.length} 只
                </option>
              ))}
            </Select>
            {selfTeamPresets.isError && <Button variant="ghost" onClick={() => selfTeamPresets.refetch()}>己方配队读取失败，点击重试</Button>}
          </div>
          <div>
            <label className="text-sm font-medium">敌方热门阵容</label>
            <Select
              aria-label="敌方热门阵容"
              value={enemyPreset}
              onChange={(event) => {
                const preset = enemyTeamPresets.data?.find((item) => item.preset_id === event.target.value);
                if (preset) applyEnemyTeamPreset(preset);
              }}
            >
              <option disabled value="">{enemyTeamPresets.isLoading ? "读取中…" : enemyTeamPresets.data?.length ? "选择后填充敌方阵容" : "暂无敌方配队"}</option>
              {enemyTeamPresets.data?.map((preset) => (
                <option key={preset.preset_id} value={preset.preset_id}>
                  {preset.preset_name} · {preset.slots.length} 只
                </option>
              ))}
            </Select>
            {enemyTeamPresets.isError && <Button variant="ghost" onClick={() => enemyTeamPresets.refetch()}>敌方配队读取失败，点击重试</Button>}
          </div>
          <MagicSelect label="己方共鸣" value={selfMagic} onChange={(value) => { setSelfMagic(value); setSelfPreset(""); }} />
          <MagicSelect label="敌方共鸣" value={enemyMagic} onChange={(value) => { setEnemyMagic(value); setEnemyPreset(""); }} />
          <p className="text-xs text-muted-foreground md:col-span-2">己方默认沿用配置血脉，可在开战前临时调整。未知共鸣和敌方血脉可在工作台确认。</p>
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 items-start gap-4 md:grid-cols-2">
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle>我方阵容 · {selfCount}/6</CardTitle>
            <CardDescription>选择已保存的配置，进入战斗时沿用培养和技能。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {visibleSlots(selfSlots).map(({ slot, index }) => {
              const selectedBuild = resolveBuild(slot);
              const filled = isSelfSlotComplete(slot);
              const editing = editingSelf === index;
              const change = (replacement: SelfSlot) => {
                setSelfSlots(replaceSlot(selfSlots, index, replacement));
                setSelfPreset("");
                setEditingSelf(null);
              };
              return (
                <div key={index} className={slotCardClass(slot.active)}>
                  {filled && <>
                    <SlotActions index={index} active={slot.active} editing={editing}
                      onEdit={() => setEditingSelf(editing ? null : index)}
                      onLead={() => {
                        setSelfPreset("");
                        setSelfSlots(selfSlots.map((item, i) => ({ ...item, active: i === index })));
                      }}
                      onClear={() => change({ build_id: "", elf_id: "", active: false })}
                    />
                    {selectedBuild ? <PreparationSelfSelection build={selectedBuild} /> :
                      builds.isLoading || selfTeamPresets.isLoading ? <p>读取配置中…</p> :
                        <p role="alert" className="text-sm text-warning">原配置不可用，请更换配置或清空此槽。</p>}
                  </>}
                  {(!filled || editing) && !builds.isError && (builds.isLoading ? <p>正在读取己方配置…</p> :
                    builds.data?.length ? <BuildSearchSelect builds={builds.data}
                      label={filled ? "更换己方配置" : `己方第 ${index + 1} 位`} resultsMode="focus"
                      onChange={(id, build) => change({
                        build_id: id, elf_id: build.elf_id, active: slot.active,
                        bloodline: slot.build_id === id ? slot.bloodline : undefined,
                      })} /> : <p className="text-sm text-muted-foreground">暂无可选配置，请先在己方配置页新建。</p>)}
                  {selectedBuild && <BloodlineSelect value={slot.bloodline} label="本场血脉"
                    placeholder={`沿用配置（${selectedBuild.bloodline ?? "待确认"}）`}
                    onChange={(bloodline) => change({ ...slot, bloodline })} />}
                </div>
              );
            })}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader>
            <CardTitle>敌方阵容 · {enemyCount}/6</CardTitle>
            <CardDescription>按名称或系别查找精灵，未知血脉可留空。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <details className="rounded-xl border border-dashed bg-raised/60 p-3">
              <summary className="cursor-pointer text-sm font-semibold">截图识别敌方阵容</summary>
              <div className="my-2">
                <div className="text-xs text-muted-foreground">
                  可上传图片，也可调用浏览器截屏。识别只生成每个槽位的 Top 候选；需要手动点击候选才会写入下方阵容。
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  className="max-w-xs"
                  type="file"
                  accept="image/*"
                  onChange={(event) => {
                    setRecognitionFile(event.target.files?.[0] ?? null);
                    setRecognitionResult(null);
                    setCaptureError(null);
                  }}
                />
                <Button
                  variant="outline"
                  disabled={!recognitionFile || recognizeEnemyLineup.isPending}
                  onClick={() => recognitionFile && recognizeEnemyLineup.mutate(recognitionFile)}
                >
                  {recognizeEnemyLineup.isPending ? "识别中..." : "识别敌方阵容"}
                </Button>
                <Button
                  variant="secondary"
                  disabled={!recognitionResult}
                  onClick={applyTopRecognitionCandidates}
                >
                  采用每槽首个可映射候选
                </Button>
              </div>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  disabled={recognizeEnemyLineup.isPending}
                  onClick={captureScreenFrame}
                >
                  截屏/选择游戏窗口
                </Button>
                <label className="flex items-center gap-1 text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={hidePageBeforeCapture}
                    onChange={(event) => setHidePageBeforeCapture(event.target.checked)}
                  />
                  捕获前临时隐藏本页面 0.6 秒
                </label>
                <span className="text-[11px] text-muted-foreground">
                  浏览器会弹出授权框；建议选择游戏窗口，若选择整个屏幕可在下方框选游戏区域。
                </span>
              </div>
              {captureError ? (
                <div className="mt-2 rounded-xl border border-warning/25 bg-warning/10 p-2 text-xs text-warning">
                  截屏提示：{captureError}
                </div>
              ) : null}
              {screenCapture ? (
                <div className="mt-3 rounded-xl border bg-raised/60 p-2">
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                    <div className="text-xs text-muted-foreground">
                      已捕获 {screenCapture.width}×{screenCapture.height}。按住鼠标在预览图上拖拽框选游戏界面。
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={recognizeEnemyLineup.isPending}
                        onClick={() => recognizeCapturedImage(false)}
                      >
                        识别整张截图
                      </Button>
                      <Button
                        size="sm"
                        disabled={
                          !cropSelection ||
                          cropSelection.width < 16 ||
                          cropSelection.height < 16 ||
                          recognizeEnemyLineup.isPending
                        }
                        onClick={() => recognizeCapturedImage(true)}
                      >
                        识别框选区域
                      </Button>
                    </div>
                  </div>
                  <div className="max-h-[360px] overflow-auto rounded-lg border bg-black">
                    <div
                      className="relative inline-block cursor-crosshair"
                      onMouseDown={startCropDrag}
                      onMouseMove={updateCropDrag}
                      onMouseUp={() => setCropDragStart(null)}
                      onMouseLeave={() => setCropDragStart(null)}
                    >
                      <img
                        ref={capturePreviewRef}
                        src={screenCapture.url}
                        alt="屏幕捕获预览"
                        draggable={false}
                        className="block max-h-[360px] max-w-full select-none object-contain"
                      />
                      {cropSelection && cropSelection.width > 0 && cropSelection.height > 0 ? (
                        <div
                          className="pointer-events-none absolute border-2 border-info bg-info/20"
                          style={{
                            left: `${(cropSelection.x / screenCapture.width) * 100}%`,
                            top: `${(cropSelection.y / screenCapture.height) * 100}%`,
                            width: `${(cropSelection.width / screenCapture.width) * 100}%`,
                            height: `${(cropSelection.height / screenCapture.height) * 100}%`,
                          }}
                        />
                      ) : null}
                    </div>
                  </div>
                </div>
              ) : null}
              {recognizeEnemyLineup.error ? (
                <div className="mt-2 rounded-xl border border-destructive/25 bg-destructive/10 p-2 text-xs text-destructive">
                  识别失败：{recognizeEnemyLineup.error.message}
                </div>
              ) : null}
              {recognitionResult ? (
                <div className="mt-3 space-y-2">
                  <div className="text-xs text-muted-foreground">
                    截图尺寸 {recognitionResult.source_image_size[0]}×{recognitionResult.source_image_size[1]}，
                    模板 {recognitionResult.icon_template_count} 个。请逐槽确认，Top1 不一定总是正确。
                  </div>
                  {recognitionResult.warnings.map((warning) => (
                    <div key={warning} className="rounded-lg bg-warning/10 px-2 py-1 text-xs text-warning">
                      {warning}
                    </div>
                  ))}
                  {recognitionResult.debug_artifacts ? (
                    <div className="rounded-xl border bg-raised/60 p-2">
                      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <div className="text-xs font-semibold">识别调试图</div>
                          <div className="text-[11px] text-muted-foreground">
                            运行 ID {recognitionResult.debug_artifacts.run_id.slice(0, 8)}；约 {Math.round(recognitionResult.debug_artifacts.expires_after_seconds / 3600)} 小时后由后续请求清理。
                          </div>
                        </div>
                        <div className="flex flex-wrap gap-2 text-[11px]">
                          <a className="text-info underline" href={recognitionResult.debug_artifacts.annotated_image_url} target="_blank" rel="noreferrer">打开框选图</a>
                          <a className="text-info underline" href={recognitionResult.debug_artifacts.contact_sheet_url} target="_blank" rel="noreferrer">打开总览图</a>
                        </div>
                      </div>
                      <div className="grid gap-2 md:grid-cols-2">
                        <a href={recognitionResult.debug_artifacts.annotated_image_url} target="_blank" rel="noreferrer" className="block rounded-lg border bg-raised/60 p-2">
                          <div className="mb-1 text-[11px] font-medium">整图框选</div>
                          <img src={recognitionResult.debug_artifacts.annotated_image_url} alt="识别框选图" className="max-h-56 w-full rounded object-contain" />
                        </a>
                        <a href={recognitionResult.debug_artifacts.contact_sheet_url} target="_blank" rel="noreferrer" className="block rounded-lg border bg-raised/60 p-2">
                          <div className="mb-1 text-[11px] font-medium">TopK 总览</div>
                          <img src={recognitionResult.debug_artifacts.contact_sheet_url} alt="识别候选总览图" className="max-h-56 w-full rounded object-contain" />
                        </a>
                      </div>
                      <div className="mt-2 grid gap-2 md:grid-cols-2 xl:grid-cols-3">
                        {recognitionResult.debug_artifacts.slots.map((debugSlot) => (
                          <div key={debugSlot.slot_index} className="rounded-lg border bg-raised/60 p-2">
                            <div className="mb-1 flex items-center justify-between text-[11px] font-medium">
                              <span>槽位 {debugSlot.slot_index} 抄像检查</span>
                              <span className="flex gap-2 font-normal">
                                <a className="text-info underline" href={debugSlot.crop_url} target="_blank" rel="noreferrer">裁剪</a>
                                <a className="text-info underline" href={debugSlot.detail_url} target="_blank" rel="noreferrer">详情</a>
                                <a className="text-info underline" href={debugSlot.top5_url} target="_blank" rel="noreferrer">TopK</a>
                              </span>
                            </div>
                            <a href={debugSlot.detail_url} target="_blank" rel="noreferrer">
                              <img src={debugSlot.detail_url} alt={`槽位 ${debugSlot.slot_index} 头像识别详情`} className="max-h-48 w-full rounded object-contain" />
                            </a>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}
                  <div className="grid gap-2">
                    {recognitionResult.slots.map((slot) => (
                      <div key={slot.slot_index} className="rounded-xl border bg-raised/60 p-2">
                        <div className="mb-2 flex items-center justify-between">
                          <span className="text-xs font-semibold">槽位 {slot.slot_index}</span>
                          <span className="text-[11px] text-muted-foreground">
                            {slot.location_method} · 定位 {slot.location_confidence.toFixed(2)} · 框 ({slot.box.x1},{slot.box.y1})-({slot.box.x2},{slot.box.y2})
                          </span>
                        </div>
                        <div className="space-y-2">
                          {slot.candidates.map((candidate, candidateIndex) => (
                            <div key={`${slot.slot_index}-${candidate.file_name}`} className="rounded-lg border bg-raised/60 p-2">
                              <div className="flex items-center gap-2">
                                <AvatarImage
                                  src={candidate.icon_url}
                                  alt={candidate.elf_name}
                                  fallback={candidate.elf_name}
                                  className="h-10 w-10 rounded-full"
                                />
                                <div className="min-w-0 flex-1">
                                  <div className="truncate text-xs font-semibold">
                                    Top{candidateIndex + 1} {candidate.dex_no} {candidate.elf_name}
                                  </div>
                                  <div className="text-[11px] text-muted-foreground">
                                    综合 {candidate.score.toFixed(3)} · {candidate.confidence_level}
                                  </div>
                                </div>
                              </div>
                              <div className="mt-2 flex flex-wrap gap-1">
                                {candidate.matched_elves.length > 0 ? (
                                  candidate.matched_elves.map((elf) => (
                                    <Button
                                      key={elf.elf_id}
                                      size="sm"
                                      variant="outline"
                                      onClick={() => applyRecognizedEnemy(slot.slot_index - 1, elf)}
                                    >
                                      采用：{elf.elf_name}
                                    </Button>
                                  ))
                                ) : (
                                  <span className="text-[11px] text-warning">该候选暂未映射到数据库</span>
                                )}
                              </div>
                              {candidate.related_forms && candidate.related_forms.length > 0 ? (
                                <div className="mt-1 text-[11px] text-muted-foreground">
                                  已保留局内形态提示：
                                  {candidate.related_forms.map((elf) => elf.elf_name).join("、")}
                                  ；准备阶段不会自动采用。
                                </div>
                              ) : null}
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </details>
            {visibleSlots(enemySlots).map(({ slot, index }) => {
              const filled = isEnemySlotComplete(slot);
              const editing = editingEnemy === index;
              const change = (replacement: EnemySlot) => {
                setEnemySlots(replaceSlot(enemySlots, index, replacement));
                setEnemyPreset("");
                setEditingEnemy(null);
              };
              return (
                <div key={index} className={slotCardClass(slot.active)}>
                  {filled && <>
                    <SlotActions index={index} active={slot.active} editing={editing}
                      onEdit={() => setEditingEnemy(editing ? null : index)}
                      onLead={() => {
                        setEnemyPreset("");
                        setEnemySlots(enemySlots.map((item, i) => ({ ...item, active: i === index })));
                      }}
                      onClear={() => change({ elf_id: "", active: false })}
                    />
                    <PreparationEnemySelection slot={slot} />
                  </>}
                  {(!filled || editing) && <ElfSearchSelect
                    label={filled ? "更换敌方精灵" : `敌方第 ${index + 1} 位`} resultsMode="focus"
                    onChange={(id) => change({
                      elf_id: id, active: slot.active,
                      bloodline: slot.elf_id === id ? slot.bloodline : undefined,
                    })} />}
                  {filled && <BloodlineSelect value={slot.bloodline}
                    onChange={(bloodline) => change({ ...slot, bloodline })} />}
                </div>
              );
            })}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardContent className="space-y-3 pt-5">
          <div className="flex items-center justify-between gap-4">
            <div className="text-sm text-muted-foreground">
              阵容提交后，后端会初始化敌方面板估计档案。战斗开始后后端不允许直接重录阵容，应走后续纠错流程。
            </div>
            {submitButton}
          </div>
          <div className="rounded-xl border border-warning/25 bg-warning/10 p-3 text-xs text-warning">
            准备阶段必做项：选择当前战斗；己方至少 1 个完整配置；敌方至少 1 只精灵；双方各设置 1 个有效首发。
            缺项时点击提交会弹窗列出具体问题。
          </div>
          {preparationIssues.length > 0 ? (
            <div className="rounded-xl border border-destructive/25 bg-destructive/10 p-3 text-sm text-destructive">
              <div className="font-semibold">提交前请先完成：</div>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {preparationIssues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </CardContent>
      </Card>
      {submitAndStartBattle.error ? (
        <div className="rounded-xl border border-destructive/25 bg-destructive/10 p-3 text-sm text-destructive">
          提交失败：{String(submitAndStartBattle.error.message ?? "unknown error")}
        </div>
      ) : null}
    </fieldset>
  );
}

function SlotActions({ index, active, editing, onEdit, onLead, onClear }: {
  index: number;
  active: boolean;
  editing: boolean;
  onEdit: () => void;
  onLead: () => void;
  onClear: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <span className="text-xs font-medium">第 {index + 1} 位</span>
        {active ? (
          <span className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-amber-400 px-3 text-sm font-bold text-amber-950 shadow-sm">
            <Crown aria-hidden className="h-4 w-4 fill-current" />当前首发
          </span>
        ) : (
          <Button variant="outline" size="sm" onClick={onLead}
            className="h-9 gap-1.5 border-amber-500 bg-amber-400/10 text-sm font-semibold text-amber-900 hover:border-amber-500 hover:bg-amber-300 hover:text-amber-950 dark:text-amber-300 dark:hover:text-amber-950">
            <Crown aria-hidden className="h-4 w-4" />设为首发
          </Button>
        )}
      </div>
      <div className="ml-auto flex items-center">
        <Button variant="ghost" size="sm" className="px-2" onClick={onEdit}>{editing ? "取消更换" : "更换"}</Button>
        <Button variant="ghost" size="sm" className="px-2" onClick={onClear}>清空此槽</Button>
      </div>
    </div>
  );
}

function PreparationSelfSelection({ build }: { build: BuildSummary }) {
  const name = build.elf_name ?? compactId(build.elf_id);
  const elements = parseElementTypes(build.element_types_json);
  return (
    <div className="mt-2 flex items-center gap-3 rounded-xl border bg-raised/60 p-2">
      <AvatarImage src={build.avatar} alt={name} fallback={name} className="h-12 w-12" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-semibold">{name} {build.retained && <Badge variant="outline">配队保留</Badge>}</div>
        <div className="truncate text-xs text-muted-foreground">
          {build.build_name ? `${build.build_name} · ` : ""}
          {elements.length > 0 ? elementTypeNames(elements) : "未知系别"}
        </div>
      </div>
    </div>
  );
}

function PreparationEnemySelection({ slot }: { slot: EnemySlot }) {
  const elf = useQuery({
    queryKey: ["elf", slot.elf_id],
    queryFn: () => api.elves.get(slot.elf_id),
    enabled: Boolean(slot.elf_id),
    retry: false,
  });
  if (elf.isError) return <div role="alert">精灵读取失败，请重新选择或清空此槽。</div>;
  const name = elf.data?.elf_name ?? "读取中…";
  const elements = parseElementTypes(elf.data?.element_types_json);
  return (
    <div className="mb-2 flex items-center gap-3 rounded-xl border bg-raised/60 p-2">
      <AvatarImage src={elf.data?.avatar} alt={name} fallback={name} className="h-12 w-12" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-semibold">{name}</div>
        <div className="truncate text-xs text-muted-foreground">
          {elements.length > 0 ? elementTypeNames(elements) : compactId(slot.elf_id)}
        </div>
      </div>
    </div>
  );
}
