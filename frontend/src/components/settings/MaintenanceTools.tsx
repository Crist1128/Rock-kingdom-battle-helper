import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type {
  ProjectDataBootstrapStatus,
  RocomCheckResponse,
  RocomDataUpdateAccepted,
  RocomDataUpdateJobStatus,
  RocomJobProgress,
  StaticSkillRuleSyncResponse,
} from "@/types/api";
import { api } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useConfirm } from "@/components/ui/confirm";
import RuleTuningPanel from "./RuleTuningPanel";
import { ErrorBox, InfoMini, getApiErrorText, toNumber, formatBytes } from "./shared";

const tools = ["爬虫调试", "本地 JSON", "技能与状态", "赛季培养", "任务记录", "赛季调参"] as const;

export default function MaintenanceTools({ adminToken }: { adminToken: string }) {
  const [tool, setTool] = useState<typeof tools[number]>(tools[0]);
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  // 静态数据更新表单状态。
  const [checkLimit, setCheckLimit] = useState("0");
  const [checkPreviewLimit, setCheckPreviewLimit] = useState("50");
  const [syncLimit, setSyncLimit] = useState("0");
  const [syncDelay, setSyncDelay] = useState("1.5");
  const [syncDataVersion, setSyncDataVersion] = useState("");
  const [syncForce, setSyncForce] = useState(false);
  const [syncWithImages, setSyncWithImages] = useState(false);
  const [syncWriteArtifacts, setSyncWriteArtifacts] = useState(true);
  const [syncUpdateMode, setSyncUpdateMode] = useState<"incremental" | "full" | "new_only">("incremental");
  const [localCleanedDir, setLocalCleanedDir] = useState("");
  const [localDataVersion, setLocalDataVersion] = useState("");
  const [localUpdateMode, setLocalUpdateMode] = useState<"full" | "incremental">("incremental");
  const [bootstrapCleanedDir, setBootstrapCleanedDir] = useState("");
  const [bootstrapDataVersion, setBootstrapDataVersion] = useState("");
  const [lastCheckResult, setLastCheckResult] = useState<RocomCheckResponse | null>(null);
  const [lastAcceptedJob, setLastAcceptedJob] = useState<RocomDataUpdateAccepted | null>(null);
  const [staticRuleCheckLimit, setStaticRuleCheckLimit] = useState("100");
  const [staticRuleSearch, setStaticRuleSearch] = useState("");
  const [lastStaticRuleResult, setLastStaticRuleResult] =
    useState<StaticSkillRuleSyncResponse | null>(null);
  const [selectedStaticRuleSkillIds, setSelectedStaticRuleSkillIds] = useState<string[]>([]);
  const dataUpdateJobs = useQuery({
    queryKey: ["data-updates", "rocom", "jobs", Boolean(adminToken)],
    queryFn: () => api.adminDataUpdates.listRocomJobs(adminToken || undefined),
    refetchInterval: (query) => {
      const jobs = query.state.data as RocomDataUpdateJobStatus[] | undefined;
      return jobs?.some((job) => job.status === "queued" || job.status === "running") ? 1000 : false;
    },
  });

  const bootstrapStatus = useQuery({
    enabled: tool === tools[1],
    queryKey: ["data-updates", "bootstrap", "status", bootstrapCleanedDir, Boolean(adminToken)],
    queryFn: () =>
      api.adminDataUpdates.bootstrapStatus(
        { cleaned_dir: emptyToNull(bootstrapCleanedDir) },
        adminToken || undefined,
      ),
  });

  const runningJob = useMemo(
    () => dataUpdateJobs.data?.find((job) => job.status === "queued" || job.status === "running"),
    [dataUpdateJobs.data],
  );

  const refreshRuleQueries = async () => {
    // 后台任务在完成时再次刷新数据包统计。
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["data-packages"] }),
      queryClient.invalidateQueries({ queryKey: ["elves"] }),
      queryClient.invalidateQueries({ queryKey: ["skills"] }),
      queryClient.invalidateQueries({ queryKey: ["effects"] }),
      queryClient.invalidateQueries({ queryKey: ["natures"] }),
      queryClient.invalidateQueries({ queryKey: ["player-builds"] }),
      queryClient.invalidateQueries({ queryKey: ["data-updates", "rocom", "jobs"] }),
      queryClient.invalidateQueries({ queryKey: ["data-updates", "bootstrap"] }),
    ]);
  };

  const checkMutation = useMutation({
    mutationFn: () =>
      api.adminDataUpdates.checkRocom(
        {
          limit: toNumber(checkLimit, 0),
          include_new_elves_limit: toNumber(checkPreviewLimit, 50),
        },
        adminToken || undefined,
      ),
    onSuccess: (result) => setLastCheckResult(result),
  });

  const syncMutation = useMutation({
    mutationFn: async (commit: boolean) => {
      const check = await api.adminDataUpdates.checkRocom(
        {
          limit: 0,
          include_new_elves_limit: 50,
        },
        adminToken || undefined,
      );
      setLastCheckResult(check);
      if (syncUpdateMode === "new_only" && check.new_elf_count === 0) {
        throw new Error("远程检查没有发现新增精灵，已取消“只更新新增”任务。");
      }
      return api.adminDataUpdates.syncRocom(
        {
          commit,
          force: syncForce,
          limit: toNumber(syncLimit, 0),
          delay: toNumber(syncDelay, 1.5),
          with_images: syncWithImages,
          data_version: emptyToNull(syncDataVersion),
          write_artifacts: syncWriteArtifacts,
          refresh_static: syncUpdateMode === "full",
          update_mode: syncUpdateMode,
        },
        adminToken || undefined,
      );
    },
    onSuccess: async (result) => {
      setLastAcceptedJob(result);
      await refreshRuleQueries();
    },
  });

  const bootstrapLocalMutation = useMutation({
    mutationFn: (commit: boolean) =>
      api.adminDataUpdates.bootstrapImportLocal(
        {
          cleaned_dir: emptyToNull(bootstrapCleanedDir),
          commit,
          data_version: emptyToNull(bootstrapDataVersion),
        },
        adminToken || undefined,
      ),
    onSuccess: async (result) => {
      setLastAcceptedJob(result);
      await refreshRuleQueries();
    },
  });

  const importLocalMutation = useMutation({
    mutationFn: (commit: boolean) =>
      api.adminDataUpdates.importLocalRocom(
        {
          cleaned_dir: emptyToNull(localCleanedDir),
          commit,
          data_version: emptyToNull(localDataVersion),
          refresh_static: localUpdateMode === "full",
          update_mode: localUpdateMode,
        },
        adminToken || undefined,
      ),
    onSuccess: async (result) => {
      setLastAcceptedJob(result);
      await refreshRuleQueries();
    },
  });

  const staticRuleCheckMutation = useMutation({
    mutationFn: () =>
      api.adminDataUpdates.checkStaticSkillRules(
        { limit: toNumber(staticRuleCheckLimit, 100), q: emptyToNull(staticRuleSearch) },
        adminToken || undefined,
      ),
    onSuccess: (result) => {
      setLastStaticRuleResult(result);
      setSelectedStaticRuleSkillIds(result.pending_items.map((item) => item.skill_id));
    },
  });

  const staticRuleSyncMutation = useMutation({
    mutationFn: (payload: { commit: boolean; skillIds: string[] | null }) =>
      api.adminDataUpdates.syncStaticSkillRules(
        {
          commit: payload.commit,
          skill_ids: payload.skillIds,
          q: payload.skillIds ? null : emptyToNull(staticRuleSearch),
        },
        adminToken || undefined,
      ),
    onSuccess: async (result) => {
      setLastStaticRuleResult(result);
      setSelectedStaticRuleSkillIds(result.pending_items.map((item) => item.skill_id));
      await refreshRuleQueries();
    },
  });

  const checkError = getApiErrorText(checkMutation.error);
  const syncError = getApiErrorText(syncMutation.error);
  const bootstrapError = getApiErrorText(bootstrapLocalMutation.error ?? bootstrapStatus.error);
  const importLocalError = getApiErrorText(importLocalMutation.error);
  const staticRuleCheckError = getApiErrorText(staticRuleCheckMutation.error);
  const staticRuleSyncError = getApiErrorText(staticRuleSyncMutation.error);
  const dataJobsError = getApiErrorText(dataUpdateJobs.error);
  const syncLimitedRefreshCommitBlocked = syncUpdateMode === "full" && toNumber(syncLimit, 0) > 0;
  const pendingStaticRuleSkillCount = lastStaticRuleResult?.pending_skill_count ?? 0;
  const pendingStaticRuleEffectCount = lastStaticRuleResult?.pending_effect_count ?? 0;
  const canSyncSelectedStaticRules =
    selectedStaticRuleSkillIds.length > 0
    || (pendingStaticRuleSkillCount === 0 && pendingStaticRuleEffectCount > 0);
  const selectedStaticRulePayload =
    selectedStaticRuleSkillIds.length > 0 ? selectedStaticRuleSkillIds : null;

  const trackedJob = dataUpdateJobs.data?.find(job => job.job_id === lastAcceptedJob?.job_id);
  const visibleJob = runningJob ?? trackedJob;
  useEffect(() => {
    if (trackedJob?.status === "succeeded") {
      void queryClient.invalidateQueries();
    }
  }, [trackedJob?.job_id, trackedJob?.status, queryClient]);

  async function confirmWrite(label: string, submit: () => void) {
    if (await confirm({
      title: label,
      description: "此调试入口会直接更新本机数据库，不创建自动备份。请先检查试运行结果并保存个人备份。",
      confirmText: "确认写入",
      danger: true,
    })) submit();
  }

  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap gap-1 rounded-xl bg-muted/50 p-1">
        {tools.map(name => (
          <Button key={name} size="sm" className="flex-auto" variant={tool === name ? "secondary" : "ghost"}
            aria-pressed={tool === name} onClick={() => setTool(name)}>
            {name}
          </Button>
        ))}
      </div>
      {tool !== tools[5] && dataJobsError && <ErrorBox text={dataJobsError} />}
      {tool === tools[5] && <RuleTuningPanel adminToken={adminToken} />}
      {tool !== tools[4] && tool !== tools[5] && visibleJob && (
        <RocomJobCard job={visibleJob} />
      )}
      {tool === tools[0] && <>
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="font-semibold">检查 BWIKI 是否有新增精灵</h3>
              <p className="mt-1 text-sm text-muted-foreground">只解析图鉴列表，不抓取详情、不写库；适合快速判断是否需要同步。</p>
            </div>
            <Button onClick={() => checkMutation.mutate()} disabled={checkMutation.isPending}>
              {checkMutation.isPending ? "检查中..." : "检查更新"}
            </Button>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <label className="space-y-1">
              <span className="text-sm font-medium">检查前 N 条</span>
              <Input
                value={checkLimit}
                placeholder="0 = 全量"
                onChange={(event) => setCheckLimit(event.target.value.replace(/[^0-9]/g, ""))}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">新增精灵预览上限</span>
              <Input
                value={checkPreviewLimit}
                placeholder="默认 50"
                onChange={(event) => setCheckPreviewLimit(event.target.value.replace(/[^0-9]/g, ""))}
              />
            </label>
          </div>
          {checkError ? <ErrorBox text={checkError} /> : null}
          {lastCheckResult ? <RocomCheckResultPanel result={lastCheckResult} /> : null}
        </section>
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div>
            <h3 className="font-semibold">BWIKI 图鉴与项目规则</h3>
            <p className="mt-1 text-sm text-muted-foreground">
              精灵基础资料和头像取自 NRC，已有精灵沿用原 ID 和 rocom 技能池。新形态从 NRC 补抓技能。进化链仅在单独同步时更新。
            </p>
          </div>
          <div className="grid gap-3 md:grid-cols-3">
            <label className="space-y-1">
              <span className="text-sm font-medium">同步前 N 条</span>
              <Input
                value={syncLimit}
                placeholder="0 = 全量"
                onChange={(event) => setSyncLimit(event.target.value.replace(/[^0-9]/g, ""))}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">请求间隔秒</span>
              <Input
                value={syncDelay}
                placeholder="默认 1.5"
                onChange={(event) => setSyncDelay(event.target.value.replace(/[^0-9.]/g, ""))}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">data_version</span>
              <Input
                value={syncDataVersion}
                placeholder="可选，例如 rocom_bwiki_20260516"
                onChange={(event) => setSyncDataVersion(event.target.value)}
              />
            </label>
          </div>
          <div className="flex flex-wrap gap-4 text-sm">
            <label className="inline-flex items-center gap-2">
              <input type="checkbox" checked={syncForce} onChange={(event) => setSyncForce(event.target.checked)} />
              强制重爬已缓存精灵
            </label>
            <label className="inline-flex items-center gap-2">
              <input type="checkbox" checked={syncWithImages} onChange={(event) => setSyncWithImages(event.target.checked)} />
              额外下载技能和属性等图标（精灵头像自动下载）
            </label>
            <label className="inline-flex items-center gap-2">
              <input
                type="checkbox"
                checked={syncWriteArtifacts}
                onChange={(event) => setSyncWriteArtifacts(event.target.checked)}
              />
              写 raw / cleaned 文件
            </label>
          </div>
          <div className="space-y-2 rounded-2xl border border-border/80 bg-raised/70 p-4 text-sm">
            <div className="font-medium">远程更新模式</div>
            <label className="flex items-start gap-2">
              <input
                type="radio"
                name="sync-update-mode"
                checked={syncUpdateMode === "incremental"}
                onChange={() => setSyncUpdateMode("incremental")}
              />
              <span>增量写入会更新已有数据，保留远端缺失的记录。</span>
            </label>
            <label className="flex items-start gap-2">
              <input
                type="radio"
                name="sync-update-mode"
                checked={syncUpdateMode === "full"}
                onChange={() => setSyncUpdateMode("full")}
              />
              <span>全量刷新：会软删除本次数据集中缺失的 rocom 静态项，确认数据源完整后再用。</span>
            </label>
            <label className="flex items-start gap-2">
              <input
                type="radio"
                name="sync-update-mode"
                checked={syncUpdateMode === "new_only"}
                onChange={() => setSyncUpdateMode("new_only")}
              />
              <span>只更新新增：先检查远程，只抓取本地还没有的新增精灵，不软删除旧数据。</span>
            </label>
          </div>
          {syncLimitedRefreshCommitBlocked ? (
            <div className="rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
              全量提交不能和“同步前 N 条”同时使用；请把同步前 N 条改为 0 后再提交。
            </div>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => syncMutation.mutate(false)}
              disabled={Boolean(runningJob) || syncMutation.isPending}>
              试运行
            </Button>
            <Button
              onClick={() => confirmWrite("在线更新图鉴和规则", () => syncMutation.mutate(true))}
              disabled={Boolean(runningJob) || syncMutation.isPending || syncLimitedRefreshCommitBlocked}
            >
              在线更新 BWIKI 与规则
            </Button>
          </div>
          {syncMutation.isPending ? <InlineProgressBar label="正在创建远程同步任务..." /> : null}
          {syncError ? <ErrorBox text={syncError} /> : null}
        </section>
      </>}
      {tool === tools[1] && <>
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div>
            <h3 className="font-semibold">从本地 cleaned 数据包更新</h3>
            <p className="mt-1 text-sm text-muted-foreground">
              如果你已经通过爬虫或其他方式生成了 cleaned JSON，优先用这个入口。它不访问远程，速度更稳定；
              提交时会在同一事务内补齐项目内置状态定义和人工技能规则。
            </p>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <label className="space-y-1">
              <span className="text-sm font-medium">cleaned 目录</span>
              <Input
                value={localCleanedDir}
                placeholder="留空 = 后端 ROCOM_DATA_DIR/cleaned"
                onChange={(event) => setLocalCleanedDir(event.target.value)}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">覆盖 data_version</span>
              <Input
                value={localDataVersion}
                placeholder="可选，例如 rocom_bwiki_20260516"
                onChange={(event) => setLocalDataVersion(event.target.value)}
              />
            </label>
          </div>
          <div className="space-y-2 rounded-2xl border border-border/80 bg-raised/70 p-4 text-sm">
            <div className="font-medium">导入模式</div>
            <label className="flex items-start gap-2">
              <input
                type="radio"
                name="local-update-mode"
                checked={localUpdateMode === "full"}
                onChange={() => setLocalUpdateMode("full")}
              />
              <span>全量更新：重建 BWIKI 技能关系，并软删除本地缺失的 rocom 静态项。</span>
            </label>
            <label className="flex items-start gap-2">
              <input
                type="radio"
                name="local-update-mode"
                checked={localUpdateMode === "incremental"}
                onChange={() => setLocalUpdateMode("incremental")}
              />
              <span>增量导入：不软删除旧数据，适合只补充新爬到的数据。</span>
            </label>
          </div>
          {localUpdateMode === "full" ? (
            <div className="rounded-xl border border-warning/25 bg-warning/10 p-3 text-sm text-warning">
              全量提交前请先确认 cleaned JSON 是完整数据集；你当前已生成的默认 cleaned 目录会被直接导入，不会重新访问 BWIKI。
            </div>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => importLocalMutation.mutate(false)}
              disabled={Boolean(runningJob) || importLocalMutation.isPending}>
              试运行
            </Button>
            <Button
              onClick={() => confirmWrite("写入本地 JSON", () => importLocalMutation.mutate(true))}
              disabled={Boolean(runningJob) || importLocalMutation.isPending}
            >
              从 cleaned JSON 写入
            </Button>
          </div>
          {importLocalMutation.isPending ? <InlineProgressBar label="正在创建本地导入任务..." /> : null}
          {importLocalError ? <ErrorBox text={importLocalError} /> : null}
        </section>
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="font-semibold">从后端本地目录读取</h3>
              <p className="mt-1 text-sm text-muted-foreground">
                会一次性补齐核心性格、默认聚能技能、BWIKI 静态数据、状态定义 seed 和人工技能分支 seed。
                仅适用于已解压的旧版 cleaned 文件。
              </p>
            </div>
            <Button variant="outline" onClick={() => bootstrapStatus.refetch()}>
              刷新数据状态
            </Button>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            <label className="space-y-1">
              <span className="text-sm font-medium">本地 cleaned 数据包目录</span>
              <Input
                value={bootstrapCleanedDir}
                placeholder="留空 = 后端 ROCOM_DATA_DIR/cleaned"
                onChange={(event) => setBootstrapCleanedDir(event.target.value)}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">覆盖 data_version</span>
              <Input
                value={bootstrapDataVersion}
                placeholder="可选，例如 rocom_bwiki_20260609"
                onChange={(event) => setBootstrapDataVersion(event.target.value)}
              />
            </label>
          </div>

          {bootstrapStatus.data ? <BootstrapStatusPanel status={bootstrapStatus.data} /> : null}
          {bootstrapError ? <ErrorBox text={bootstrapError} /> : null}

          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => bootstrapLocalMutation.mutate(false)}
              disabled={Boolean(runningJob) || bootstrapLocalMutation.isPending || bootstrapStatus.data?.local_package_ready !== true}>
              试运行
            </Button>
            <Button
              onClick={() => confirmWrite("初始化旧版基础数据", () => bootstrapLocalMutation.mutate(true))}
              disabled={
                Boolean(runningJob) ||
                bootstrapLocalMutation.isPending ||
                bootstrapStatus.data?.local_package_ready === false ||
                bootstrapStatus.data?.seed_files.some((file) => !file.exists) === true
              }
            >
              导入旧版基础数据
            </Button>
          </div>
          {bootstrapLocalMutation.isPending ? <InlineProgressBar label="正在创建初始化任务..." /> : null}
        </section>
      </>}
      {tool === tools[2] && (
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div>
            <h3 className="font-semibold">同步技能分支 / 状态定义</h3>
            <p className="mt-1 text-sm text-muted-foreground">
              只检查 seed 中 review_status = structured 且没有结构缺口的技能。默认先列出还没写入数据库或与 seed 不一致的规则，
              你可以勾选后直接同步；项目状态定义 seed 会随任意同步操作一起写库，不需要单独勾选。
            </p>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <label className="space-y-1">
              <span className="text-sm font-medium">列表上限</span>
              <Input
                value={staticRuleCheckLimit}
                placeholder="默认 100"
                onChange={(event) => setStaticRuleCheckLimit(event.target.value.replace(/[^0-9]/g, ""))}
              />
            </label>
            <label className="space-y-1">
              <span className="text-sm font-medium">技能名 / ID 筛选</span>
              <Input
                value={staticRuleSearch}
                placeholder="例如：三连破、花炮"
                onChange={(event) => setStaticRuleSearch(event.target.value)}
              />
            </label>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              onClick={() => staticRuleCheckMutation.mutate()}
              disabled={staticRuleCheckMutation.isPending || staticRuleSyncMutation.isPending}
            >
              {staticRuleCheckMutation.isPending ? "检查中..." : "检查待同步规则"}
            </Button>
            <Button
              onClick={() => confirmWrite("同步选中规则", () =>
                staticRuleSyncMutation.mutate({ commit: true, skillIds: selectedStaticRulePayload }),
              )}
              disabled={
                staticRuleSyncMutation.isPending || !canSyncSelectedStaticRules
              }
            >
              同步选中规则 / 状态定义
            </Button>
            <Button
              variant="secondary"
              onClick={() => confirmWrite("同步待更新规则", () =>
                staticRuleSyncMutation.mutate({ commit: true, skillIds: null }),
              )}
              disabled={staticRuleSyncMutation.isPending || !lastStaticRuleResult?.pending_count}
            >
              {staticRuleSearch.trim() ? "同步当前筛选待同步" : "同步全部待同步"}
            </Button>
          </div>
          {staticRuleCheckError ? <ErrorBox text={staticRuleCheckError} /> : null}
          {staticRuleSyncError ? <ErrorBox text={staticRuleSyncError} /> : null}
          {staticRuleSyncMutation.isPending ? (
            <InlineProgressBar label="正在同步 structured 技能规则 seed..." />
          ) : null}
          {lastStaticRuleResult ? (
            <StaticSkillRuleSyncPanel
              result={lastStaticRuleResult}
              selectedSkillIds={selectedStaticRuleSkillIds}
              onSelectionChange={setSelectedStaticRuleSkillIds}
            />
          ) : null}
        </section>
      )}
      {tool === tools[3] && (
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div>
            <h3 className="font-semibold">赛季培养预设</h3>
            <p className="mt-1 text-sm text-muted-foreground">
              培养榜单与基础图鉴分开更新。数据源包含常用技能、前三性格、前三血脉和前三项天分，并单独维护进化链。
              更新和导入报告由独立数据管线管理，默认 dry-run，不会随基础图鉴更新覆盖。
            </p>
          </div>
          <div className="break-all rounded-xl border bg-raised/60 p-3 font-mono text-xs">
            <div>python -m app.data_pipeline.rocom.candymo_pet_usage_cleaner</div>
            <div className="mt-1">python -m app.data_pipeline.nrc_pet_usage.importer --cleaned-dir ../data/rocom/cleaned_candymo_pet_usage</div>
            <div className="mt-2 font-sans text-muted-foreground">
              以上命令从已有原始文件清洗和预览，审阅后再为 importer 添加 --commit。
            </div>
          </div>
        </section>
      )}
      {tool === tools[4] && (
        <section className="min-w-0 space-y-4 rounded-xl border bg-background/60 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="font-semibold">数据更新任务</h3>
              <p className="mt-1 text-sm text-muted-foreground">任务运行时每秒刷新进度。收起工具后后台任务继续执行。</p>
            </div>
            <Button variant="outline" size="sm" onClick={() => dataUpdateJobs.refetch()}>刷新任务</Button>
          </div>
          {lastAcceptedJob ? <AcceptedJobBanner job={lastAcceptedJob} /> : null}

          <div className="space-y-2">
            {dataUpdateJobs.isLoading ? <div className="text-sm text-muted-foreground">正在加载任务...</div> : null}
            {dataUpdateJobs.data?.length === 0 ? <div className="text-sm text-muted-foreground">暂无数据更新任务。</div> : null}
            {dataUpdateJobs.data?.map((job) => <RocomJobCard key={job.job_id} job={job} />)}
          </div>
        </section>
      )}
    </div>
  );
}

function BootstrapStatusPanel({ status }: { status: ProjectDataBootstrapStatus }) {
  const seedFilesReady = status.seed_files.every((file) => file.exists);
  return (
    <div className="rounded-3xl border border-border/80 bg-card/80 p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold">空库初始化数据状态</div>
        <Badge
          variant={
            status.ready ? "success" : status.local_package_ready && seedFilesReady ? "warning" : "destructive"
          }
        >
          {status.ready
            ? "已具备基础数据"
            : status.local_package_ready && seedFilesReady
              ? "可本地初始化"
              : "缺少初始化文件"}
        </Badge>
      </div>
      <div className="mt-2 text-sm text-muted-foreground">{status.recommended_action}</div>
      <div className="mt-3 grid gap-2 text-sm md:grid-cols-6">
        <InfoMini label="精灵" value={String(status.counts.elves ?? 0)} />
        <InfoMini label="技能" value={String(status.counts.skills ?? 0)} />
        <InfoMini label="可学习技能" value={String(status.counts.learnable_skills ?? 0)} />
        <InfoMini label="状态定义" value={String(status.counts.effects ?? 0)} />
        <InfoMini label="进化链" value={String(status.counts.evolution_chains ?? 0)} />
        <InfoMini label="链内形态" value={String(status.counts.evolution_stages ?? 0)} />
      </div>
      {status.missing_required.length ? (
        <div className="mt-3 rounded-xl border border-warning/25 bg-warning/10 p-3 text-sm text-warning">
          缺少：{status.missing_required.join("、")}
        </div>
      ) : null}
      <details className="mt-3">
        <summary className="cursor-pointer text-sm font-medium">查看必要数据清单与本地文件</summary>
        <div className="mt-3 space-y-3 text-sm">
          <div className="rounded-xl border bg-raised/60 p-3">
            <div className="font-medium">使用前必要数据</div>
            <div className="mt-2 space-y-2">
              {status.required_data.map((item) => (
                <div key={item.key} className="rounded-lg bg-raised/60 p-2">
                  <div className="font-medium">{item.name}</div>
                  <div className="text-xs text-muted-foreground">
                    来源：{item.source}；导入：{item.import_path}
                    {item.auto_on_startup ? "；后端启动会自动补齐" : ""}
                  </div>
                </div>
              ))}
            </div>
          </div>
          <div className="rounded-xl border bg-raised/60 p-3">
            <div className="font-medium">本地 cleaned 目录</div>
            <div className="mt-1 break-all font-mono text-xs text-muted-foreground">
              {status.local_cleaned_dir}
            </div>
            <div className="mt-2 grid gap-2 md:grid-cols-2">
              {status.cleaned_files.map((file) => (
                <div
                  key={file.name}
                  className={file.exists ? "rounded-lg bg-success/10 p-2" : "rounded-lg bg-destructive/10 p-2"}
                >
                  <span className="font-mono text-xs">{file.name}</span>
                  <span className="ml-2 text-xs">{file.exists ? formatBytes(file.size_bytes) : "缺失"}</span>
                </div>
              ))}
            </div>
          </div>
          <div className="rounded-xl border bg-raised/60 p-3">
            <div className="font-medium">项目 seed 文件</div>
            <div className="mt-2 grid gap-2 md:grid-cols-2">
              {status.seed_files.map((file) => (
                <div
                  key={file.path}
                  className={file.exists ? "rounded-lg bg-success/10 p-2" : "rounded-lg bg-destructive/10 p-2"}
                >
                  <div className="font-mono text-xs">{file.name}</div>
                  <div className="mt-1 break-all text-xs text-muted-foreground">
                    {file.exists ? formatBytes(file.size_bytes) : "缺失"} · {file.path}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </details>
    </div>
  );
}

function RocomCheckResultPanel({ result }: { result: RocomCheckResponse }) {
  return (
    <div className="rounded-3xl border border-border/80 bg-card/80 p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold">检查结果</div>
        <Badge variant={result.status === "changed" ? "warning" : "success"}>
          {result.status === "changed" ? "可能有新增" : "未发现新增"}
        </Badge>
      </div>
      <div className="mt-3 grid gap-2 text-sm md:grid-cols-4">
        <InfoMini label="远程精灵" value={String(result.remote_count)} />
        <InfoMini label="本地 rocom" value={String(result.local_rocom_count)} />
        <InfoMini label="新增精灵" value={String(result.new_elf_count)} />
        <InfoMini label="本地多余" value={String(result.missing_local_count)} />
      </div>
      <div className="mt-3 text-xs text-muted-foreground">
        检查时间：{new Date(result.checked_at).toLocaleString()} · 指纹：{result.remote_fingerprint}
      </div>
      <div className="mt-2 text-sm text-muted-foreground">{result.note}</div>
      {result.new_elves.length ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">查看新增精灵预览</summary>
          <div className="mt-2 max-h-56 overflow-auto rounded-xl border bg-raised/60">
            {result.new_elves.map((elf, index) => (
              <div key={`${String(elf.elf_id)}-${index}`} className="border-b p-2 text-sm last:border-b-0">
                <span className="font-medium">{String(elf.name ?? "未知名称")}</span>
                <span className="ml-2 text-xs text-muted-foreground">{String(elf.elf_id ?? "")}</span>
              </div>
            ))}
          </div>
          {result.new_elves_truncated ? <div className="mt-2 text-xs text-muted-foreground">结果已截断，请提高预览上限查看更多。</div> : null}
        </details>
      ) : null}
    </div>
  );
}

function StaticSkillRuleSyncPanel({
  result,
  selectedSkillIds,
  onSelectionChange,
}: {
  result: StaticSkillRuleSyncResponse;
  selectedSkillIds: string[];
  onSelectionChange: (skillIds: string[]) => void;
}) {
  const selectedSet = new Set(selectedSkillIds);
  const allVisibleSelected =
    result.pending_items.length > 0 && result.pending_items.every((item) => selectedSet.has(item.skill_id));

  const toggleOne = (skillId: string) => {
    if (selectedSet.has(skillId)) {
      onSelectionChange(selectedSkillIds.filter((item) => item !== skillId));
    } else {
      onSelectionChange([...selectedSkillIds, skillId]);
    }
  };

  const toggleVisible = () => {
    if (allVisibleSelected) {
      const visible = new Set(result.pending_items.map((item) => item.skill_id));
      onSelectionChange(selectedSkillIds.filter((item) => !visible.has(item)));
      return;
    }
    onSelectionChange(Array.from(new Set([...selectedSkillIds, ...result.pending_items.map((item) => item.skill_id)])));
  };

  return (
    <div className="rounded-3xl border border-border/80 bg-card/80 p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold">技能规则同步检查结果</div>
        <Badge variant={result.pending_count > 0 ? "warning" : "success"}>
          {result.pending_count > 0 ? `${result.pending_count} 条待同步` : "已同步"}
        </Badge>
      </div>
      <div className="mt-3 grid gap-2 text-sm md:grid-cols-4">
        <InfoMini label="structured" value={String(result.structured_total)} />
        <InfoMini label="已一致" value={String(result.up_to_date_count)} />
        <InfoMini label="待同步" value={String(result.pending_count)} />
        <InfoMini label="已写入" value={String(result.applied_count)} />
      </div>
      <div className="mt-3 text-xs text-muted-foreground">
        来源：{result.source} · transaction: {result.transaction}
        {result.query ? ` · 筛选：${result.query}` : ""}
      </div>
      {result.errors.length ? <ErrorBox text={result.errors.join("\n")} /> : null}
      {result.applied_skill_ids.length || result.applied_effect_ids?.length ? (
        <div className="mt-3 rounded-xl border border-success/25 bg-success/10 p-3 text-sm text-success">
          {result.applied_skill_ids.length ? <div>已处理技能：{result.applied_skill_ids.join("、")}</div> : null}
          {result.applied_effect_ids?.length ? <div>已处理状态定义：{result.applied_effect_ids.join("、")}</div> : null}
        </div>
      ) : null}

      {result.effect_pending_items?.length ? (
        <div className="mt-4 rounded-xl border bg-raised/60 p-3 text-sm">
          <div className="font-medium">待同步状态定义</div>
          <div className="mt-2 max-h-48 space-y-2 overflow-auto">
            {result.effect_pending_items.map((item) => (
              <div key={item.effect_id} className="rounded-lg border bg-raised/60 p-2">
                <span className="font-medium">{item.effect_name ?? item.effect_id}</span>
                <span className="ml-2 font-mono text-xs text-muted-foreground">{item.effect_id}</span>
                <span className="mt-1 block text-xs text-muted-foreground">
                  {item.source_file ? `来源：${item.source_file} · ` : ""}
                  变更字段：{item.changed_fields.join("、")}
                </span>
              </div>
            ))}
          </div>
          {result.effect_definition_sync?.pending_items_truncated ? (
            <div className="mt-2 text-xs text-muted-foreground">状态定义列表已截断，请提高列表上限查看更多。</div>
          ) : null}
        </div>
      ) : null}
      {result.pending_items.length ? (
        <div className="mt-4 space-y-2">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={allVisibleSelected} onChange={toggleVisible} />
            选择/取消选择当前可见待同步规则
          </label>
          <div className="max-h-80 overflow-auto rounded-xl border bg-raised/60">
            {result.pending_items.map((item) => (
              <label
                key={item.skill_id}
                className="flex cursor-pointer items-start gap-3 border-b p-3 text-sm last:border-b-0 hover:bg-raised/60"
              >
                <input
                  className="mt-1"
                  type="checkbox"
                  checked={selectedSet.has(item.skill_id)}
                  onChange={() => toggleOne(item.skill_id)}
                />
                <span className="min-w-0 flex-1">
                  <span className="font-medium">{item.skill_name}</span>
                  <span className="ml-2 font-mono text-xs text-muted-foreground">{item.skill_id}</span>
                  <span className="mt-1 block text-xs text-muted-foreground">
                    变更字段：{item.changed_fields.join("、")}
                    {item.review_notes ? ` · ${item.review_notes}` : ""}
                  </span>
                </span>
              </label>
            ))}
          </div>
          {result.pending_items_truncated ? (
            <div className="text-xs text-muted-foreground">
              待同步列表已截断，可提高列表上限或输入技能名/ID 精确筛选。
            </div>
          ) : null}
        </div>
      ) : (
        <div className="mt-3 text-sm text-muted-foreground">没有待同步的 structured 技能规则。</div>
      )}
    </div>
  );
}

function AcceptedJobBanner({ job }: { job: RocomDataUpdateAccepted }) {
  return (
    <div className="rounded-2xl border bg-success/10 p-3 text-sm text-success">
      <div className="break-all font-medium">任务已创建：{job.job_id}</div>
      <div className="mt-1">{job.message}</div>
    </div>
  );
}

function InlineProgressBar({ label }: { label: string }) {
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="mb-1 text-xs text-muted-foreground">{label}</div>
      <div className="h-2 overflow-hidden rounded-full bg-raised">
        <div className="h-full w-1/2 animate-pulse rounded-full bg-primary" />
      </div>
    </div>
  );
}

function RocomJobCard({ job }: { job: RocomDataUpdateJobStatus }) {
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="break-all font-medium">{job.job_type} · {job.job_id}</div>
          <div className="mt-1 text-xs text-muted-foreground">
            开始于 {new Date(job.created_at).toLocaleString()}
            {job.finished_at ? ` · 结束于 ${new Date(job.finished_at).toLocaleString()}` : ""}
          </div>
        </div>
        <Badge variant={getJobBadgeVariant(job.status)}>{translateJobStatus(job.status)}</Badge>
      </div>
      {job.error ? <ErrorBox text={job.error} /> : null}
      <RocomJobProgressBar progress={job.progress} status={job.status} />
      <details className="mt-3">
        <summary className="cursor-pointer text-sm text-muted-foreground">查看任务参数、进度与结果</summary>
        <pre className="mt-2 max-h-72 overflow-auto rounded-xl bg-card p-3 text-xs text-foreground">
          {JSON.stringify({ params: job.params, progress: job.progress, result: job.result }, null, 2)}
        </pre>
      </details>
    </div>
  );
}

function RocomJobProgressBar({
  progress,
  status,
}: {
  progress?: RocomJobProgress;
  status: RocomDataUpdateJobStatus["status"];
}) {
  const percent = clampProgressPercent(progress?.percent, status);
  const current = typeof progress?.current === "number" ? progress.current : null;
  const total = typeof progress?.total === "number" ? progress.total : null;
  const countText = current !== null && total !== null && total > 0 ? `${current}/${total}` : "";

  return (
    <div className="mt-3 space-y-1">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>
          {translateProgressStage(progress?.stage)}{progress?.message ? ` - ${progress.message}` : ""}
        </span>
        <span className="font-mono">{countText ? `${countText} - ` : ""}{percent.toFixed(0)}%</span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-raised">
        <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${percent}%` }} />
      </div>
    </div>
  );
}


function emptyToNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function getJobBadgeVariant(status: RocomDataUpdateJobStatus["status"]): "secondary" | "warning" | "success" | "destructive" {
  if (status === "succeeded") return "success";
  if (status === "failed") return "destructive";
  if (status === "running") return "warning";
  return "secondary";
}

function translateJobStatus(status: RocomDataUpdateJobStatus["status"]): string {
  const dict: Record<RocomDataUpdateJobStatus["status"], string> = {
    queued: "排队中",
    running: "运行中",
    succeeded: "成功",
    failed: "失败",
  };
  return dict[status];
}

function translateProgressStage(stage?: string): string {
  const dict: Record<string, string> = {
    queued: "Queued",
    running: "Running",
    bootstrap_check: "检查初始化数据",
    ensure_core_rules: "补齐核心规则",
    fetch_sprite_list: "读取图鉴",
    scrape_nrc_skills: "补抓新形态技能",
    fetch_nrc_avatar_list: "读取新来源头像列表",
    download_nrc_avatars: "下载并校验新精灵头像",
    scrape_sprites: "抓取精灵详情",
    fetch_skill_list: "读取技能图鉴",
    scrape_skills: "抓取技能详情",
    scrape_complete: "图鉴抓取完成",
    clean: "清洗数据",
    load_cleaned: "Load cleaned JSON",
    import: "导入数据",
    complete: "更新完成",
    failed: "更新失败",
  };
  return stage ? (dict[stage] ?? stage) : "Waiting";
}

function clampProgressPercent(
  percent: RocomJobProgress["percent"] | undefined,
  status: RocomDataUpdateJobStatus["status"],
): number {
  if (status === "succeeded") return 100;
  if (typeof percent !== "number" || !Number.isFinite(percent)) return 0;
  return Math.min(100, Math.max(0, percent));
}
