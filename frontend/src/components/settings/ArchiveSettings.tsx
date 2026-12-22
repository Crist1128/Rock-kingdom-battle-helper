import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { BattleOut, BattlePurgeResultOut } from "@/types/api";
import { ApiError, api } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useConfirm } from "@/components/ui/confirm";
import { ErrorBox, InfoMini, getApiErrorText } from "./shared";

export default function ArchiveSettings({ adminToken }: { adminToken: string }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const archivedBattles = useQuery({
    queryKey: ["battles", "archived"],
    queryFn: () => api.battles.list({ phase: "archived", limit: 100 }),
  });

  // 归档战斗清理表单状态。
  const [olderThanDays, setOlderThanDays] = useState("");
  const [bulkLimit, setBulkLimit] = useState("50");
  const [lastPurgeResult, setLastPurgeResult] = useState<BattlePurgeResultOut | null>(null);
  const [singleResults, setSingleResults] = useState<Record<string, BattlePurgeResultOut>>({});

  const refreshBattleLists = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["battles"] }),
      queryClient.invalidateQueries({ queryKey: ["battles", "archived"] }),
    ]);
  };

  const bulkPurgeMutation = useMutation({
    mutationFn: (dryRun: boolean) =>
      api.adminBattles.purgeArchived(
        {
          dry_run: dryRun,
          older_than_days: toNullableNumber(olderThanDays),
          limit: toNullableNumber(bulkLimit),
        },
        adminToken || undefined,
      ),
    onSuccess: async (result) => {
      setLastPurgeResult(result);
      if (!result.dry_run) await refreshBattleLists();
    },
  });

  const singlePurgeMutation = useMutation({
    mutationFn: async ({ battleId, dryRun }: { battleId: string; dryRun: boolean }) => {
      // 真正物理删除前先请求 purge-plan。这样可以提前确认后端路由已注册、
      // 战斗仍然存在且处于可删除状态；否则直接 DELETE 只会得到笼统的 404/400。
      if (!dryRun) {
        const plan = await api.adminBattles.purgePlan(battleId, adminToken || undefined);
        if (!plan.can_purge) {
          throw new Error(plan.reason || "当前战斗不允许物理删除，请先归档后再清理。");
        }
      }
      return api.adminBattles.purgeBattle(battleId, { dry_run: dryRun }, adminToken || undefined);
    },
    onSuccess: async (result) => {
      setSingleResults((old) => ({ ...old, [result.battle_ids[0] ?? "unknown"]: result }));
      if (!result.dry_run) await refreshBattleLists();
    },
    onError: async (error) => {
      // 如果后端返回 battle_not_found，通常说明列表里的战斗已经被批量清理或当前页面数据过期。
      // 自动刷新归档列表，避免用户继续对 stale item 操作。
      if (error instanceof ApiError && error.status === 404) {
        await archivedBattles.refetch();
      }
    },
  });

  const bulkError = getApiErrorText(bulkPurgeMutation.error);
  const singleError = getApiErrorText(singlePurgeMutation.error);

  return (
    <Card id="settings-cleanup" className="scroll-mt-36">
      <CardHeader>
        <CardTitle>归档战斗物理清理</CardTitle>
        <CardDescription>
          永久删除会一并清除战斗事件、状态快照和推算记录。
          建议先备份并预览清理范围。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="grid grid-cols-2 gap-3">
          <label className="space-y-1">
            <span className="text-sm font-medium">只清理 N 天前归档</span>
            <Input
              value={olderThanDays}
              placeholder="留空 = 不按时间过滤"
              onChange={(event) => setOlderThanDays(event.target.value.replace(/[^0-9]/g, ""))}
            />
          </label>
          <label className="space-y-1">
            <span className="text-sm font-medium">批量上限</span>
            <Input
              value={bulkLimit}
              placeholder="默认 50，留空 = 不限制"
              onChange={(event) => setBulkLimit(event.target.value.replace(/[^0-9]/g, ""))}
            />
          </label>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            onClick={() => bulkPurgeMutation.mutate(true)}
            disabled={bulkPurgeMutation.isPending}
          >
            预览批量清理
          </Button>
          <Button
            variant="destructive"
            onClick={async () => {
              const confirmed = await confirm({
                title: "批量物理删除",
                description: "确认物理删除符合条件的归档战斗？此操作不可恢复。",
                confirmText: "永久删除",
                danger: true,
              });
              if (confirmed) {
                bulkPurgeMutation.mutate(false);
              }
            }}
            disabled={bulkPurgeMutation.isPending}
          >
            执行批量删除
          </Button>
          <Button variant="ghost" onClick={() => archivedBattles.refetch()}>刷新归档列表</Button>
        </div>

        {bulkError ? <ErrorBox text={bulkError} /> : null}
        {lastPurgeResult ? <PurgeResultPanel title="批量清理结果" result={lastPurgeResult} /> : null}

        <div className="rounded-3xl border border-border/80 bg-card/80 p-5 shadow-sm">
          <div className="mb-3 flex items-center justify-between">
            <div>
              <div className="font-semibold">已归档战斗</div>
              <div className="text-sm text-muted-foreground">最近 100 场已归档的战斗。</div>
            </div>
            <Badge variant="outline">{archivedBattles.data?.length ?? 0} 场</Badge>
          </div>
          <div className="space-y-2">
            {archivedBattles.isLoading ? <div className="text-sm text-muted-foreground">正在加载归档战斗...</div> : null}
            {archivedBattles.data?.length === 0 ? <div className="text-sm text-muted-foreground">暂无归档战斗。</div> : null}
            {archivedBattles.data?.map((battle) => (
              <ArchivedBattleRow
                key={battle.battle_id}
                battle={battle}
                result={singleResults[battle.battle_id]}
                pending={singlePurgeMutation.isPending}
                onPreview={() => singlePurgeMutation.mutate({ battleId: battle.battle_id, dryRun: true })}
                onDelete={async () => {
                  const confirmed = await confirm({
                    title: "物理删除战斗",
                    description: `确认物理删除「${battle.battle_name ?? battle.battle_id}」？此操作不可恢复。`,
                    confirmText: "永久删除",
                    danger: true,
                  });
                  if (confirmed) {
                    singlePurgeMutation.mutate({ battleId: battle.battle_id, dryRun: false });
                  }
                }}
              />
            ))}
          </div>
          {singleError ? <ErrorBox text={singleError} /> : null}
        </div>
      </CardContent>
    </Card>
  );
}

function ArchivedBattleRow({
  battle,
  result,
  pending,
  onPreview,
  onDelete,
}: {
  battle: BattleOut;
  result?: BattlePurgeResultOut;
  pending: boolean;
  onPreview: () => void;
  onDelete: () => void;
}) {
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="font-medium">{battle.battle_name || battle.battle_id}</div>
          <div className="mt-1 text-xs text-muted-foreground">
            {battle.battle_id} · 更新时间：{battle.updated_at ? new Date(battle.updated_at).toLocaleString() : "未知"}
          </div>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button variant="outline" size="sm" disabled={pending} onClick={onPreview}>预览</Button>
          <Button variant="destructive" size="sm" disabled={pending} onClick={onDelete}>物理删除</Button>
        </div>
      </div>
      {result ? <PurgeResultPanel title="单场预览/清理结果" result={result} compact /> : null}
    </div>
  );
}

function PurgeResultPanel({ title, result, compact = false }: { title: string; result: BattlePurgeResultOut; compact?: boolean }) {
  return (
    <div className={compact ? "mt-3 rounded-xl border bg-raised/60 p-3" : "rounded-2xl border bg-raised/60 p-4"}>
      <div className="flex items-center justify-between gap-3">
        <div className="font-semibold">{title}</div>
        <Badge variant={result.dry_run ? "secondary" : "destructive"}>{result.dry_run ? "dry-run" : "已删除"}</Badge>
      </div>
      <div className="mt-2 text-sm text-muted-foreground">{result.message}</div>
      <div className="mt-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
        <InfoMini label="战斗数" value={String(result.battle_count)} />
        <InfoMini label="估计" value={String(result.rows.enemy_panel_estimate ?? 0)} />
        <InfoMini label="事件" value={String(result.rows.battle_event ?? 0)} />
        <InfoMini label="快照" value={String(result.rows.battle_effect_snapshot ?? 0)} />
      </div>
      <details className="mt-3">
        <summary className="cursor-pointer text-sm text-muted-foreground">查看各表行数</summary>
        <pre className="mt-2 overflow-auto rounded-xl bg-card p-3 text-xs text-foreground">{JSON.stringify(result.rows, null, 2)}</pre>
      </details>
    </div>
  );
}

function toNullableNumber(value: string): number | null {
  if (!value.trim()) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}
