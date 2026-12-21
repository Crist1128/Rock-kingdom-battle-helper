import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { ApiError, api } from "@/lib/api";
import { useAppStore } from "@/store/useAppStore";
import { AvatarImage } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { ElfSearchSelect, SkillSearchSelect } from "@/components/EntitySearchSelect";
import { Select } from "@/components/ui/select";
import { SpeedPreviewPanel } from "@/components/battle/SpeedPreviewPanel";
import { BattleEffectBar } from "@/components/battle/BattleEffectBar";
import { SkillDamagePreview, type SkillView } from "@/components/battle/SkillDamagePreview";
import { EnergyPips } from "@/components/EnergyPips";
import { EstimatePanel, type EstimatePanelSelection } from "@/components/EstimatePanel";
import { EventTimeline } from "@/components/EventTimeline";
import { ActiveEffectsPanel } from "@/components/ActiveEffectsPanel";
import { ManualEventDrawer } from "@/components/ManualEventDrawer";
import { HealthBar } from "@/components/HealthBar";
import { Skeleton } from "@/components/ui/skeleton";
import { useConfirm } from "@/components/ui/confirm";
import { useToast } from "@/components/ui/toast";
import { cn, elementTypeName, phaseName, sideName, skillCategoryName } from "@/lib/utils";
import type { BattleOut, BattleEffectInstanceDict, BattleElfStateDict, BattleEventOut, BattleSkillSlotDict, DamageEventCreateResult, ElfEvolutionStageOut, EndTurnResult, Side, SkillDefinitionOut, StatBlock } from "@/types/api";
import {
  createEmptyActions,
  createEmptyAction,
  plannedKindFromSkillCategory,
  TurnActionPlanner,
  TurnResolutionPanel,
  type PlannedActions,
} from "@/components/battle/TurnPlanningPanels";

export function BattleWorkbenchPage() {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const { toast } = useToast();
  const { currentBattleId, openDrawer, setEstimatePanelElfId, estimatePanelElfId } = useAppStore();
  const [lastEndTurnResult, setLastEndTurnResult] = useState<EndTurnResult | null>(null);
  const [lastSkillEvent, setLastSkillEvent] = useState<BattleEventOut | null>(null);
  const [lastDamageEventResult, setLastDamageEventResult] = useState<DamageEventCreateResult | null>(null);
  const [plannedActions, setPlannedActions] = useState<PlannedActions>(() => createEmptyActions());
  const [enemyEstimateSelection, setEnemyEstimateSelection] = useState<EstimatePanelSelection | null>(null);
  const effectsChanging = useIsMutating({ mutationKey: ["battle-effects", currentBattleId] }) > 0;
  const damagePreviewRefreshing = useIsMutating({
    mutationKey: ["enemy-default-config", currentBattleId],
  }) > 0 || effectsChanging;
  const stateQuery = useQuery({
    queryKey: ["battle-state", currentBattleId],
    queryFn: () => api.battles.state(currentBattleId!),
    enabled: Boolean(currentBattleId),
    refetchInterval: 10_000,
  });
  const state = stateQuery.data;
  const selfElves = state?.elves.filter((elf) => elf.side === "self") ?? [];
  const enemyElves = state?.elves.filter((elf) => elf.side === "enemy") ?? [];
  const selfActive = selfElves.find((elf) => elf.elf_id === state?.battle.self_active_elf_id);
  const enemyActive = enemyElves.find((elf) => elf.elf_id === state?.battle.enemy_active_elf_id);
  const estimateElfId = estimatePanelElfId ?? state?.battle.enemy_active_elf_id;
  const estimateTarget = enemyElves.find((elf) => elf.elf_id === estimateElfId);
  const activeEnemyEstimate =
    enemyEstimateSelection?.elfId === state?.battle.enemy_active_elf_id ? enemyEstimateSelection : null;
  const enemyEstimatedStats = activeEnemyEstimate?.stats ?? null;

  useEffect(() => {
    setPlannedActions(createEmptyActions());
  }, [currentBattleId, state?.battle.turn_number]);

  const finishBattle = useMutation({
    mutationFn: () => api.battles.finish(currentBattleId!),
    onError: (error) => toast(`结束战斗失败：${apiErrorText(error)}`, "error"),
    onSuccess: (finished) => {
      queryClient.setQueryData(["battle", currentBattleId], finished);
      queryClient.invalidateQueries({ queryKey: ["battles"] });
      return queryClient.invalidateQueries({ queryKey: ["battle-state", currentBattleId] });
    },
  });

  const refreshBattle = () => {
    queryClient.invalidateQueries({ queryKey: ["timeline", currentBattleId] });
    queryClient.invalidateQueries({ queryKey: ["enemy-estimate", currentBattleId] });
    queryClient.invalidateQueries({ queryKey: ["enemy-estimate-evidence", currentBattleId] });
    return queryClient.invalidateQueries({ queryKey: ["battle-state", currentBattleId] });
  };

  const endTurn = useMutation({
    mutationFn: () => api.battles.endTurn(currentBattleId!, {}),
    onError: (error) => toast(`结束回合失败：${apiErrorText(error)}`, "error"),
    onSuccess: (result) => {
      setLastEndTurnResult(result);
      queryClient.invalidateQueries({ queryKey: ["battles"] });
      return refreshBattle();
    },
  });

  const returnToField = useMutation({
    mutationFn: ({ side, elfId }: { side: Side; elfId: string }) =>
      api.battles.switchElf(currentBattleId!, {
        side,
        elf_id: elfId,
        turn_number: state?.battle.turn_number,
        notes: "手动返场：离场清除后立即入场",
      }),
    onSuccess: refreshBattle,
    onError: (error) => toast(`返场失败：${apiErrorText(error)}`, "error"),
  });

  const switchActiveElf = useMutation({
    mutationFn: ({ side, elfId }: { side: Side; elfId: string }) =>
      api.battles.switchElf(currentBattleId!, {
        side,
        elf_id: elfId,
        turn_number: state?.battle.turn_number,
      }),
    onSuccess: refreshBattle,
    onError: (error) => toast(`切换精灵失败：${apiErrorText(error)}`, "error"),
  });

  const changeRuntimeForm = useMutation({
    mutationFn: ({ stateId, effectiveElfId }: { stateId: string; effectiveElfId: string | null }) =>
      api.battles.changeRuntimeForm(currentBattleId!, stateId, {
        effective_elf_id: effectiveElfId,
        hp_policy: "keep_percent",
        reason: effectiveElfId ? "manual_runtime_form_change" : "restore_original_form",
        notes: "手动调整当前有效形态；不触发切换/返场副作用",
      }),
    onSuccess: refreshBattle,
    onError: (error) => {
      toast(`切换有效形态失败：${apiErrorText(error)}`, "error");
    },
  });

  const busy = effectsChanging || finishBattle.isPending || endTurn.isPending || switchActiveElf.isPending
    || returnToField.isPending || changeRuntimeForm.isPending;
  const canAct = state?.battle.phase === "battle" && !busy && !stateQuery.isError;

  const requestEndTurn = async () => {
    if (!currentBattleId || !state) return;
    const confirmed = await confirm({
      title: "结束回合",
      description: `确认结束第 ${state.battle.turn_number} 回合并执行回合末结算？`,
      confirmText: "结束回合",
    });
    if (!confirmed) return;
    endTurn.mutate();
  };

  const requestFinishBattle = async () => {
    if (!currentBattleId) return;
    const confirmed = await confirm({
      title: "结束战斗",
      description: "结束后仍可查看事件和实时估计记录。",
      confirmText: "结束战斗",
      danger: true,
    });
    if (!confirmed) return;
    finishBattle.mutate();
  };

  const requestReturnToField = async (side: Side, elfId: string) => {
    if (!currentBattleId || !state) return;
    const sideLabel = sideName(side);
    const confirmed = await confirm({
      title: "执行返场",
      description: `确认让${sideLabel}当前精灵执行返场？这会触发切换清除、入场结算和首回合机制。`,
      confirmText: "返场",
    });
    if (!confirmed) return;
    returnToField.mutate({ side, elfId });
  };

  const requestSwitchActiveElf = (side: Side, elfId: string) => {
    if (!currentBattleId || !state) return;
    const currentActiveId = side === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
    if (elfId === currentActiveId) return;
    switchActiveElf.mutate({ side, elfId });
  };

  const quickSelectSkillAction = (side: Side, skill: Pick<BattleSkillSlotDict, "skill_id" | "skill_name" | "skill_category">) => {
    setPlannedActions((current) => ({
      ...current,
      [side]: {
        ...createEmptyAction(),
        kind: plannedKindFromSkillCategory(skill.skill_category),
        skillId: skill.skill_id,
        skillName: skill.skill_name ?? skill.skill_id,
      },
    }));
  };

  const activeSlots = (side: Side, elf?: BattleElfStateDict) =>
    (state?.skill_slots ?? [])
      .filter((slot) => slot.side === side && slot.elf_id === elf?.elf_id && slot.skill_id)
      .sort((a, b) => a.slot_index - b.slot_index);
  const slots = { self: activeSlots("self", selfActive), enemy: activeSlots("enemy", enemyActive) };
  const skillView = (side: Side, defender?: BattleElfStateDict): SkillView => ({
    defender,
    bench: (side === "self" ? enemyElves : selfElves).filter((elf) => elf.elf_id !== defender?.elf_id),
    refreshing: damagePreviewRefreshing,
    selectedSkillId: plannedActions[side].cancelled ? null : plannedActions[side].skillId,
    onSelect: (skill) => quickSelectSkillAction(side, skill),
  });
  const views = { self: skillView("self", enemyActive), enemy: skillView("enemy", selfActive) };

  return (
    <div className="space-y-4 [container-type:inline-size]">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h1 className="text-2xl font-bold">战斗工作台</h1>
          {currentBattleId && (
            <details className="mt-1 text-xs text-muted-foreground">
              <summary className="cursor-pointer">查看战斗 ID</summary>
              <code className="select-all">{currentBattleId}</code>
            </details>
          )}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Badge variant="outline">{phaseName(state?.battle.phase)}</Badge>
          <Badge variant="secondary">回合 {state?.battle.turn_number ?? "--"}</Badge>
          <Button
            variant="outline"
            size="sm"
            disabled={!canAct}
            onClick={requestEndTurn}
          >
            {endTurn.isPending ? "结算中..." : "结束回合"}
          </Button>
          <Button
            variant="destructive"
            size="sm"
            disabled={!canAct}
            onClick={requestFinishBattle}
          >
            {finishBattle.isPending ? "结束中..." : "结束战斗"}
          </Button>
        </div>
      </div>

      {!currentBattleId && <Link to="/" className="text-primary underline">去首页创建或选择战斗</Link>}
      {stateQuery.isError && (
        <div role="alert" className="flex items-center gap-3 rounded-xl border border-destructive/40 p-3 text-sm">
          {state ? "战斗状态刷新失败，当前显示上次数据。" : "战斗状态读取失败。"}{apiErrorText(stateQuery.error)}
          <Button variant="outline" disabled={stateQuery.isFetching} onClick={() => stateQuery.refetch()}>重试</Button>
        </div>
      )}
      {state?.battle.phase === "preparation" && (
        <Link to="/preparation" className="text-primary underline">继续准备阵容并设置首发</Link>
      )}
      {currentBattleId && stateQuery.isLoading ? (
        <div className="battle-analysis-grid">
          <Skeleton className="h-96" />
          <div className="space-y-4">
            <Skeleton className="h-64" />
            <Skeleton className="h-40" />
            <Skeleton className="h-40" />
          </div>
          <Skeleton className="h-96" />
        </div>
      ) : null}

      {state && state.battle.phase !== "preparation" ? (
        <div className="battle-analysis-grid">
          <div aria-label="双方队伍" className="battle-rosters min-w-0">
            <TeamPanel disabled={!canAct} title="我方队伍" side="self" elves={selfElves} activeElfId={state.battle.self_active_elf_id} onSwitch={(elfId) => { setEstimatePanelElfId(null); requestSwitchActiveElf("self", elfId); }} onReturn={(elfId) => requestReturnToField("self", elfId)} />
            <TeamPanel disabled={!canAct} title="敌方队伍" side="enemy" elves={enemyElves} activeElfId={state.battle.enemy_active_elf_id} onSwitch={(elfId) => requestSwitchActiveElf("enemy", elfId)} onReturn={(elfId) => requestReturnToField("enemy", elfId)} onSelectEstimate={setEstimatePanelElfId} />
          </div>
          <div className="min-w-0 space-y-3">
            <Card id="matchup" className="scroll-mt-14">
              <CardContent className="space-y-2 p-2">
                <BattleEffectBar key={state.battle.battle_id} battle={state.battle} effects={state.active_effects} disabled={!canAct} />
                <SpeedPreviewPanel preview={state.speed_preview} refreshing={damagePreviewRefreshing} />
                <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,212px),1fr))] items-start gap-2">
                  <ActiveSide
                    battleId={state.battle.battle_id}
                    battle={state.battle}
                    effects={state.active_effects}
                    title="我方上场"
                    elf={selfActive}
                    skillSlots={slots.self}
                    view={views.self}
                    onRuntimeFormChange={(stateId, effectiveElfId) =>
                      changeRuntimeForm.mutate({ stateId, effectiveElfId })
                    }
                    runtimeFormChanging={!canAct}
                  />
                  <ActiveSide
                    battleId={state.battle.battle_id}
                    battle={state.battle}
                    effects={state.active_effects}
                    title="敌方上场"
                    elf={enemyActive}
                    skillSlots={slots.enemy}
                    view={views.enemy}
                    estimatedStats={enemyEstimatedStats}
                    estimateSource={activeEnemyEstimate?.source ?? "unknown"}
                    estimateMatchedCount={activeEnemyEstimate?.matchedCount ?? 0}
                    estimateNatureName={activeEnemyEstimate?.natureName}
                    onRuntimeFormChange={(stateId, effectiveElfId) =>
                      changeRuntimeForm.mutate({ stateId, effectiveElfId })
                    }
                    runtimeFormChanging={!canAct}
                  />
                </div>
              </CardContent>
            </Card>

            <TurnActionPlanner
              state={state}
              plannedActions={plannedActions}
              onChange={setPlannedActions}
            />

            <TurnResolutionPanel
              plannedActions={plannedActions}
              canEndTurn={canAct}
              endingTurn={endTurn.isPending}
              onOpenDrawer={openDrawer}
              onChange={setPlannedActions}
              onEndTurn={requestEndTurn}
              onRefresh={() => stateQuery.refetch()}
            />

            <details className="rounded-xl">
              <summary className="cursor-pointer list-none text-sm font-semibold">
                <ChevronRight className="mr-1 inline h-4 w-4" />状态、详细统计与事件记录
              </summary>
              <p className="my-2 text-xs text-muted-foreground">手动录入 · 语音识别、截图识别待接入</p>
              <Card>
                <CardHeader><CardTitle>统一状态系统</CardTitle></CardHeader>
                <CardContent>
                  <ActiveEffectsPanel
                    disabled={!canAct}
                    battleId={currentBattleId!}
                    effects={state.active_effects}
                    turnNumber={state.battle.turn_number}
                  />
                </CardContent>
              </Card>

              {lastEndTurnResult ? <EndTurnSummary result={lastEndTurnResult} /> : null}
              {lastSkillEvent ? <SkillOperationSummary event={lastSkillEvent} /> : null}
              {lastDamageEventResult ? <DamageEventSummary result={lastDamageEventResult} /> : null}

              <EventTimeline battleId={currentBattleId} compact />
            </details>
          </div>

          <div aria-label="敌方配置与推算" className="battle-estimate min-w-0 [overflow-wrap:anywhere]">
            <EstimatePanel
              key={`${currentBattleId}:${estimateElfId}`}
              battleId={currentBattleId}
              elfId={estimateElfId}
              elfName={estimateTarget?.elf_name}
              onReturnToActive={estimateElfId !== enemyActive?.elf_id && enemyActive
                ? () => setEstimatePanelElfId(null) : undefined}
              onEstimateChange={setEnemyEstimateSelection}
            />
          </div>
        </div>
      ) : null}

      <ManualEventDrawer
        battleId={currentBattleId}
        state={state}
        onSkillEventResult={setLastSkillEvent}
        onDamageEventResult={setLastDamageEventResult}
        plannedActionBySide={{
          self: {
            kind: plannedActions.self.kind,
            skillId: plannedActions.self.skillId,
            switchElfId: plannedActions.self.switchElfId,
          },
          enemy: {
            kind: plannedActions.enemy.kind,
            skillId: plannedActions.enemy.skillId,
            switchElfId: plannedActions.enemy.switchElfId,
          },
        }}
      />
    </div>
  );
}

function SkillOperationSummary({ event }: { event: BattleEventOut }) {
  const payload = parseEventPayload(event.payload_json);
  const results = Array.isArray(payload.effect_operation_results)
    ? payload.effect_operation_results.filter(isRecord)
    : [];
  const skillRuntime = asRecord(payload.skill_runtime);

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <CardTitle>最近技能效果</CardTitle>
          <Badge variant={results.some((item) => item.status === "executed") ? "success" : "warning"}>
            {results.length > 0 ? `${results.length} 条操作` : "无结构化操作"}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div className="grid grid-cols-3 gap-2">
          <Metric label="技能" value={compactEventValue(event.skill_id)} />
          <Metric label="行动方" value={sideName(event.actor_side)} />
          <Metric label="事件" value={compactEventValue(event.event_id)} />
        </div>
        {skillRuntime ? (
          <div className="grid grid-cols-3 gap-2">
            <Metric label="运行费用" value={String(skillRuntime.effective_energy_cost ?? "--")} />
            <Metric label="静态费用" value={String(skillRuntime.static_energy_cost ?? "--")} />
            <Metric label="技能槽" value={compactEventValue(skillRuntime.slot_id)} />
          </div>
        ) : null}
        {results.length > 0 ? (
          <div className="space-y-2">
            {results.map((item, index) => (
              <SkillOperationItem key={`${event.event_id}-${index}`} item={item} />
            ))}
          </div>
        ) : (
          <div className="rounded-xl border bg-raised/60 p-3 text-muted-foreground">
            这个技能没有可执行的结构化状态、天气或资源操作。
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function DamageEventSummary({ result }: { result: DamageEventCreateResult }) {
  const payload = parseEventPayload(result.battle_event.payload_json);
  const formulaContext = parseEventPayload(result.damage_event.formula_context_json);
  const ruleDetails = asRecord(formulaContext.rule_resolution_details);
  const damageReductions = asRecord(ruleDetails?.damage_reductions);
  const reductionItems = Array.isArray(damageReductions?.items)
    ? damageReductions.items.filter(isRecord)
    : [];
  const inference = result.inference_result;
  const defenseSkillId = payload.defense_skill_id ?? formulaContext.defense_skill_id;
  const defenseEventId = payload.defense_response_event_id ?? formulaContext.defense_response_event_id;
  const responseAttackSuccess = payload.response_attack_success ?? formulaContext.response_attack_success;
  const responseMultiplier = asRecord(ruleDetails?.response_multiplier);
  const powerMultiplier = asRecord(ruleDetails?.power_multiplier);
  const attackResponseRule = asRecord(ruleDetails?.attack_skill_response_rule);
  const conditionFlags = asRecord(payload.condition_flags) ?? asRecord(ruleDetails?.condition_flags);

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <CardTitle>最近伤害反馈</CardTitle>
          <Badge variant={defenseSkillId ? "success" : "secondary"}>
            {defenseSkillId ? "已带入防御上下文" : "无防御上下文"}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div className="grid grid-cols-3 gap-2">
          <Metric label="伤害事件" value={compactEventValue(result.damage_event.event_id)} />
          <Metric label="战斗事件" value={compactEventValue(result.battle_event.event_id)} />
          <Metric label="快照" value={compactEventValue(result.snapshot_id)} />
        </div>
        <div className="grid grid-cols-3 gap-2">
          <Metric label="防御技能" value={compactEventValue(defenseSkillId)} />
          <Metric label="来源事件" value={compactEventValue(defenseEventId)} />
          <Metric label="应对攻击" value={formatOptionalBool(responseAttackSuccess)} />
        </div>
        {attackResponseRule || responseMultiplier || powerMultiplier ? (
          <div className="grid grid-cols-3 gap-2">
            <Metric label="攻击应对" value={String(attackResponseRule?.target ?? "--")} />
            <Metric label="应对倍数" value={String(responseMultiplier?.value ?? "--")} />
            <Metric label="威力倍数" value={String(powerMultiplier?.value ?? "--")} />
          </div>
        ) : null}
        {conditionFlags ? (
          <FlagList title="条件标记" flags={conditionFlags} />
        ) : null}
        {reductionItems.length > 0 ? (
          <div className="space-y-2">
            {reductionItems.map((item, index) => (
              <div key={`${result.damage_event.event_id}-reduction-${index}`} className="rounded-xl border bg-raised/60 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="success">减伤 {String(item.reduction ?? "--")}</Badge>
                  <Badge variant="outline">{String(item.source_name ?? item.source_id ?? "--")}</Badge>
                  {item.condition ? <Badge variant="secondary">{String(item.condition)}</Badge> : null}
                </div>
                <div className="mt-2 text-xs text-muted-foreground">
                  来源：{String(item.source_type ?? "--")}，目标：{String(item.target ?? "--")}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="rounded-xl border bg-raised/60 p-3 text-muted-foreground">
            本次伤害没有解析出可用减伤项；若你刚刚记录了防御技能，请确认伤害发生在同一回合、受击方一致，且防御技能规则已入库。
          </div>
        )}
        <div className="grid grid-cols-3 gap-2">
          <Metric label="推导状态" value={String(inference.status ?? "--")} />
          <Metric label="推导属性" value={String(inference.inferred_stat_count ?? "--")} />
          <Metric label="未知因素" value={String(inference.unknown_factor_count ?? "--")} />
        </div>
      </CardContent>
    </Card>
  );
}

function FlagList({ title, flags }: { title: string; flags: Record<string, unknown> }) {
  const enabledFlags = Object.entries(flags).filter(([, value]) => value === true);
  if (enabledFlags.length === 0) {
    return null;
  }
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="text-xs font-medium text-muted-foreground">{title}</div>
      <div className="mt-2 flex flex-wrap gap-2">
        {enabledFlags.map(([key]) => (
          <Badge key={key} variant="secondary">
            {formatConditionFlagName(key)}
          </Badge>
        ))}
      </div>
    </div>
  );
}

function SkillOperationItem({ item }: { item: Record<string, unknown> }) {
  const status = String(item.status ?? "unknown");
  const variant = status === "executed" ? "success" : status === "skipped" ? "secondary" : "warning";
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={variant}>{formatOperationStatus(status)}</Badge>
        <Badge variant="outline">{String(item.operation ?? "--")}</Badge>
        {item.effect_name ? <span className="font-semibold">{String(item.effect_name)}</span> : null}
        {!item.effect_name && item.effect_id ? <span className="font-semibold">{String(item.effect_id)}</span> : null}
      </div>
      <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-muted-foreground">
        {item.target ? <span>目标：{String(item.target)}</span> : null}
        {item.owner_side ? <span>归属：{sideName(String(item.owner_side))}</span> : null}
        {item.owner_elf_id ? <span>精灵：{compactEventValue(item.owner_elf_id)}</span> : null}
        {item.effect_instance_id ? <span>实例：{compactEventValue(item.effect_instance_id)}</span> : null}
        {item.layers_before !== undefined || item.layers_after !== undefined ? (
          <span>
            层数：{String(item.layers_before ?? "--")} -&gt; {String(item.layers_after ?? "--")}
          </span>
        ) : null}
        {item.reason ? <span>原因：{String(item.reason)}</span> : null}
        {item.condition ? <span>条件：{String(item.condition)}</span> : null}
      </div>
      {Array.isArray(item.removed_effects) && item.removed_effects.length > 0 ? (
        <div className="mt-2 text-xs text-muted-foreground">
          替换移除：{item.removed_effects.filter(isRecord).map((effect) => String(effect.effect_id ?? "--")).join("、")}
        </div>
      ) : null}
      {Array.isArray(item.changed_effects) && item.changed_effects.length > 0 ? (
        <div className="mt-2 text-xs text-muted-foreground">
          层数变更：
          {item.changed_effects
            .filter(isRecord)
            .map((effect) => `${String(effect.effect_id ?? "--")} ${String(effect.layers_before ?? "--")}→${String(effect.layers_after ?? "--")}`)
            .join("、")}
        </div>
      ) : null}
    </div>
  );
}

function parseEventPayload(rawJson?: string | null): Record<string, unknown> {
  if (!rawJson) return {};
  try {
    const value = JSON.parse(rawJson) as unknown;
    return isRecord(value) ? value : {};
  } catch {
    return {};
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return isRecord(value) ? value : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function formatOptionalBool(value: unknown) {
  if (value === true) return "成功";
  if (value === false) return "失败";
  return "未指定";
}

function formatConditionFlagName(value: string) {
  const names: Record<string, string> = {
    actor_moves_before_target: "先于目标行动",
    actor_moves_after_target: "后于目标行动",
    target_switched_this_turn: "目标本回合切换",
    defender_switched_this_turn: "防御方本回合切换",
    self_switched_this_turn: "我方本回合切换",
    enemy_switched_this_turn: "敌方本回合切换",
    post_damage_defeat_condition: "本次击败目标",
  };
  return names[value] ?? value;
}

function formatOperationStatus(status: string) {
  if (status === "executed") return "已执行";
  if (status === "skipped") return "跳过";
  if (status === "unknown") return "待确认";
  return status;
}

function compactEventValue(value: unknown) {
  if (typeof value !== "string" || !value) return "--";
  return value.length > 16 ? `${value.slice(0, 10)}...` : value;
}

function EndTurnSummary({ result }: { result: EndTurnResult }) {
  const eventCount = result.settlement_events.length;

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <CardTitle>最近回合结算</CardTitle>
          <Badge variant={result.settlement_status === "settled" ? "success" : "warning"}>
            {result.settlement_status}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <div className="grid grid-cols-4 gap-2">
          <Metric label="已结回合" value={result.ended_turn_number} />
          <Metric label="当前回合" value={result.next_turn_number} />
          <Metric label="结算事件" value={eventCount} />
          <Metric label="快照" value={result.snapshot_id.slice(0, 8)} />
        </div>
        {eventCount > 0 ? (
          <div className="space-y-2">
            {result.settlement_events.slice(0, 6).map((item, index) => (
              <SettlementEventItem key={`${result.battle_event.event_id}-${index}`} item={item} />
            ))}
            {eventCount > 6 ? (
              <div className="text-xs text-muted-foreground">还有 {eventCount - 6} 条结算事件，请在时间线查看完整记录。</div>
            ) : null}
          </div>
        ) : (
          <div className="rounded-xl border bg-muted/40 p-3 text-muted-foreground">
            本回合没有产生自动结算事件。
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function SettlementEventItem({ item }: { item: Record<string, unknown> }) {
  const observationResult =
    typeof item.observation_result === "object" && item.observation_result !== null
      ? (item.observation_result as Record<string, unknown>)
      : null;

  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="outline">{String(item.status ?? "event")}</Badge>
        {item.settlement_phase ? <Badge variant="secondary">{String(item.settlement_phase)}</Badge> : null}
        {item.effect_id ? <span className="font-semibold">{String(item.effect_id)}</span> : null}
      </div>
      <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-muted-foreground">
        {item.target_side ? <span>目标：{String(item.target_side)} / {String(item.target_elf_id ?? "--")}</span> : null}
        {item.damage_value !== undefined ? <span>伤害：{String(item.damage_value)}</span> : null}
        {item.layers_before !== undefined || item.layers_after !== undefined ? (
          <span>
            层数：{String(item.layers_before ?? "--")} -&gt; {String(item.layers_after ?? "--")}
          </span>
        ) : null}
        {item.reason ? <span>原因：{String(item.reason)}</span> : null}
      </div>
      {observationResult ? (
        <div className="mt-2 text-xs text-muted-foreground">
          实时估计反馈：推导 {String(observationResult.inferred_stat_count ?? "--")} 项，影响{" "}
          {Array.isArray(observationResult.affected_stats)
            ? observationResult.affected_stats.join("、") || "--"
            : "--"}
        </div>
      ) : null}
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 font-semibold">{value}</div>
    </div>
  );
}

function TeamPanel({
  disabled,
  title,
  side,
  elves,
  activeElfId,
  onSwitch,
  onReturn,
  onSelectEstimate,
}: {
  disabled: boolean;
  title: string;
  side: Side;
  elves: BattleElfStateDict[];
  activeElfId?: string | null;
  onSwitch: (elfId: string) => void;
  onReturn?: (elfId: string) => void;
  onSelectEstimate?: (elfId: string) => void;
}) {
  return (
    <Card>
      <CardHeader className="p-1.5 pb-1">
        <CardTitle className="flex items-center gap-1.5 text-xs">
          <span className={cn("h-2 w-2 rounded-full", side === "self" ? "bg-self shadow-glow-sm" : "bg-enemy")} />
          {title}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-1 p-1 pt-0">
        {elves.map((elf) => (
          <TeamRosterItem
            key={elf.elf_id}
            elf={elf}
            active={elf.elf_id === activeElfId}
            disabled={disabled}
            onSwitch={() => onSwitch(elf.elf_id)}
            onReturn={onReturn ? () => onReturn(elf.elf_id) : undefined}
            onSelectEstimate={onSelectEstimate ? () => onSelectEstimate(elf.elf_id) : undefined}
          />
        ))}
      </CardContent>
    </Card>
  );
}

function TeamRosterItem({
  elf,
  active,
  disabled,
  onSwitch,
  onReturn,
  onSelectEstimate,
}: {
  elf: BattleElfStateDict;
  active: boolean;
  disabled: boolean;
  onSwitch: () => void;
  onReturn?: () => void;
  onSelectEstimate?: () => void;
}) {
  const name = battleElfDisplayName(elf) ?? elf.elf_id;
  const avatar = elf.effective_form_source === "runtime_form" && elf.effective_elf_id !== elf.elf_id
    ? elf.effective_avatar ?? elf.avatar
    : elf.avatar;
  const maxHp = statBlockFromUnknown(elf.effective_panel_stats)?.hp
    ?? statBlockFromStatsJson(elf.panel_stats_json)?.hp;
  const isSelf = elf.side === "self";
  const hpPercent = typeof elf.current_hp_percent === "number"
    ? Math.max(0, Math.min(100, elf.current_hp_percent))
    : null;
  const hpFillClass = hpPercent === null
    ? "bg-muted-foreground/40"
    : hpPercent <= 20
      ? "bg-destructive"
      : hpPercent <= 50
        ? "bg-warning"
        : "bg-success";
  const hpTitle = `${elf.current_hp_value ?? "--"} / ${maxHp ?? "--"} HP`;
  return (
    <details className={cn(
      "overflow-hidden rounded-md border bg-raised/30",
      active && (isSelf ? "border-self/45 bg-self/5" : "border-enemy/45 bg-enemy/5"),
    )}>
      <summary title={`${active ? "上场 · " : ""}${name} · ${hpTitle}`} className="flex cursor-pointer list-none items-center gap-1 p-1 [&::-webkit-details-marker]:hidden">
        <span className="relative shrink-0">
          <AvatarImage src={avatar} alt="" fallback={name} className="h-6 w-6 whitespace-nowrap rounded-md text-[10px]" />
          {active ? <span className={cn("absolute -bottom-0.5 -right-0.5 h-2 w-2 rounded-full border border-card", isSelf ? "bg-self" : "bg-enemy")} /> : null}
        </span>
        <span className="min-w-0 flex-1">
          {active && <span className="sr-only">上场</span>}
          <span className="mb-0.5 flex items-center justify-between gap-1">
            <span className="truncate text-[10px] font-medium">{name}</span>
            <span className="shrink-0 text-[9px] tabular-nums text-muted-foreground">
              {hpPercent === null ? "--" : `${Math.ceil(hpPercent)}%`}
            </span>
          </span>
          <span className="block h-1 overflow-hidden rounded-full bg-background/80">
            <span className={cn("block h-full rounded-full", hpFillClass)} style={{ width: `${hpPercent ?? 0}%` }} />
          </span>
        </span>
      </summary>
      <div className="space-y-1 border-t p-1">
        <div className="text-[10px] text-muted-foreground"><EnergyPips compact value={elf.energy ?? 0} /></div>
        <div className="grid gap-1">
          {!active ? <Button disabled={disabled} className="h-7 px-1 text-xs" size="sm" variant="outline" onClick={onSwitch}>切换上场</Button> : null}
          {active && onReturn ? <Button disabled={disabled} className="h-7 px-1 text-xs" size="sm" variant="outline" onClick={onReturn}>返场</Button> : null}
          {onSelectEstimate ? <Button className="h-7 px-1 text-xs" size="sm" variant="ghost" onClick={onSelectEstimate}>查看估算</Button> : null}
        </div>
      </div>
    </details>
  );
}

function SkillSlotRuntimeList({
  battleId,
  ownerSide,
  ownerElfId,
  skillSlots,
  view,
}: {
  battleId: string;
  ownerSide?: Side;
  ownerElfId: string;
  skillSlots: BattleSkillSlotDict[];
  view: SkillView;
}) {
  const [extraSkillId, setExtraSkillId] = useState<string | null>(null);
  const [extraSkill, setExtraSkill] = useState<SkillDefinitionOut | null>(null);
  const isEnemy = ownerSide === "enemy";
  const primarySlots = Array.from({ length: 4 }, (_, index) => {
    return skillSlots.find((slot) => slot.slot_index === index) ?? null;
  });
  const runtimeExtraSlots = skillSlots.filter((slot) => slot.slot_index >= 4);
  const attackerElementTypes = skillSlots.find((slot) => slot.attacker_element_types)?.attacker_element_types ?? [];
  const extraPreview = extraSkill ? buildStaticSkillPreview(extraSkill, attackerElementTypes) : null;
  const discovered = primarySlots.filter(Boolean).length;
  return (
    <div className="space-y-3">
      <div className="flex min-h-5 items-center justify-between gap-2">
        <span className="text-xs font-semibold">{isEnemy ? "敌方技能槽" : "携带技能"}</span>
        {isEnemy ? <Badge variant="outline">已发现 {discovered}/4</Badge> : null}
      </div>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,164px),1fr))] items-start gap-2">
        {primarySlots.map((slot, index) => slot ? (
          <SkillSlotCard
            key={slot.slot_id}
            label={`${isEnemy ? "已发现" : "携带"} ${index + 1}`}
            slot={slot}
            battleId={battleId}
            view={view}
          />
        ) : null)}
      </div>
      {discovered < 4 && (
        <p className="text-xs text-muted-foreground">
          {isEnemy ? "录入敌方使用的技能或伤害后，自动补充未知技能。" : `还有 ${4 - discovered} 个空技能槽`}
        </p>
      )}
      <div>
        {runtimeExtraSlots.length > 0 ? (
          <div className="mb-3 space-y-2">
            {runtimeExtraSlots.map((slot, index) => (
              <SkillSlotCard
                key={slot.slot_id}
                label={`${isEnemy ? "已发现额外" : "已确认额外"} ${index + 1}`}
                slot={slot}
                battleId={battleId}
                view={view}
              />
            ))}
          </div>
        ) : null}
        <details className="rounded-lg border bg-raised/50 p-2 text-xs">
          <summary className="cursor-pointer font-medium">{isEnemy ? "预览敌方额外技能" : "预览临时技能"}{extraSkill ? ` · ${extraSkill.skill_name}` : ""}</summary>
          <SkillSearchSelect
            elfId={ownerElfId}
            label={isEnemy ? "选择敌方额外技能" : "选择临时技能"}
            value={extraSkillId}
            onChange={(id, item) => {
              setExtraSkillId(id);
              setExtraSkill(item);
            }}
            placeholder={isEnemy ? "搜索敌方战斗中额外获得或变换出的技能" : "搜索战斗中额外获得或变换出的技能"}
            resultsMode="focus"
          />
          {extraPreview ? (
            <div className="mt-2 space-y-2">
              {shouldShowSkillEffectPreview(
                extraSkill?.skill_category,
                extraSkill?.raw_description,
                extraSkill?.effect_operations_json,
              ) ? (
                <SkillEffectPreviewPanel
                  description={extraSkill?.raw_description}
                  rawOperationsJson={extraSkill?.effect_operations_json}
                />
              ) : null}
              <SkillPowerPreviewLine preview={extraPreview} />
              <Button
                className="h-7 w-full"
                size="sm"
                variant="outline"
                type="button"
                onClick={() => { if (extraSkill) view.onSelect(extraSkill); }}
              >
                选为本回合行动
              </Button>
            </div>
          ) : (
            <div className="mt-2 text-xs text-muted-foreground">
              {isEnemy
                ? "这里只用于手动预览敌方额外技能；真正记录请在敌方使用技能或造成伤害时录入技能。"
                : "用于记录变换、复制或额外获得的技能；当前仅作为工作台选择槽，不写入战斗状态。"}
            </div>
          )}
        </details>
      </div>
    </div>
  );
}

function SkillSlotCard({
  label,
  slot,
  battleId,
  view,
}: {
  label: string;
  slot: BattleSkillSlotDict;
  battleId: string;
  view: SkillView;
}) {
  const queryClient = useQueryClient();
  const [runtimeExpanded, setRuntimeExpanded] = useState(false);
  const [powerDraft, setPowerDraft] = useState("");
  const updateRuntime = useMutation({
    mutationFn: ({ slotId, currentPower }: { slotId: string; currentPower: number | null }) =>
      api.battles.updateSkillSlotRuntime(battleId, slotId, {
        current_power: currentPower,
        notes: currentPower === null ? "手动清除技能槽威力覆盖" : "手动填写技能槽威力覆盖",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["battle-state", battleId] });
      queryClient.invalidateQueries({ queryKey: ["timeline", battleId] });
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate"] });
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate-evidence"] });
      setRuntimeExpanded(false);
    },
  });

  return (
    <SkillDamagePreview slot={slot} view={view}>
      <span className="text-muted-foreground">{label} · {slot.is_virtual ? "补齐" : "运行"}</span>
      <SkillBasics slot={slot} />
      <SkillSlotEffectBadges effects={slot.skill_slot_effects ?? []} />
      <div>
        <button
          type="button"
          className="flex items-center gap-1 text-[10px] font-medium text-primary hover:underline"
          onClick={() => {
            setPowerDraft(slot.current_power !== null && slot.current_power !== undefined ? String(slot.current_power) : "");
            setRuntimeExpanded((current) => !current);
          }}
        >
          {runtimeExpanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          调整技能威力
        </button>
        {runtimeExpanded ? (
          <div className="mt-2 rounded-lg border border-primary/15 bg-primary/5 p-2">
            <div className="text-[10px] text-muted-foreground">
              手动填写后会优先参与理论伤害和伤害事件计算；留空并清除则回到技能基础威力。
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <Input
                className="h-8 w-24"
                type="number"
                min={0}
                max={999}
                value={powerDraft}
                placeholder={slot.static_base_power !== null && slot.static_base_power !== undefined ? String(slot.static_base_power) : "威力"}
                onChange={(event) => setPowerDraft(event.target.value)}
              />
              <Button
                size="sm"
                className="h-8"
                disabled={updateRuntime.isPending}
                onClick={() => {
                  const trimmed = powerDraft.trim();
                  if (!trimmed) return;
                  const nextPower = Math.max(0, Math.min(999, Math.trunc(Number(trimmed))));
                  if (!Number.isFinite(nextPower)) return;
                  updateRuntime.mutate({ slotId: slot.slot_id, currentPower: nextPower });
                }}
              >
                保存
              </Button>
              <Button
                size="sm"
                variant="outline"
                className="h-8"
                disabled={updateRuntime.isPending || slot.current_power === null || slot.current_power === undefined}
                onClick={() => updateRuntime.mutate({ slotId: slot.slot_id, currentPower: null })}
              >
                清除
              </Button>
            </div>
            {updateRuntime.error ? (
              <div className="mt-2 text-[11px] text-destructive">
                保存失败：{String((updateRuntime.error as Error).message)}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
      <SkillPowerPreviewLine
        preview={slot.power_preview}
        fallbackPower={slot.current_power ?? slot.static_base_power}
      />
    </SkillDamagePreview>
  );
}

function SkillBasics({ slot }: { slot: BattleSkillSlotDict }) {
  const description = slot.skill_description || slot.raw_description;
  return (
    <div className="mt-1 text-[11px] text-muted-foreground">
      <div className="flex flex-wrap gap-x-2 gap-y-1">
        <span>{elementTypeName(slot.element_type)} · {skillCategoryName(slot.skill_category)}</span>
        <span>费用 {slot.effective_energy_cost ?? slot.current_energy_cost ?? slot.base_energy_cost ?? "--"}</span>
        <span>威力 {slot.current_power ?? slot.static_base_power ?? "--"}{slot.current_power != null && "（覆盖）"}</span>
      </div>
      {shouldShowSkillEffectPreview(slot.skill_category, description, slot.effect_operations_json) && (
        <SkillEffectPreviewPanel description={description} rawOperationsJson={slot.effect_operations_json} />
      )}
    </div>
  );
}

function SkillEffectPreviewPanel({
  description,
  rawOperationsJson,
}: {
  description?: string | null;
  rawOperationsJson?: string | null;
}) {
  const displayDescription = description ?? originalDescriptionFromRawOperations(rawOperationsJson);
  return (
    <div className="mt-2 rounded-lg border border-border bg-raised/80 px-2 py-1.5 text-[10px] leading-5 text-foreground/80 shadow-sm">
      {displayDescription ?? "暂无原始技能描述"}
    </div>
  );
}

function shouldShowSkillEffectPreview(
  skillCategory?: string | null,
  description?: string | null,
  rawOperationsJson?: string | null,
) {
  return Boolean(
    description
    || rawOperationsJson
    || skillCategory === "status"
    || skillCategory === "change"
    || skillCategory === "support"
    || skillCategory === "状态"
    || skillCategory === "变化"
    || skillCategory === "辅助",
  );
}

function originalDescriptionFromRawOperations(rawOperationsJson?: string | null): string | null {
  if (!rawOperationsJson) return null;
  try {
    const operations = JSON.parse(rawOperationsJson);
    if (!Array.isArray(operations)) return null;
    const descriptions = operations
      .filter(isRecord)
      .map((operation) => asString(operation.raw_description) ?? asString(operation.notes))
      .filter((value): value is string => Boolean(value));
    return descriptions.length > 0 ? [...new Set(descriptions)].join("；") : null;
  } catch {
    return null;
  }
}

function SkillPowerPreviewLine({
  preview,
  fallbackPower,
}: {
  preview?: BattleSkillSlotDict["power_preview"];
  fallbackPower?: number | null;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!preview || preview.status === "skill_definition_missing") {
    return <div className="mt-2 text-[10px] text-muted-foreground">威力预览 --</div>;
  }
  if (preview.status === "no_power") {
    return <div className="mt-2 text-[10px] text-muted-foreground">变化/状态技能，暂无威力</div>;
  }
  const multipliers = preview.multipliers ?? {};
  const effectivePower = preview.effective_display_power_text ?? preview.effective_display_power ?? fallbackPower ?? "--";
  return (
    <div className="mt-2 rounded-lg border border-accentv/20 bg-accentv/10 px-2 py-1.5 text-[10px]">
      <button
        type="button"
        className="flex w-full items-center justify-between gap-2 text-left"
        onClick={(event) => {
          event.stopPropagation();
          setExpanded((value) => !value);
        }}
      >
        <span className="flex min-w-0 items-center gap-1 text-accentv">
          {expanded ? <ChevronDown className="h-3.5 w-3.5 shrink-0" /> : <ChevronRight className="h-3.5 w-3.5 shrink-0" />}
          <span className="font-medium">估算威力</span>
        </span>
        <span className="font-semibold text-accentv">{effectivePower}</span>
      </button>
      {expanded ? (
        <div className="mt-2 flex flex-wrap gap-x-2 gap-y-1 border-t border-accentv/20 pt-2 text-muted-foreground">
          <span>本系 x{multipliers.stab ?? "1"}</span>
          <span>攻防状态 x{multipliers.stat_stage ?? "1"}</span>
          <span>天气 x{multipliers.weather ?? "1"}</span>
          <span>威力状态 x{multipliers.skill_power ?? "1"}</span>
        </div>
      ) : null}
    </div>
  );
}

function buildStaticSkillPreview(
  skill: SkillDefinitionOut,
  attackerElementTypes: string[],
): BattleSkillSlotDict["power_preview"] {
  if (skill.base_power == null) {
    return {
      status: "no_power",
      base_power: null,
      effective_display_power: null,
      preview_scope: "temporary_skill_static_only",
    };
  }
  const stabMultiplier = skill.element_type && attackerElementTypes.includes(skill.element_type) ? 1.25 : 1;
  const effectivePower = skill.base_power * stabMultiplier;
  return {
    status: "resolved",
    base_power: skill.base_power,
    static_base_power: skill.base_power,
    effective_display_power: effectivePower,
    effective_display_power_text: String(effectivePower),
    preview_scope: "temporary_skill_static_only",
    multipliers: {
      stab: String(stabMultiplier),
      stat_stage: "1",
      weather: "1",
      skill_power: "1",
    },
  };
}

function SkillSlotEffectBadges({ effects }: { effects: BattleEffectInstanceDict[] }) {
  const activeEffects = effects.filter((effect) => effect.is_active !== false);
  if (activeEffects.length === 0) return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1.5">
      <span className="rounded-full bg-accenti/10 px-1.5 py-0.5 text-[10px] font-medium text-accenti">
        特性
      </span>
      <div className="flex flex-wrap gap-1">
        {activeEffects.map((effect) => {
          const name = typeof effect.effect_name === "string" && effect.effect_name
            ? effect.effect_name
            : effect.effect_id;
          const layers = Number(effect.layers ?? 1);
          const remaining = typeof effect.remaining_uses === "number"
            ? `剩${effect.remaining_uses}次`
            : "";
          const layerText = Number.isFinite(layers) && layers !== 1 ? ` ×${layers}` : "";
          const groupText = typeof effect.display_group === "string" && effect.display_group
            ? effect.display_group
            : "--";
          const polarityText = typeof effect.polarity === "string" && effect.polarity
            ? effect.polarity
            : "--";
          return (
            <span
              key={effect.instance_id}
              className="group relative inline-flex"
              tabIndex={0}
              onClick={(event) => event.stopPropagation()}
            >
              <Badge
                variant="outline"
                className="border-accenti/25 bg-raised/60 px-1.5 py-0 text-[10px] text-accenti shadow-sm"
              >
                {name}{layerText}{remaining ? ` · ${remaining}` : ""}
              </Badge>
              <span className="pointer-events-none absolute bottom-full left-0 z-30 mb-2 hidden w-64 rounded-lg border border-accenti/20 bg-raised/60 p-2 text-[10px] leading-5 text-foreground/80 shadow-lg group-hover:block group-focus:block">
                <span className="block font-semibold text-accenti">{name}{layerText}</span>
                <span className="mt-1 block text-muted-foreground">状态ID：{effect.effect_id}</span>
                <span className="block text-muted-foreground">层数：{Number.isFinite(layers) ? layers : "--"}</span>
                <span className="block text-muted-foreground">分组：{groupText} · 极性：{polarityText}</span>
                {remaining ? <span className="block text-muted-foreground">剩余使用：{effect.remaining_uses} 次</span> : null}
                <span className="mt-1 block border-t border-accenti/15 pt-1 text-accenti">
                  技能槽侧修正：绑定当前精灵的这个技能，通常在技能卡展示，不进入普通状态栏。
                </span>
              </span>
            </span>
          );
        })}
      </div>
    </div>
  );
}

function apiErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message || `请求失败（HTTP ${error.status}）`;
  }
  return error instanceof Error ? error.message : String(error);
}

function hasRuntimeFormDisplay(elf?: BattleElfStateDict | null): boolean {
  return Boolean(
    elf?.effective_form_source === "runtime_form"
    && typeof elf.effective_elf_id === "string"
    && elf.effective_elf_id !== elf.elf_id,
  );
}

function battleElfDisplayName(elf?: BattleElfStateDict | null): string | null {
  if (!elf) return null;
  if (hasRuntimeFormDisplay(elf)) {
    return elf.effective_elf_name ?? elf.effective_elf_id ?? elf.elf_name ?? elf.elf_id;
  }
  return elf.elf_name ?? elf.elf_id;
}

function RuntimeFormControl({
  elf,
  disabled,
  onRuntimeFormChange,
}: {
  elf: BattleElfStateDict;
  disabled?: boolean;
  onRuntimeFormChange?: (stateId: string, effectiveElfId: string | null) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [selectedElfId, setSelectedElfId] = useState<string | null>(
    typeof elf.runtime_form_elf_id === "string" ? elf.runtime_form_elf_id : elf.elf_id,
  );
  const evolutionChainQuery = useQuery({
    queryKey: ["elf", elf.elf_id, "evolution-chain"],
    queryFn: () => api.elves.evolutionChain(elf.elf_id),
    enabled: expanded && Boolean(elf.elf_id),
    retry: false,
  });

  useEffect(() => {
    setSelectedElfId(typeof elf.runtime_form_elf_id === "string" ? elf.runtime_form_elf_id : elf.elf_id);
  }, [elf.state_id, elf.runtime_form_elf_id, elf.elf_id]);

  if (!elf.state_id || !onRuntimeFormChange) return null;

  const isRuntimeForm = elf.effective_form_source === "runtime_form";
  const currentEffective = isRuntimeForm
    ? `${elf.effective_elf_name ?? elf.effective_elf_id}（原：${elf.elf_name ?? elf.elf_id}）`
    : "原始形态";
  const chainStages = evolutionChainQuery.data?.stages ?? [];
  const hasChainStages = chainStages.length > 0;
  const selectedStage = chainStages.find((stage) => stage.elf_id === selectedElfId);
  const applyRuntimeForm = (targetElfId: string | null) => {
    const effectiveElfId = targetElfId && targetElfId !== elf.elf_id ? targetElfId : null;
    const currentRuntimeElfId =
      isRuntimeForm && typeof elf.runtime_form_elf_id === "string" ? elf.runtime_form_elf_id : null;
    if (effectiveElfId === currentRuntimeElfId) return;
    onRuntimeFormChange(elf.state_id!, effectiveElfId);
  };
  const applySelected = () => applyRuntimeForm(selectedElfId);

  return (
    <div className="text-xs">
      <Button
        className="h-auto min-h-6 gap-1 px-1"
        size="sm"
        variant={isRuntimeForm ? "outline" : "ghost"}
        type="button"
        onClick={() => setExpanded((value) => !value)}
      >
        {expanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
        {isRuntimeForm ? currentEffective : "切换形态"}
      </Button>
      {expanded ? (
        <div className="mt-2 rounded-xl border bg-raised/60 p-2">
          {hasChainStages ? (
            <RuntimeFormChainSelect
              stages={chainStages}
              originalElfId={elf.elf_id}
              value={selectedElfId}
              onChange={setSelectedElfId}
              onApply={applyRuntimeForm}
              disabled={disabled}
            />
          ) : (
            <>
              <div className="mb-2 rounded-lg border border-warning/25 bg-warning/10 px-2 py-1 text-[11px] text-warning">
                {evolutionChainQuery.isLoading
                  ? "正在加载进化链可选形态..."
                  : "暂未录入该精灵的进化链数据，保留全局搜索作为兜底。"}
              </div>
              <ElfSearchSelect
                label="选择有效形态"
                value={selectedElfId}
                onChange={(id) => setSelectedElfId(id)}
                placeholder="搜索兜底形态"
                resultsMode="focus"
              />
            </>
          )}
          {selectedStage ? (
            <div className="mt-2 rounded-lg border border-primary/20 bg-raised/60 px-2 py-1 text-[11px] text-primary">
              已选进化阶段 {selectedStage.stage_index}：{selectedStage.elf_name}
            </div>
          ) : null}
          <div className="mt-2 flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              type="button"
              disabled={disabled || !selectedElfId}
              onClick={applySelected}
            >
              应用所选形态
            </Button>
            <Button
              size="sm"
              variant="ghost"
              type="button"
              disabled={disabled || !isRuntimeForm}
              onClick={() => {
                setSelectedElfId(elf.elf_id);
                onRuntimeFormChange(elf.state_id!, null);
              }}
            >
              恢复原始形态
            </Button>
          </div>
          <div className="mt-1 text-muted-foreground">
            保留原有性格、资质与培养设置；只按有效形态重算面板，不触发切换、返场或入场副作用。
          </div>
        </div>
      ) : null}
    </div>
  );
}

function RuntimeFormChainSelect({
  stages,
  originalElfId,
  value,
  onChange,
  onApply,
  disabled,
}: {
  stages: ElfEvolutionStageOut[];
  originalElfId: string;
  value?: string | null;
  onChange: (elfId: string) => void;
  onApply?: (elfId: string) => void;
  disabled?: boolean;
}) {
  const handleSelect = (elfId: string) => {
    onChange(elfId);
    onApply?.(elfId);
  };

  return (
    <div className="space-y-2">
      <label className="text-sm font-medium">进化链形态</label>
      <Select
        value={value ?? originalElfId}
        disabled={disabled}
        onChange={(event) => handleSelect(event.target.value)}
      >
        {stages.map((stage) => (
          <option key={`${stage.chain_id}:${stage.elf_id}`} value={stage.elf_id}>
            {stage.stage_index}. {stage.elf_name}{stage.elf_id === originalElfId ? "（原始）" : ""}
          </option>
        ))}
      </Select>
      <div className="grid gap-1 rounded-xl border bg-raised/60 p-1">
        {stages.map((stage) => {
          const selected = stage.elf_id === value;
          return (
            <button
              key={`${stage.chain_id}:button:${stage.elf_id}`}
              type="button"
              disabled={disabled}
              className={cn(
                "flex items-center justify-between rounded-lg px-2 py-1.5 text-left transition hover:bg-muted",
                selected && "border border-primary bg-primary/10 text-primary",
                disabled && "cursor-not-allowed opacity-60",
              )}
              onClick={() => handleSelect(stage.elf_id)}
            >
              <span className="min-w-0 flex-1 truncate">
                {stage.stage_index}. {stage.elf_name}
              </span>
              <span className="ml-2 shrink-0 text-[10px] text-muted-foreground">
                速度种族 {stage.base_speed_talent}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ActiveSide({
  battleId,
  battle,
  effects,
  title,
  elf,
  skillSlots = [],
  estimatedStats,
  estimateSource = "unknown",
  estimateMatchedCount = 0,
  estimateNatureName,
  view,
  onRuntimeFormChange,
  runtimeFormChanging = false,
}: {
  battleId: string;
  battle: BattleOut;
  effects: BattleEffectInstanceDict[];
  title: string;
  elf?: BattleElfStateDict | null;
  skillSlots?: BattleSkillSlotDict[];
  estimatedStats?: StatBlock | null;
  estimateSource?: "default_config" | "expanded_config" | "base_talent" | "unknown";
  estimateMatchedCount?: number;
  estimateNatureName?: string | null;
  view: SkillView;
  onRuntimeFormChange?: (stateId: string, effectiveElfId: string | null) => void;
  runtimeFormChanging?: boolean;
}) {
  const hasRuntimeStats = hasPanelStats(elf?.panel_stats_json);
  const runtimeStats = statBlockFromStatsJson(elf?.panel_stats_json);
  const backendEffectiveStats = statBlockFromUnknown(elf?.effective_panel_stats);
  const displayEstimatedStats = !hasRuntimeStats ? estimatedStats ?? backendEffectiveStats : undefined;
  const hpStats = hasRuntimeStats ? runtimeStats ?? backendEffectiveStats : displayEstimatedStats;
  const hpSourceLabel = !hasRuntimeStats && hpStats ? "按当前估计配置显示" : null;
  const natureName =
    typeof elf?.nature_name === "string" && elf.nature_name
      ? elf.nature_name
      : estimateNatureName;
  const displayName = battleElfDisplayName(elf);
  const originalName = elf?.elf_name ?? elf?.elf_id;
  const isSelf = elf?.side === "self";
  return (
    <div
      className={cn(
        "min-w-0 rounded-xl border bg-raised/40 p-2.5",
        isSelf ? "border-self/35" : "border-enemy/35",
      )}
    >
      {elf ? (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <AvatarImage
              src={elf.effective_avatar || elf.avatar}
              alt={displayName ?? elf.elf_id}
              className="h-9 w-9 shrink-0"
            />
            <div className="min-w-[5rem] flex-1 break-words">
              <div className={cn("text-[11px] font-medium", isSelf ? "text-self" : "text-enemy")}>{title}</div>
              <div className="font-semibold">{displayName ?? elf.elf_id}</div>
              {hasRuntimeFormDisplay(elf) ? (
                <div className="text-xs text-muted-foreground">原始精灵：{originalName}</div>
              ) : null}
            </div>
            <EnergyPips value={elf.energy ?? 0} />
          </div>
          <HealthBar
            currentHpValue={elf.current_hp_value}
            currentHpPercent={elf.current_hp_percent}
            maxHp={hpStats?.hp}
            sourceLabel={hpSourceLabel}
          />
          <div className="flex flex-wrap items-center justify-between gap-x-2 text-xs text-muted-foreground">
            <span title={elf.nature_source ? `来源 · ${natureSourceName(String(elf.nature_source))}` : undefined}>
              性格 <span className="font-medium text-foreground">{natureName || "未知"}</span>
            </span>
            <RuntimeFormControl
              elf={elf}
              disabled={runtimeFormChanging}
              onRuntimeFormChange={onRuntimeFormChange}
            />
          </div>
          <BattleEffectBar key={elf.state_id ?? elf.elf_id} battle={battle} effects={effects} elf={elf} disabled={runtimeFormChanging} />
          <SkillSlotRuntimeList
            key={`${battleId}:${elf.elf_id}`}
            battleId={battleId}
            ownerSide={elf.side}
            ownerElfId={elf.effective_elf_id ?? elf.elf_id}
            skillSlots={skillSlots}
            view={view}
          />
          {!isSelf && !hasRuntimeStats && displayEstimatedStats ? (
            <div className="text-xs text-warning">
              {estimateSource === "expanded_config"
                ? `理论伤害按你选择的默认配置计算，命中 ${estimateMatchedCount} 项约束。`
                : estimateSource === "default_config"
                  ? "理论伤害使用默认配置估计，敌方真实面板尚未确认。"
                  : estimateSource === "base_talent"
                    ? "理论伤害使用种族值占位估计，等待观测或默认配置。"
                    : "理论伤害使用实时面板估计，敌方真实面板尚未确认。"}
            </div>
          ) : null}
          {!isSelf && !hasRuntimeStats && !displayEstimatedStats ? (
            <div className="text-xs text-muted-foreground">敌方面板未知，可在右侧设置默认配置。</div>
          ) : null}
        </div>
      ) : <div className="text-sm text-muted-foreground">{title} · 未选择上场精灵。</div>}
    </div>
  );
}

function hasPanelStats(rawJson?: string | null): boolean {
  if (!rawJson) return false;
  try {
    const value = JSON.parse(rawJson) as Partial<StatBlock>;
    return (
      Number.isFinite(value.hp)
      && Number.isFinite(value.physical_attack)
      && Number.isFinite(value.physical_defense)
      && Number.isFinite(value.magic_attack)
      && Number.isFinite(value.magic_defense)
      && Number.isFinite(value.speed)
    );
  } catch {
    return false;
  }
}

function statBlockFromStatsJson(rawJson?: string | null): StatBlock | undefined {
  if (!rawJson) return undefined;
  try {
    return statBlockFromUnknown(JSON.parse(rawJson));
  } catch {
    return undefined;
  }
}

function statBlockFromUnknown(value: unknown): StatBlock | undefined {
  if (!value || typeof value !== "object") return undefined;
  const stats = value as Partial<StatBlock>;
  if (
    Number.isFinite(stats.hp)
    && Number.isFinite(stats.physical_attack)
    && Number.isFinite(stats.physical_defense)
    && Number.isFinite(stats.magic_attack)
    && Number.isFinite(stats.magic_defense)
    && Number.isFinite(stats.speed)
  ) {
    return {
      hp: Number(stats.hp),
      physical_attack: Number(stats.physical_attack),
      physical_defense: Number(stats.physical_defense),
      magic_attack: Number(stats.magic_attack),
      magic_defense: Number(stats.magic_defense),
      speed: Number(stats.speed),
    };
  }
  return undefined;
}

function natureSourceName(value: string) {
  const names: Record<string, string> = {
    matched_player_build: "己方配置",
    enemy_default_config: "敌方估计",
  };
  return names[value] ?? value;
}
