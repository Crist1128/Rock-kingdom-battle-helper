import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Heart } from "lucide-react";
import { ApiError, api } from "@/lib/api";
import { useAppStore } from "@/store/useAppStore";
import { ElfAbility } from "@/components/ElfAbility";
import { AvatarImage } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { ElfSearchSelect } from "@/components/EntitySearchSelect";
import { Select } from "@/components/ui/select";
import { TemporarySkillPreview } from "@/components/battle/TemporarySkillPreview";
import { SelfBuildEditor } from "@/components/battle/SelfBuildEditor";
import { ReturnBonusPanel } from "@/components/battle/ReturnBonusPanel";
import { ThreatConfirmationPanel } from "@/components/battle/ThreatConfirmationPanel";
import { ResonancePanel } from "@/components/battle/ResonancePanel";
import type { ResonanceInput, ThreatConfirmationInput } from "@/types/api";
import { SpeedPreviewPanel } from "@/components/battle/SpeedPreviewPanel";
import { BattleEffectBar } from "@/components/battle/BattleEffectBar";
import { SkillDamagePreview, type SkillView } from "@/components/battle/SkillDamagePreview";
import { ElementTypeChip } from "@/components/ElementTypeChip";
import { EnergyPips } from "@/components/EnergyPips";
import { LevelEditor } from "@/components/battle/LevelEditor";
import { EnergyEditor } from "@/components/battle/EnergyEditor";
import { highlightedAttack, skillCost } from "@/components/battle/damageDisplay";
import type { AttackPreview } from "@/components/battle/healthProjection";
import { EstimatePanel, type EstimatePanelSelection } from "@/components/EstimatePanel";
import { EventTimeline } from "@/components/EventTimeline";
import { ActiveEffectsPanel } from "@/components/ActiveEffectsPanel";
import { ManualEventDrawer } from "@/components/ManualEventDrawer";
import { HealthBar } from "@/components/HealthBar";
import { Skeleton } from "@/components/ui/skeleton";
import { useConfirm } from "@/components/ui/confirm";
import { useToast } from "@/components/ui/toast";
import { cn, elementTypeName, phaseName, safeJsonParse, sideName, skillCategoryName } from "@/lib/utils";
import type { BattleOut, BattleEffectInstanceDict, BattleElfStateDict, BattleEventOut, BattleSkillSlotDict, DamageEventCreateResult, ElfEvolutionStageOut, EndTurnResult, Side, StatBlock } from "@/types/api";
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
  const [hoverSelf, setHoverSelf] = useState<string | null>(null);
  const [hoverEnemy, setHoverEnemy] = useState<string | null>(null);
  const [tempSelf, setTempSelf] = useState<BattleSkillSlotDict | null>(null);
  const [tempEnemy, setTempEnemy] = useState<BattleSkillSlotDict | null>(null);
  const [picked, setPicked] = useState<Partial<Record<Side, string>>>({});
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
    setPicked({});
  }, [currentBattleId, state?.battle.turn_number]);

  // 换宠时清除上一只精灵的愿力计划。同回合用尽后仍允许补录该次伤害。
  useEffect(() => {
    setPlannedActions((current) => current.self.skillId?.startsWith("core_wish_")
      ? { ...current, self: createEmptyAction() } : current);
  }, [selfActive?.elf_id]);
  useEffect(() => {
    setPlannedActions((current) => current.enemy.skillId?.startsWith("core_wish_")
      ? { ...current, enemy: createEmptyAction() } : current);
  }, [enemyActive?.elf_id]);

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

  const confirmThreat = useMutation({
    mutationFn: ({ battleId, input }: { battleId: string; input: ThreatConfirmationInput }) =>
      api.battles.confirmThreat(battleId, input),
    onSuccess: async (_, { battleId }) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["timeline", battleId] }),
        queryClient.invalidateQueries({ queryKey: ["enemy-estimate", battleId] }),
        queryClient.invalidateQueries({ queryKey: ["enemy-estimate-evidence", battleId] }),
        queryClient.invalidateQueries({ queryKey: ["battle-state", battleId] }),
      ]);
    },
    onError: (error) => toast(`确认威胁失败，${apiErrorText(error)}`, "error"),
  });

  const setMana = useMutation({
    mutationFn: ({ side, mana }: { side: Side; mana: number }) =>
      api.battles.createEvent(currentBattleId!, {
        event_type: "mana_set", target_side: side, turn_number: state!.battle.turn_number,
        payload_json: JSON.stringify({ mana }),
      }),
    onSuccess: refreshBattle,
    onError: (error) => toast("校正魔力失败，" + apiErrorText(error), "error"),
  });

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

  const resonance = useMutation({
    mutationFn: (data: ResonanceInput) => api.battles.resonance(currentBattleId!, data),
    onSuccess: (result, { side }) => {
      queryClient.setQueryData(["battle-state", result.battle.battle_id], result);
      const replacement = result.resonance?.[side]?.replacement;
      if (replacement && result.battle.battle_id === currentBattleId) {
        const oldId = replacement.previous_skill_id;
        setPlannedActions((actions) => oldId && actions[side].skillId === oldId
          ? { ...actions, [side]: createEmptyAction() } : actions);
        toast(`${sideName(side)}首槽已替换为${replacement.name}`, "success");
      }
      return refreshBattle();
    },
    onError: (error) => toast(`共鸣操作失败：${apiErrorText(error)}`, "error"),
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

  const choosingStep = useIsMutating({ mutationKey: ["step-choice", currentBattleId] }) > 0;
  const busy = confirmThreat.isPending || choosingStep || effectsChanging || finishBattle.isPending || endTurn.isPending || switchActiveElf.isPending
    || returnToField.isPending || changeRuntimeForm.isPending || resonance.isPending;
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
      [side]: current[side].skillId === skill.skill_id && !current[side].cancelled
        ? createEmptyAction()
        : {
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
    stateUpdatedAt: stateQuery.dataUpdatedAt,
    canAct,
    selectedSkillId: plannedActions[side].cancelled ? null : plannedActions[side].skillId,
    onHighlight: side === "self" ? setHoverSelf : setHoverEnemy,
    onTemporary: side === "self" ? setTempSelf : setTempEnemy,
    onSelect: (skill) => {
      setPicked(old => ({ ...old, [side]: skill.slot_id }));
      quickSelectSkillAction(side, skill);
    },
  });
  const views = { self: skillView("self", enemyActive), enemy: skillView("enemy", selfActive) };
  function incomingAttack(side: Side) {
    const view = views[side];
    if (view.refreshing || !view.defender) return;
    const hover = side === "self" ? hoverSelf : hoverEnemy;
    const owner = side === "self" ? selfActive : enemyActive;
    const temporary = side === "self" ? tempSelf : tempEnemy;
    return highlightedAttack([...slots[side], state?.resonance?.[side]?.wish, temporary],
      owner?.elf_id, view.defender, hover, view.selectedSkillId, picked[side]);
  }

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
          {state?.mana && state.battle.phase !== "preparation" && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {(["self", "enemy"] as const).map((side) => {
                const value = state.mana![side];
                const label = sideName(side) + "魔力";
                return (
                  <label key={side} title={label + "，可按游戏显示校正"} className="relative flex items-center gap-1 rounded-lg border bg-card px-2 py-1.5 focus-within:ring-2 focus-within:ring-primary">
                    {sideName(side)}
                    <span aria-hidden className="flex gap-0.5">
                      {[1, 2, 3, 4].map((n) => (
                        <Heart key={n} className={cn("size-3.5", n > value ? "text-muted-foreground/40" : side === "self" ? "fill-current text-teal-500" : "fill-current text-rose-500")} />
                      ))}
                    </span>
                    {value === 0 && <strong className="text-destructive">魔力耗尽</strong>}
                    <ChevronDown aria-hidden className="size-3 text-muted-foreground" />
                    <select
                      aria-label={label} value={value}
                      className="absolute inset-0 size-full cursor-pointer opacity-0 disabled:cursor-default"
                      disabled={!canAct || setMana.isPending || endTurn.isPending}
                      onChange={(event) => setMana.mutate({ side, mana: Number(event.target.value) })}
                    >
                      {[4, 3, 2, 1, 0].map((n) => <option value={n} key={n}>{n} 点魔力</option>)}
                    </select>
                  </label>
                );
              })}
              {state.mana.self !== state.mana.enemy && Math.min(state.mana.self, state.mana.enemy) === 0 && (
                <strong role="status">{state.mana.self > 0 ? "我方获胜" : "敌方获胜"}</strong>
              )}
            </div>
          )}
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
                <ReturnBonusPanel state={state} disabled={!canAct} />
                <ThreatConfirmationPanel state={state} disabled={!canAct}
                  onSubmit={(input) => confirmThreat.mutate({ battleId: state.battle.battle_id, input })} />
                <SpeedPreviewPanel preview={state.speed_preview} refreshing={damagePreviewRefreshing} />
                {state.resonance && (
                  <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,212px),1fr))] items-start gap-2">
                    {(["self", "enemy"] as const).map((side) => {
                      const elf = side === "self" ? selfActive : enemyActive;
                      const config = state.resonance?.[side];
                      return elf && config ? <ResonancePanel
                        key={`${state.battle.battle_id}-${side}-${elf.elf_id}-${config.magic}`}
                        elf={elf} config={config} turn={state.battle.turn_number}
                        view={views[side]} onSubmit={(data) => resonance.mutate(data)} /> : <div key={side} />;
                    })}
                  </div>
                )}
                <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,212px),1fr))] items-start gap-2">
                  <ActiveSide
                    battleId={state.battle.battle_id}
                    battle={state.battle}
                    effects={state.active_effects}
                    title="我方上场"
                    incoming={incomingAttack("enemy")}
                    elf={selfActive}
                    selfTeam={selfElves}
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
                    incoming={incomingAttack("self")}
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
            skillName: plannedActions.self.skillName,
            switchElfId: plannedActions.self.switchElfId,
          },
          enemy: {
            kind: plannedActions.enemy.kind,
            skillId: plannedActions.enemy.skillId,
            skillName: plannedActions.enemy.skillName,
            switchElfId: plannedActions.enemy.switchElfId,
          },
        }}
      />
    </div>
  );
}

function pendingRuleFacts(payload: Record<string, unknown>): Record<string, unknown>[] {
  if (!payload.completed_use) return [];
  const runtime = asRecord(payload.completion_runtime) ?? asRecord(payload.skill_runtime);
  const live = asRecord(runtime?.live_rule);
  if (!Array.isArray(live?.unknown)) return [];
  return live.unknown.filter((item): item is string => typeof item === "string")
    .map((reason) => ({ status: "unknown", operation: "待确认", reason }));
}

function SkillOperationSummary({ event }: { event: BattleEventOut }) {
  const payload = parseEventPayload(event.payload_json);
  const skillRuntime = asRecord(payload.skill_runtime);
  const charge = asRecord(skillRuntime?.charge);
  const live = asRecord(skillRuntime?.live_rule);
  const failed = payload.skill_completion === "interrupted"
    || ["interrupted", "defeated"].includes(String(payload.charge_release_outcome));
  const chargeLabel = charge?.phase === "charge_started" ? "已蓄力，下回合可释放"
    : charge?.phase === "charge_released" ? "释放蓄力，不重复扣费"
    : charge?.phase === "charge_bypassed" ? "本次免蓄力"
    : charge?.cancelled_skill_id ? "改选技能，原蓄力已取消"
    : charge?.bypass_effect_instance_id ? "已消耗下一次免蓄力" : null;
  const observedEnergyCost = typeof payload.observed_energy_cost === "number"
    ? payload.observed_energy_cost : null;
  const costChanges = Array.isArray(skillRuntime?.hook_results)
    ? skillRuntime.hook_results.filter((row) => isRecord(row) && row.status === "executed" && row.field === "current_energy_cost")
    : [];
  const results = [payload.effect_operation_results, payload.trait_results, skillRuntime?.charge_trait_results,
    charge?.state_operation_results, costChanges, pendingRuleFacts(payload)]
    .flatMap((items) => Array.isArray(items) ? items.filter(isRecord) : [])
    .flatMap((item) => isRecord(item.mirror_gain) ? [item, item.mirror_gain] : [item]);

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <CardTitle>最近技能效果</CardTitle>
          <Badge variant={results.some((item) => item.status === "executed") ? "success" : "warning"}>
            {results.length > 0 ? `${results.length} 条操作` : chargeLabel ? "蓄力" : "无结构化操作"}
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
            <Metric label="本次扣费" value={observedEnergyCost == null
              ? (skillRuntime.continuation ? "已扣费" : String(skillRuntime.effective_energy_cost ?? "--"))
              : `${observedEnergyCost}（实测）`} />
            <Metric label="单次费用" value={String(skillRuntime.unit_energy_cost ?? skillRuntime.static_energy_cost ?? "--")} />
            <Metric label="技能槽" value={compactEventValue(skillRuntime.slot_id)} />
          </div>
        ) : null}
        {Array.isArray(payload.live_rule_results) && payload.live_rule_results.some(
          row => isRecord(row) && row.operation === "schedule_stun" && row.status === "executed",
        ) && <p className="text-xs text-warning">下回合眩晕 · 离场或返场取消</p>}
        {chargeLabel && (
          <div className="rounded-xl bg-raised/60 p-3">
            {chargeLabel}
            {failed ? " · 未成功释放" : payload.skill_completion === "unknown" ? " · 释放结果未知"
              : live?.group === "charge" && charge?.phase !== "charge_started" && typeof skillRuntime?.current_power === "number"
                ? ` · 手动威力 ${skillRuntime.current_power}`
              : live?.group === "charge" && typeof live.power === "number" ? ` · 威力 ${live.power}`
              : live?.group === "charge" && Array.isArray(live.unknown) && live.unknown.length > 0
                ? " · 缺少结算信息" : ""}
          </div>
        )}
        {results.length > 0 ? (
          <div className="space-y-2">
            {results.map((item, index) => (
              <SkillOperationItem key={`${event.event_id}-${index}`} item={item} />
            ))}
          </div>
        ) : chargeLabel ? null : (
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
  const outcomes = [payload.trait_results, payload.effect_operation_results,
    payload.post_damage_effect_operation_results, pendingRuleFacts(payload)]
    .flatMap((items) => Array.isArray(items) ? items.filter(isRecord) : [])
    .filter((item) => item.status === "unknown"
      || (payload.live_rule_results && ["属性免疫", "电系免疫引电", "cannot_force_leave_on_entry_turn"].includes(String(item.reason)))
      || (item.status === "executed" && (
      (payload.live_rule_results && ["apply_effect", "resource_change", "modify_skill_slots", "clear_effects"].includes(String(item.operation))) ||
      ["next_attack_power", "self_leave_battlefield", "heal_from_damage_reduced"].includes(String(item.operation))
      || item.phase === "drain" || item.phase === "status_damage" || item.defense_response_event_id
    )));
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
        {payload.estimate_skipped_reason === "attack_choice_unknown" && (
          <p className="text-warning">技能选择或应对结果未知，仅记录实测伤害，不参与反推。</p>
        )}
        {payload.estimate_skipped_reason === "charge_source_unknown" && (
          <p className="rounded-xl bg-warning/10 p-3 text-warning">
            实测伤害已记录。蓄力来源未知，未补扣能量、补发技能收益或更新面板估计。
          </p>
        )}
        {payload.estimate_skipped_reason === "charge_power_unknown" && (
          <p className="rounded-xl bg-warning/10 p-3 text-warning">
            实测伤害已记录。蓄力期间的受击信息不完整，本次未更新面板估计。
          </p>
        )}
        {outcomes.map((item, index) => (
          <SkillOperationItem key={index} item={item} />
        ))}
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

const skillReasons: Record<string, string> = {
  cannot_force_leave_on_entry_turn: "本回合刚登场，不能离场",
  entry_turn_unknown: "登场时间未知，未标记离场",
  source_skill_changed: "原技能槽已变化，未把强化转给其他技能",
  no_matching_effects: "当前没有符合条件的效果",
  effect_instance_missing: "目标没有对应状态",
  confirm_defense_response: "二律背反已施加星陨，请确认应对防御是否成功后补录翻倍",
  missing_group_target: "本次组操作目标不明确，未自动调整状态",
  missing_effect_definition: "缺少所需状态定义，未执行转换，请检查数据包",
  unconfirmed_group_action: "本次技能或命中未确认，未执行组操作",
  defeat_growth_hit_unconfirmed: "本次攻击未确认命中，未发放击败成长",
  damage_reduced_missing: "无畏之心缺少本段实际减免量，未自动回血",
  response_defense_unconfirmed: "热身需要确认应对防御结果，未自动增加威力",
  wish_skill_missing: "旧记录未执行愿力冲击替换",
  cute_stage_unknown: "无法确定进化阶段，请按实战手动记录萌化和增益",
  cute_already_initial: "已退至最初形态",
  cute_not_increased: "本次没有新增萌化，不发放永久增益",
  protected_trait_buff: "特性增益受保护",
  confirm_removed_layers: "存在多个可选目标，请按实战结果在状态栏调整对应层数",
  confirm_wing_response: "翅刃的应对结果未知，请确认印记是驱散还是偷取",
  confirm_dispelled_buff: "存在多种增益，请按实战结果在状态栏移除其中一种",
  skill_completion_unconfirmed: "技能未确认完成",
};

const operationNames: Record<string, string> = {
  temporary_skill: "临时换招", schedule_field: "力场护盾", wind_exit: "风隐",
  apply_effect: "施加效果", resource_change: "资源变化", modify_skill_slots: "技能调整",
  clear_effects: "驱散", double_negative: "减益翻倍", poison_buffs: "增益转中毒",
  multiply_layers: "层数变化", multiply_layers_by_polarity: "增益翻倍",
  trigger_status_damage_now: "立即结算", self_leave_battlefield: "离场",
};

function SkillOperationItem({ item }: { item: Record<string, unknown> }) {
  const status = String(item.status ?? "unknown");
  const variant = status === "executed" ? "success" : status === "skipped" ? "secondary" : "warning";
  return (
    <div className="rounded-xl border bg-raised/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={variant}>{formatOperationStatus(status)}</Badge>
        <Badge variant="outline">{String(item.ability ?? operationNames[String(item.operation)] ?? item.operation ?? "技能结算")}</Badge>
        {item.operation === "modify_skill_slots" && Array.isArray(item.changed) && item.changed.filter(isRecord).map((change) => (
          <span key={String(change.slot_id)}>
            {String(change.skill_name ?? "")}
            {change.energy_before !== change.energy_after && ` · 能耗 ${change.energy_before ?? "基础值"} → ${change.energy_after}`}
            {change.power_before !== change.power_after && ` · 威力 ${change.power_before ?? "基础值"} → ${change.power_after}`}
            {change.cooldown_before !== change.cooldown_after && ` · 冷却 ${change.cooldown_before} → ${change.cooldown_after}`}
          </span>
        ))}
        {status === "executed" && item.resource_type === "energy" && item.before_value != null && (
          <span>{sideName(String(item.target_side))}能量 {String(item.before_value)} → {String(item.after_value)}</span>
        )}
        {item.operation === "temporary_skill" && <span>{item.phase === "restore"
          ? "已恢复原技能和强化" : "临时换招 · 使用一次后恢复"}</span>}
        {item.operation === "schedule_field" && <span>下回合首次受击减伤 60% · 防御技能冷却 +1</span>}
        {item.operation === "wind_exit" && <span>{sideName(String(item.side))} · {status === "protected"
          ? "受到在场保护" : status === "ready_for_resolution" ? "请按实战切换替补" : "入场记录未知"}</span>}
        {item.operation === "replace_first" && <span>首槽已替换 · 本局保留</span>}
        {status === "executed" && item.operation === "next_attack_power" && (
          <span>
            下次攻击威力{item.mode === "multiply" ? " ×" + String(item.value) : "+" + String(item.value ?? "--")}
            · 成功攻击后消耗
          </span>
        )}
        {status === "executed" && item.operation === "heal_from_damage_reduced" && (
          <span>无畏之心 · 减免 {String(item.damage_reduced)} · 治疗量 {String(item.heal_value)}</span>
        )}
        {status === "executed" && item.resource_type === "hp" && item.before_value != null && (
          <span>生命 {String(item.before_value)} → {String(item.after_value)}</span>
        )}
        {status === "executed" && item.operation === "self_leave_battlefield" && <span>技能成功后离场 · 替补需手动选择</span>}
        {item.field === "current_energy_cost" && <span>能耗 {String(item.before)} → {String(item.after)}</span>}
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
        {item.reason ? <span>{skillReasons[String(item.reason)] ?? String(item.reason)}</span> : null}
        {item.condition ? <span>条件：{String(item.condition)}</span> : null}
      </div>
      {Array.isArray(item.removed_effects) && item.removed_effects.length > 0 ? (
        <div className="mt-2 text-xs text-muted-foreground">
          替换移除：{item.removed_effects.filter(isRecord).map((effect) => String(effect.effect_id ?? "--")).join("、")}
        </div>
      ) : null}
      {["double_negative", "poison_buffs"].includes(String(item.operation)) && Array.isArray(item.changes) && (
        <div className="mt-2 space-y-1 text-xs">
          {item.changes.filter(isRecord).map((change, index) => (
            <div key={index}>
              {change.operation === "clear_effect_layers" ? "移除普通增益" : String(change.effect_name ?? change.effect_id ?? "状态变化")}
              {change.removed_layers != null && ` · 已移除 ${change.removed_layers} 层增益`}
              {change.layers_after != null && ` · ${change.layers_before ?? 0} → ${change.layers_after} 层`}
              {change.reason != null && ` · ${skillReasons[String(change.reason)] ?? change.reason}`}
            </div>
          ))}
        </div>
      )}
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
  if (status === "ready_for_resolution") return "待切换";
  if (status === "protected") return "留场";
  if (status === "unknown") return "待确认";
  return status;
}

function compactEventValue(value: unknown) {
  if (typeof value !== "string" || !value) return "--";
  return value.length > 16 ? `${value.slice(0, 10)}...` : value;
}

function EndTurnSummary({ result }: { result: EndTurnResult }) {
  const eventCount = result.settlement_events.length;
  const details = safeJsonParse<{
    end_turn_policy?: { count: number; sources: { ability: string; side: Side }[] };
    scheduled_returns?: { status: string }[];
  }>(result.battle_event.payload_json, {});
  const policy = details?.end_turn_policy;
  const returns = details?.scheduled_returns?.filter((row) => row.status === "returned").length ?? 0;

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
          <Metric label="状态结算" value={eventCount} />
          <Metric label="自动返场" value={returns} />
        </div>
        {policy && policy.sources.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant="secondary">
              {policy.count ? `每项结算 ${policy.count} 次` : "跳过回合末效果"}
            </Badge>
            <span className="text-muted-foreground">
              {policy.sources.map((item) => `${sideName(item.side)} · ${item.ability}`).join(" / ")}
            </span>
          </div>
        )}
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
            本回合没有需要结算的状态。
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
        {!active && <LevelEditor key={`${elf.state_id}-${elf.level}`} elf={elf} disabled={disabled} />}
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
  owner,
  skillSlots,
  view,
}: {
  owner: BattleElfStateDict;
  skillSlots: BattleSkillSlotDict[];
  view: SkillView;
}) {
  const isEnemy = owner.side === "enemy";
  const primarySlots = Array.from({ length: 4 }, (_, index) => {
    return skillSlots.find((slot) => slot.slot_kind !== "recommended_virtual" && slot.slot_index === index) ?? null;
  });
  const recommendedSlots = skillSlots.filter((slot) =>
    slot.slot_kind === "recommended_virtual" && (slot.skill_category === "physical" || slot.skill_category === "magic")
  ).slice(0, 4);
  const runtimeExtraSlots = skillSlots.filter((slot) => slot.slot_kind !== "recommended_virtual" && slot.slot_index >= 4);
  const discovered = primarySlots.filter(Boolean).length;
  return (
    <div className="space-y-2 [container-type:inline-size]">
      <div className="flex min-h-5 items-center justify-between gap-2">
        <span className="text-xs font-semibold">{isEnemy ? "敌方技能槽" : "携带技能"}</span>
        {isEnemy ? <Badge variant="outline">已发现 {discovered}/4</Badge> : null}
      </div>
      <div className={cn("grid items-start gap-2 empty:hidden", discovered > 1 && "skill-card-grid")}>
        {primarySlots.map((slot, index) => slot ? (
          <SkillSlotCard
            key={slot.slot_id}
            label={`${isEnemy ? "已发现" : "携带"} ${index + 1}`}
            slot={slot}
            view={view}
          />
        ) : null)}
      </div>
      {discovered < 4 && (!isEnemy || !recommendedSlots.length) && (
        <p className="text-xs text-muted-foreground">
          {isEnemy ? "录入敌方使用的技能或伤害后，自动补充未知技能。" : `还有 ${4 - discovered} 个空技能槽`}
        </p>
      )}
      {isEnemy && recommendedSlots.length > 0 ? (
        <section aria-label="热门攻击技能" className="skill-recommendations space-y-2 rounded-xl border border-violet-400/30 bg-violet-500/[0.035] p-2">
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-violet-700 dark:text-violet-300">
            <h4 className="font-semibold">热门攻击技能</h4>
            <span className="text-[11px]" title="点击技能填入敌方行动，结算提交后才记为已使用。">未确认</span>
            {recommendedSlots.some((slot) => slot.recommendation_source?.includes("candymo")) && (
              <span className="ml-auto text-[10px] text-muted-foreground">Candymo PVP</span>
            )}
          </div>
          <div className="skill-card-grid grid items-start gap-2">
            {recommendedSlots.map((slot) => (
              <RecommendedSkillSlotCard key={slot.slot_id} slot={slot} view={view} />
            ))}
          </div>
        </section>
      ) : null}
      <div>
        {runtimeExtraSlots.length > 0 ? (
          <div className="mb-3 space-y-2">
            {runtimeExtraSlots.map((slot, index) => (
              <SkillSlotCard
                key={slot.slot_id}
                label={`${isEnemy ? "已发现额外" : "已确认额外"} ${index + 1}`}
                slot={slot}
                view={view}
              />
            ))}
          </div>
        ) : null}
        <TemporarySkillPreview owner={owner} view={view}>
          {(slot, previewView) => <SkillSlotCard slot={slot} view={previewView} label="临时预览" />}
        </TemporarySkillPreview>
      </div>
    </div>
  );
}

function RecommendedSkillSlotCard({ slot, view }: { slot: BattleSkillSlotDict; view: SkillView }) {
  return <SkillSlotCard
    label={`攻击技能排名 #${slot.recommendation_rank ?? "—"}${slot.recommendation_percent != null ? ` · ${slot.recommendation_percent}%` : ""}`}
    slot={slot}
    view={view}
  />;
}

function SkillSlotCard({
  label,
  slot,
  view,
}: {
  label: string;
  slot: BattleSkillSlotDict;
  view: SkillView;
}) {
  return (
    <SkillDamagePreview slot={slot} view={view}>
      <span className="text-muted-foreground">{label}{slot.slot_kind !== "preview" && (slot.is_virtual ? " · 补齐" : " · 运行")}</span>
      <SkillBasics slot={slot} />
      <SkillSlotEffectBadges effects={slot.skill_slot_effects ?? []} />
      {!slot.damage_preview?.current_target?.damage_layers &&
        <SkillPowerPreviewLine preview={slot.power_preview} fallbackPower={slot.current_power ?? slot.static_base_power} />}
    </SkillDamagePreview>
  );
}

function SkillBasics({ slot }: { slot: BattleSkillSlotDict }) {
  const description = slot.skill_description || slot.raw_description;
  return (
    <div className="mt-1 text-[11px] text-muted-foreground">
      <div className="flex flex-wrap gap-x-2 gap-y-1">
        <span className="inline-flex items-center gap-1.5"><ElementTypeChip type={slot.element_type} /><span>{skillCategoryName(slot.skill_category)}</span></span>
        <span>费用 {skillCost(slot) ?? "待确认"}</span>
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
  if (preview.status === "formula_unavailable") {
    return <div className="mt-2 text-warning">威力待确认</div>;
  }
  if (preview.status === "no_power") {
    return <div className="mt-2 text-[10px] text-muted-foreground">
      {preview.unknown_factors?.length ? preview.unknown_factors.join("、") : "变化/状态技能，暂无威力"}
    </div>;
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
              <span className="pointer-events-none invisible absolute bottom-full left-0 z-30 mb-2 w-64 translate-y-1 rounded-lg border border-accenti/20 bg-raised p-2 text-[10px] leading-5 text-foreground/80 opacity-0 shadow-lg transition-[opacity,transform,visibility] duration-150 group-hover:visible group-hover:translate-y-0 group-hover:opacity-100 group-focus:visible group-focus:translate-y-0 group-focus:opacity-100">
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
  incoming,
  battleId,
  battle,
  effects,
  title,
  elf,
  skillSlots = [],
  selfTeam,
  estimatedStats,
  estimateSource = "unknown",
  estimateMatchedCount = 0,
  estimateNatureName,
  view,
  onRuntimeFormChange,
  runtimeFormChanging = false,
}: {
  incoming?: AttackPreview;
  battleId: string;
  battle: BattleOut;
  effects: BattleEffectInstanceDict[];
  title: string;
  elf?: BattleElfStateDict | null;
  skillSlots?: BattleSkillSlotDict[];
  selfTeam?: BattleElfStateDict[];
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
            <LevelEditor key={`${elf.state_id}-${elf.level}-${battle.turn_number}`} elf={elf} disabled={!view.canAct} />
            <EnergyEditor key={`${battleId}-${elf.state_id ?? elf.elf_id}-${battle.turn_number}-${elf.energy}`}
              battleId={battleId} elf={elf} turn={battle.turn_number} disabled={!view.canAct} />
          </div>
          <HealthBar
            attack={incoming}
            preview={elf.ailment_preview}
            currentHpValue={elf.current_hp_value}
            currentHpPercent={elf.current_hp_percent}
            maxHp={hpStats?.hp}
            sourceLabel={hpSourceLabel}
          />
          <ElfAbility ability={elf.ability} />
          <div className="flex flex-wrap items-center justify-between gap-x-2 text-xs text-muted-foreground">
            {isSelf && selfTeam && elf.state_id ? (
              <SelfBuildEditor key={elf.state_id} active={elf} team={selfTeam} disabled={runtimeFormChanging} />
            ) : (
              <span title={elf.nature_source ? `来源 · ${natureSourceName(String(elf.nature_source))}` : undefined}>
                性格 <span className="font-medium text-foreground">{natureName || "未知"}</span>
              </span>
            )}
            <RuntimeFormControl
              elf={elf}
              disabled={runtimeFormChanging}
              onRuntimeFormChange={onRuntimeFormChange}
            />
          </div>
          <BattleEffectBar key={elf.state_id ?? elf.elf_id} battle={battle} effects={effects} elf={elf} disabled={runtimeFormChanging} />
          <SkillSlotRuntimeList
            key={`${battleId}:${elf.elf_id}`}
            owner={elf}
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
