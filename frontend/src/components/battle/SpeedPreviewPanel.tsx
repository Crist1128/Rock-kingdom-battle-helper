import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { BattleSpeedPreview, SpeedPreviewRow, SpeedPreviewTarget } from "@/types/api";

export function SpeedPreviewPanel({
  preview,
  refreshing = false,
}: {
  refreshing?: boolean;
  preview?: BattleSpeedPreview | null;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!preview || preview.status !== "resolved" || !preview.self) {
    return (
      <div className="rounded-xl border border-info/25 bg-info/10 p-2 text-xs text-muted-foreground">
        速度观察：当前信息不足。
      </div>
    );
  }

  if (refreshing) {
    return <div role="status" className="animate-pulse rounded-lg bg-info/10 p-2 text-xs text-info">正在重算速度与伤害…</div>;
  }
  const active = preview.active_enemy;
  const current = active?.rows.find((row) =>
    ["runtime_state", "enemy_estimated_panel", "enemy_default_panel"].includes(row.source));
  const unknown = !!(preview.self.unknown_factors?.length || active?.unknown_factors?.length
    || current?.unknown_factors?.length);
  const reserves = (preview.enemy_team ?? []).filter((target) => target.elf_id !== active?.elf_id);
  const targets = active ? [active, ...reserves] : reserves;
  const rows = targets.flatMap((target) => target.rows.filter(isSpeedConfigurationRow));
  const teamVerdict = speedComparisonVerdict(rows, !!preview.self.unknown_factors?.length
    || targets.some((target) => target.unknown_factors?.length || !target.rows.length)
    || rows.some((row) => row.unknown_factors?.length));
  const leading = current?.relation === "self_faster" ? "我方" : current?.relation === "enemy_faster" ? "敌方" : null;

  return (
    <div
      className="rounded-lg border border-info/35 bg-info/10 px-2 py-1 text-sm transition-colors hover:border-info/60"
      onMouseEnter={() => setExpanded(true)}
      onMouseLeave={() => setExpanded(false)}
      onFocusCapture={() => setExpanded(true)}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setExpanded(false);
      }}
    >
      <Button
        type="button"
        variant="ghost"
        size="sm"
        aria-expanded={expanded}
        className="h-auto w-full flex-wrap justify-start gap-2 px-1 py-1 text-left"
        onClick={() => setExpanded((value) => !value)}
      >
        {expanded ? <ChevronDown className="h-4 w-4 shrink-0 text-info" /> : <ChevronRight className="h-4 w-4 shrink-0 text-info" />}
        <span className="shrink-0 text-xs font-bold tracking-wide text-info">速度对比</span>
        <span className="shrink-0 rounded-lg border border-self/25 bg-background px-2.5 py-1 font-num text-base font-bold text-self">
          我方 {preview.self.current_speed ?? "--"}
        </span>
        <span className="shrink-0 rounded-lg border border-enemy/25 bg-background px-2.5 py-1 font-num text-base font-bold text-enemy">
          敌方 {current?.enemy_current_speed ?? "--"}
        </span>
        {current && leading ? (
          <Badge variant={unknown ? "warning" : leading === "我方" ? "success" : "destructive"}>
            {unknown ? leading + "数值领先" : "同优先级 · " + leading + "预计先手"} · 快 {Math.abs(current.delta)}
          </Badge>
        ) : <Badge variant="warning">{current?.relation === "speed_tie" ? "同速 · 先手未定" : "当前对位速度未知"}</Badge>}
        {unknown && <span className="text-warning">有未计入因素</span>}
        <span className={cn("text-[11px] font-normal", teamVerdict.variant === "success" ? "text-success" : "text-muted-foreground")}>
          {teamVerdict.text}
        </span>
      </Button>

      {expanded ? (
        <div className="mt-2 space-y-2 border-t border-info/20 pt-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-info/20 bg-background/70 p-2 text-sm">
            <span className="font-semibold text-foreground">我方基础 {preview.self.base_speed ?? "--"}</span>
            <span className="font-medium text-foreground">当前速度 {preview.self.current_speed ?? "--"}</span>
            <span className="text-muted-foreground">状态修正 {formatSigned(preview.self.speed_modifier ?? 0)}</span>
            {preview.self.unknown_factors?.length ? (
              <span className="text-warning">存在未计入速度因素</span>
            ) : null}
          </div>

          {preview.active_enemy ? (
            <SpeedPreviewTargetBlock title="当前敌方" target={preview.active_enemy} compact />
          ) : (
            <div className="text-muted-foreground">暂无当前敌方速度对比。</div>
          )}

          {reserves.length > 0 ? (
              <div className="space-y-2">
              <div className="font-semibold text-foreground">敌方场下速度参考</div>
              <div className="grid gap-2 md:grid-cols-2">
                {reserves.map((target) => (
                  <SpeedPreviewTargetBlock key={target.elf_id} target={target} compact />
                ))}
              </div>
            </div>
          ) : null}

          <div className="text-xs text-muted-foreground">
            先手按当前对位面板和状态比较，未计技能优先级。全队比较另含速度资质 10 的未加速和加速假设。
          </div>
        </div>
      ) : null}
    </div>
  );
}

function SpeedPreviewTargetBlock({
  title,
  target,
  compact = false,
}: {
  title?: string;
  target: SpeedPreviewTarget;
  compact?: boolean;
}) {
  const rows = compact ? target.rows.filter(isSpeedConfigurationRow) : target.rows;
  return (
    <div className="rounded-lg border border-border/80 bg-raised/70 p-2.5">
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <div className="font-semibold text-foreground">
          {title ? `${title}：` : ""}
          {target.effective_elf_name ?? target.elf_name ?? target.elf_id}
        </div>
        {target.is_active_target ? <Badge variant="secondary">上场</Badge> : null}
      </div>
      <div className="space-y-1.5">
        {rows.map((row) => (
          <div key={`${target.elf_id}-${row.source}`} className="flex items-center justify-between gap-3 rounded-md bg-background/70 px-2 py-1.5">
            <span className="min-w-0 truncate text-sm text-muted-foreground">
              {row.label}
              {row.enemy_speed_modifier ? `（修正${formatSigned(row.enemy_speed_modifier)}）` : ""}
            </span>
            <span className="shrink-0 font-num text-sm font-bold text-foreground">{row.enemy_current_speed}</span>
            <span className={cn("shrink-0 text-sm font-bold", speedRelationClassName(row))}>{speedRelationText(row)}</span>
          </div>
        ))}
      </div>
      {target.unknown_factors?.length ? (
        <div className="mt-1 text-warning">有未计入速度因素</div>
      ) : null}
    </div>
  );
}

function speedRelationText(row: SpeedPreviewRow) {
  const closeText = row.is_close ? "（接近）" : "";
  if (row.relation === "speed_tie") return `同速 ${row.enemy_current_speed}`;
  if (row.relation === "self_faster") return `我方快 ${Math.abs(row.delta)}${closeText}`;
  if (row.relation === "enemy_faster") return `敌方快 ${Math.abs(row.delta)}${closeText}`;
  return `未知 ${row.enemy_current_speed}`;
}

function isSpeedConfigurationRow(row: SpeedPreviewRow) {
  return row.source === "enemy_default_panel"
    || row.source === "enemy_estimated_panel"
    || row.source === "runtime_state"
    || row.source === "assumption_neutral_speed_10"
    || row.source === "assumption_positive_speed_10";
}

function speedComparisonVerdict(rows: SpeedPreviewRow[], hasUnknownFactors: boolean) {
  if (rows.length === 0) return { text: "敌方速度配置不足，无法比较", variant: "secondary" as const };
  const allEnemySlower = rows.every((row) => row.relation === "self_faster");
  const allEnemyFaster = rows.every((row) => row.relation === "enemy_faster");
  if (rows.every((row) => row.relation === "speed_tie")) return { text: "全队已列配置均同速", variant: "secondary" as const };
  if (allEnemySlower && !hasUnknownFactors) {
    return { text: "我方快于敌方全部已列配置", variant: "success" as const };
  }
  if (allEnemyFaster && !hasUnknownFactors) {
    return { text: "敌方全部已列配置均更快", variant: "warning" as const };
  }
  if (allEnemySlower) {
    return { text: "我方当前数值更快，但有未计入因素", variant: "warning" as const };
  }
  if (allEnemyFaster) {
    return { text: "敌方当前数值更快，但有未计入因素", variant: "warning" as const };
  }
  return { text: "全队含假设 · 先手不固定", variant: "warning" as const };
}

function speedRelationClassName(row: SpeedPreviewRow) {
  if (row.relation === "self_faster") return "font-medium text-self";
  if (row.relation === "enemy_faster") return "font-medium text-enemy";
  if (row.relation === "speed_tie") return "font-medium text-warning";
  return "font-medium text-muted-foreground";
}

function formatSigned(value: number) {
  if (!Number.isFinite(value)) return "--";
  return value > 0 ? `+${value}` : String(value);
}
