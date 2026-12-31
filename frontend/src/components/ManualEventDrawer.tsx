import { useEffect, useMemo, useState } from "react";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Sheet } from "@/components/ui/sheet";
import { EffectSearchSelect, SkillSearchSelect } from "@/components/EntitySearchSelect";
import { DamageEvidence, useDamageEvidence } from "@/components/battle/DamageEvidence";
import { useAppStore } from "@/store/useAppStore";
import { buildEffectLayerSummary } from "@/lib/effectLayerSummary";
import { buildDamageObservationPayloadV1 } from "@/lib/observationPayload";
import { sideName } from "@/lib/utils";
import type { BattleEffectInstanceDict, BattleElfStateDict, BattleEventOut, BattleStateOut, DamageDisplayType, DamageEventCreateResult, EffectDefinitionOut, HitResult, ObservationCreate, PanelStatsInput, Side, SkillChoiceOut, SkillChoiceSelectionInput, SkillCompletion, SkillDefinitionOut } from "@/types/api";

interface PlannedActionPrefill {
  kind?: string;
  skillId?: string | null;
  skillName?: string | null;
  switchElfId?: string | null;
}

type BattleFormState = Pick<BattleStateOut, "battle" | "elves"> & Partial<Pick<BattleStateOut, "active_effects" | "skill_slots" | "return_bonuses">>;

/** 读取后端最终段数，避免录入时再叠一遍奉献，或漏掉固定连击特性。 */
function useResolvedHits(state: BattleFormState, side: Side, skillId: string | null, name?: string) {
  const { battle_id, current_snapshot_id, turn_number } = state.battle;
  const elfId = side === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const carried = state.skill_slots?.find((slot) =>
    slot.side === side && slot.elf_id === elfId && slot.skill_id === skillId);
  const layers = state.active_effects?.find((effect) =>
    effect.owner_scope === "side" && effect.owner_side === side && effect.is_active !== false
    && effect.effect_id === "effect_dedication_hits")?.layers;
  const payload = { side, elf_id: elfId ?? "", skill_id: skillId ?? "", power: null };
  const temporary = useQuery({
    queryKey: ["skill-preview", battle_id, payload, current_snapshot_id, turn_number, layers],
    queryFn: ({ signal }) => api.battles.previewSkill(battle_id, payload, signal),
    enabled: !carried && Boolean((layers || name === "龙之爪牙" || name === "高能脉冲" || name === "虫鸣") && elfId && skillId),
    gcTime: 0,
    retry: false,
  });
  const slot = carried ?? temporary.data;
  if (!slot || (name !== "高能脉冲" && name !== "虫鸣" && !slot.dedication_bonus?.hit_count_delta && !slot.charge_preview?.hits)) return null;
  return slot.damage_preview?.current_target?.hit_count ?? slot.charge_preview?.hits ?? null;
}

function releasing(state: BattleFormState, side: Side, elfId?: string | null, skillId?: string | null) {
  return Boolean(skillId && elfId && state.active_effects?.some((effect) =>
    effect.is_active !== false && effect.effect_id === "effect_charge_ready"
    && effect.owner_scope === "elf" && effect.owner_side === side && effect.owner_elf_id === elfId
    && effect.source_skill_id === skillId && effect.applied_turn === state.battle.turn_number - 1));
}

function useReceivedAttack(enabled: boolean, actor: string | null | undefined, turn: number) {
  const [received, setReceived] = useState<OptionalBoolInput>("");
  const [power, setPower] = useState<number | "">("");
  useEffect(() => { setReceived(""); setPower(""); }, [enabled, actor, turn]);
  const fields = enabled ? {
    charge_received_attack: optionalBool(received),
    charge_received_attack_power: received === "true" && power !== "" ? power : undefined,
  } : {};
  const input = enabled && (
    <div className="space-y-2 rounded-xl border bg-raised/60 p-3 text-sm">
      <label className="block font-medium">怨力打击 · 蓄力期间是否受击
        <Select value={received} onChange={(event) => {
          setReceived(event.target.value as OptionalBoolInput);
          setPower("");
        }}>
          <option value="">暂不确定</option>
          <option value="false">未受击</option>
          <option value="true">已受击</option>
        </Select>
      </label>
      {received === "true" && (
        <label className="block">敌方单段最终威力（含增减益）
          <Input type="number" min={0} step={1} value={power} placeholder="填写威力，连击只取一段"
            onChange={(e) => setPower(e.target.value === "" ? "" : Math.max(0, Math.floor(Number(e.target.value))))} />
        </label>
      )}
      <p className="text-xs text-muted-foreground">
        {received === "true" && power !== "" ? `本次威力 ${power} × 3 = ${power * 3}`
          : received === "false" ? "按原威力结算" : "可先记录伤害，威力未确认时不更新对手面板估计。"}
      </p>
    </div>
  );
  return { fields, input };
}

export function ManualEventDrawer({
  battleId,
  state,
  onSkillEventResult,
  onDamageEventResult,
  plannedActionBySide,
}: {
  battleId?: string | null;
  state?: BattleFormState;
  onSkillEventResult?: (event: BattleEventOut) => void;
  onDamageEventResult?: (result: DamageEventCreateResult) => void;
  plannedActionBySide?: Partial<Record<Side, PlannedActionPrefill>>;
}) {
  const queryClient = useQueryClient();
  const { activeDrawer, drawerSide, closeDrawer } = useAppStore();
  const active = activeDrawer !== null;
  const title = activeDrawer === "skill" ? "记录技能结果" : activeDrawer === "damage" ? "记录攻击结果" : activeDrawer === "resource" ? "补充生命 / 能量" : activeDrawer === "effect" ? "补充状态" : activeDrawer === "supplement" ? "补充本回合事实" : activeDrawer === "switch" ? "记录切换结果" : "手动事件";

  const invalidate = async () => {
    const queries = [
      queryClient.invalidateQueries({ queryKey: ["battle-state", battleId] }),
      queryClient.invalidateQueries({ queryKey: ["timeline", battleId] }),
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate"] }),
      queryClient.invalidateQueries({ queryKey: ["enemy-estimate-evidence"] }),
    ];
    await Promise.all(queries);
  };

  return (
    <Sheet open={active} title={title} description="录入已确认的对局信息。技能和伤害会按已支持的规则结算。" onClose={closeDrawer}>
      {battleId && state && activeDrawer === "skill" ? (
        <SkillUseForm
          battleId={battleId}
          state={state}
          defaultSide={drawerSide}
          plannedAction={drawerSide ? plannedActionBySide?.[drawerSide] : undefined}
          compact={plannedActionBySide?.[drawerSide ?? "self"]?.skillName === "万毒鸩羽"
            || ["status_skill", "defense_skill"].includes(plannedActionBySide?.[drawerSide ?? "self"]?.kind ?? "")}
          onStatusDamageDone={onDamageEventResult}
          onDone={(event) => {
            onSkillEventResult?.(event);
            invalidate();
            closeDrawer();
          }}
        />
      ) : null}
      {battleId && state && activeDrawer === "damage" ? (
        <DamageForm
          battleId={battleId}
          state={state}
          defaultSide={drawerSide}
          plannedAction={drawerSide ? plannedActionBySide?.[drawerSide] : undefined}
          compact={plannedActionBySide?.[drawerSide ?? "self"]?.kind === "attack_skill"}
          onDone={(result) => {
            onDamageEventResult?.(result);
            invalidate();
            closeDrawer();
          }}
        />
      ) : null}
      {battleId && state && activeDrawer === "resource" ? <ResourceForm battleId={battleId} state={state} defaultSide={drawerSide} onDone={() => { invalidate(); closeDrawer(); }} /> : null}
      {battleId && state && activeDrawer === "effect" ? <EffectForm battleId={battleId} state={state} defaultSide={drawerSide} onDone={async () => { await invalidate(); closeDrawer(); }} /> : null}
      {battleId && state && activeDrawer === "supplement" ? <SupplementForm battleId={battleId} state={state} defaultSide={drawerSide} onDone={async () => { await invalidate(); closeDrawer(); }} /> : null}
      {battleId && state && activeDrawer === "switch" ? <SwitchForm battleId={battleId} state={state} defaultSide={drawerSide ?? "self"} plannedAction={drawerSide ? plannedActionBySide?.[drawerSide] : undefined} onDone={() => { invalidate(); closeDrawer(); }} /> : null}
      {!battleId || !state ? <div className="text-sm text-muted-foreground">请先选择战斗并进入工作台。</div> : null}
    </Sheet>
  );
}

function useLiveChoice(skillId: string | null) {
  const query = useQuery({
    queryKey: ["rule-preview", "live-choices"],
    queryFn: () => api.rulePreview.liveChoices(),
    staleTime: 60_000,
    retry: false,
  });
  return {
    liveChoice: query.data?.find((item) => item.skill_id === skillId),
    loadingChoices: Boolean(skillId && query.isLoading),
  };
}

const allocationKinds = { power: "威力", hits: "连击", energy: "能耗", poison: "中毒", lifesteal: "吸血" };

function useAllocation(name: string | undefined, state: BattleFormState, side: Side, id: string | null) {
  const [values, setValues] = useState<Record<string, number>>({});
  useEffect(() => setValues({}), [side, id, state.battle.turn_number]);
  const replace = name === "群飞";
  const expected = replace ? (state.active_effects ?? []).reduce((n, row) =>
    row.owner_side === side && row.is_active !== false && row.effect_id?.startsWith("effect_dedication_")
      ? n + (row.layers ?? 0) : n, 0) : name === "迁飞扩散" ? 3 : 0;
  const assigned = Object.values(values).reduce((a, b) => a + b, 0);
  const invalid = expected > 0 && assigned > 0 && assigned !== expected;
  const input = expected && assigned ? Object.entries(values).map(([key, value]) => ({
    choice_id: "redistribute_" + key, option_id: String(value),
  })) : undefined;
  const fields = expected > 0 ? (
    <section className="rounded-xl border p-3 space-y-2 text-sm">
      <p>{replace ? "群飞 · 重新分配已有奉献" : "迁飞扩散 · 对手先换宠时新增奉献"}
        <span className={invalid ? "ml-2 text-warning" : "ml-2 text-primary"}>{assigned} / {expected} 层</span>
      </p>
      <div className="grid grid-cols-5 gap-1">
        {Object.entries(allocationKinds).map(([key, label]) => (
          <label className="text-xs" key={key}>{label}
            <Input type="number" min={0} max={expected} value={values[key] || ""} placeholder="0"
              onChange={e => setValues(v => ({ ...v, [key]: Math.min(99, Math.max(0, Math.floor(Number(e.target.value)))) }))} />
          </label>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">按实战结果填写。全部留空会保留原分配。</p>
    </section>
  ) : null;
  return { fields, input, invalid };
}

function SkillChoiceFields({ scope, availableChoices, loading, live, choiceSelections, setChoiceSelections }: {
  scope: string;
  availableChoices: SkillChoiceOut[];
  loading: boolean;
  live: boolean;
  choiceSelections: Record<string, string>;
  setChoiceSelections: React.Dispatch<React.SetStateAction<Record<string, string>>>;
}) {
  if (!availableChoices.length) return null;
  const allChoicesSelected = availableChoices.every((choice) => choiceSelections[choice.id]);
  return (
    <div className="rounded-2xl border border-primary/25 bg-primary/5 p-3 space-y-3">
      <div>
        <div className="text-sm font-medium text-primary">技能选择</div>
        <p className="mt-1 text-xs text-muted-foreground">
          {live ? "整招成功后按所选效果结算，补录伤害沿用首次选择。" : "此技能暂时只记录选择，不自动结算选项。"}
        </p>
      </div>
      {availableChoices.map((choice) => (
        <fieldset key={choice.id} className="space-y-2" disabled={loading}>
          <legend className="text-xs font-medium">{choice.id.startsWith("random_")
            ? "第 " + choice.id.slice(7) + " 层实际结果"
            : choice.id === "mark" ? "实际出现的印记（1 层）" : "选择本次效果"}</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {choice.options.map((option) => (
              <label key={option.id}
                className={`cursor-pointer rounded-xl border p-2 focus-within:ring-2 focus-within:ring-primary text-xs transition ${choiceSelections[choice.id] === option.id ? "border-primary bg-primary/10" : "bg-background/60"}`}>
                <input
                  className="sr-only"
                  type="radio"
                  name={`skill-choice-${scope}-${choice.id}`}
                  value={option.id}
                  checked={choiceSelections[choice.id] === option.id}
                  onChange={() => setChoiceSelections((current) => ({ ...current, [choice.id]: option.id }))}
                />
                <span className="font-medium">{option.label.includes("\uFFFD") ? option.id : option.label}</span>
                {option.pending.length > 0 ? (
                  <span className="mt-1 block text-warning">该分支仍有待接入效果，提交后会保留待确认标记</span>
                ) : null}
              </label>
            ))}
          </div>
        </fieldset>
      ))}
      {!allChoicesSelected ? <p className="text-xs text-warning">请先为每个选择分支选定一个选项。</p> : null}
    </div>
  );
}

function SupplementForm({
  defaultSide,
}: {
  battleId: string;
  state: BattleFormState;
  defaultSide?: Side | null;
  onDone: () => void;
}) {
  const { openDrawer } = useAppStore();
  const side = defaultSide ?? "self";
  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-base font-semibold">补充本回合事实</h3>
        <p className="mt-1 text-xs text-muted-foreground">
          已适配技能会自动生成状态和资源变化。只有规则缺失或实战结果不同的时候，才从这里选择补充类型。
        </p>
      </div>
      <div className="grid gap-2">
        <Button variant="outline" onClick={() => openDrawer("effect", side)}>
          补充状态、印记或天气
        </Button>
        <Button variant="outline" onClick={() => openDrawer("resource", side)}>
          补充生命或能量变化
        </Button>
        <Button variant="ghost" onClick={() => openDrawer("skill", side)}>
          直接记录技能结果
        </Button>
      </div>
      <p className="text-[11px] text-muted-foreground">
        这些入口只用于修正或补录，不需要每回合重复填写。
      </p>
    </div>
  );
}

function SkillUseForm({
  battleId,
  state,
  defaultSide,
  plannedAction,
  compact = false,
  onStatusDamageDone,
  onDone,
}: {
  battleId: string;
  state: BattleFormState;
  defaultSide?: Side | null;
  plannedAction?: PlannedActionPrefill;
  compact?: boolean;
  onStatusDamageDone?: (result: DamageEventCreateResult) => void;
  onDone: (event: BattleEventOut) => void;
}) {
  const activeIds = useActiveElfIds(state, defaultSide);
  const [actorSide, setActorSide] = useState<Side>(activeIds.attackerSide as Side);
  const [targetSide, setTargetSide] = useState<Side>(
    plannedAction?.kind === "defense_skill" ? activeIds.attackerSide as Side : activeIds.defenderSide as Side,
  );
  const [skillId, setSkillId] = useState<string | null>(plannedAction?.skillId ?? null);
  const [choiceSelections, setChoiceSelections] = useState<Record<string, string>>({});
  const [respondedSkill, setRespondedSkill] = useState<string | null>(null);
  const [respondedSkillCost, setRespondedSkillCost] = useState<number | "">("");
  const [observedEnergyCost, setObservedEnergyCost] = useState<number | "">("");
  useEffect(() => setChoiceSelections({}), [actorSide, skillId, state.battle.turn_number]);
  useEffect(() => setRespondedSkill(null), [actorSide, targetSide, skillId, state.battle.turn_number]);
  useEffect(() => setRespondedSkillCost(""), [respondedSkill]);
  useEffect(() => setObservedEnergyCost(""), [actorSide, targetSide, skillId, state.battle.turn_number]);
  const [responseAttackSuccess, setResponseAttackSuccess] = useState<OptionalBoolInput>("");
  const [responseDefenseSuccess, setResponseDefenseSuccess] = useState<OptionalBoolInput>("");
  const [responseStatusSuccess, setResponseStatusSuccess] = useState<OptionalBoolInput>("");
  const [actorMovesBeforeTarget, setActorMovesBeforeTarget] = useState(false);
  const [actorMovesAfterTarget, setActorMovesAfterTarget] = useState(false);
  const [targetSwitchedThisTurn, setTargetSwitchedThisTurn] = useState(false);
  const [skillCompletion, setSkillCompletion] = useState<SkillCompletion | "">(
    compact ? "completed" : "",
  );
  const [targetPoisonImmunity, setTargetPoisonImmunity] = useState<OptionalBoolInput>("");
  const [chargeReleaseOutcome, setChargeReleaseOutcome] = useState<"" | "success" | "interrupted" | "defeated">("");
  const [hitIndex, setHitIndex] = useState<number | "">("");
  const [hitResult, setHitResult] = useState<HitResult | "">("");
  const [hitDamage, setHitDamage] = useState<number | "">("");
  const [damageReduced, setDamageReduced] = useState<number | "">("");
  const [notes, setNotes] = useState("");
  const [recordStatusDamage, setRecordStatusDamage] = useState(false);
  const [statusEffectId, setStatusEffectId] = useState<string | null>(null);
  const [selectedStatusEffect, setSelectedStatusEffect] = useState<EffectDefinitionOut | null>(null);
  const [statusDamageDefenderSide, setStatusDamageDefenderSide] = useState<Side>(targetSide);
  const [statusSource, setStatusSource] = useState<Side | "" | undefined>();
  const [statusDamageLayers, setStatusDamageLayers] = useState(1);
  const [statusDamageValue, setStatusDamageValue] = useState(0);
  const [statusHpBefore, setStatusHpBefore] = useState<number | "">(100);
  const [statusHpAfter, setStatusHpAfter] = useState<number | "">("");
  const [statusHpValueBefore, setStatusHpValueBefore] = useState<number | "">("");
  const [statusHpValueAfter, setStatusHpValueAfter] = useState<number | "">("");
  const [statusDamageManuallyEdited, setStatusDamageManuallyEdited] = useState(false);
  const [statusSyncObservation, setStatusSyncObservation] = useState(true);
  const [statusDamageTolerance, setStatusDamageTolerance] = useState(0);
  const [statusDamageSectionOpen, setStatusDamageSectionOpen] = useState(!compact && plannedAction?.kind === "status_skill");
  const [autoPrefilledKey, setAutoPrefilledKey] = useState<string | null>(null);
  const [skillHitCount, setSkillHitCount] = useState(1);
  const [hitCountManuallyEdited, setHitCountManuallyEdited] = useState(false);
  const [hitCountPrefilledSkillId, setHitCountPrefilledSkillId] = useState<string | null>(null);
  const actorElfId = actorSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const actor = state.elves.find((elf) => elf.side === actorSide && elf.elf_id === actorElfId);
  const actorIsCharging = releasing(state, actorSide, actorElfId, skillId);
  useEffect(() => setChargeReleaseOutcome(""), [actorSide, actorElfId, skillId, state.battle.turn_number]);
  const targetElfId = targetSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const statusDamageDefenderElfId = statusDamageDefenderSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const appliedStatus = state.active_effects?.find((effect) =>
    effect.is_active !== false && effect.effect_id === statusEffectId
    && effect.owner_side === statusDamageDefenderSide
    && (effect.owner_scope === "side" || effect.owner_elf_id === statusDamageDefenderElfId));
  const statusDamageSourceSide = statusSource ?? appliedStatus?.source_side ?? "";
  const statusDamageSourceElfId = appliedStatus?.source_side === statusDamageSourceSide
    ? appliedStatus.source_elf_id : undefined;
  useEffect(() => setStatusSource(undefined), [skillId, statusEffectId, statusDamageDefenderElfId, statusDamageDefenderSide]);
  const statusDamageDefenderElf = state.elves.find((elf) => elf.side === statusDamageDefenderSide && elf.elf_id === statusDamageDefenderElfId);
  const statusLayerSummary = buildEffectLayerSummary(selectedStatusEffect ?? undefined, statusDamageLayers);
  const conditionFlags = buildConditionFlags({
    response_attack_success: optionalBool(responseAttackSuccess),
    response_defense_success: optionalBool(responseDefenseSuccess),
    response_status_success: optionalBool(responseStatusSuccess),
    actor_moves_before_target: actorMovesBeforeTarget || undefined,
    actor_moves_after_target: actorMovesAfterTarget || undefined,
    target_switched_this_turn: targetSwitchedThisTurn || undefined,
  });
  const selectedSkillQuery = useQuery({
    queryKey: ["skill", skillId],
    queryFn: () => api.skills.get(skillId!),
    enabled: Boolean(skillId),
    retry: false,
  });
  const { liveChoice, loadingChoices } = useLiveChoice(skillId);
  const ruleVersionsQuery = useQuery({
    enabled: Boolean(skillId && !loadingChoices && !liveChoice),
    queryKey: ["rule-preview", "versions"],
    queryFn: () => api.rulePreview.versions(),
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
  const ruleVersion = useMemo(
    () => ruleVersionsQuery.data?.find((item) => item.season === "S5" && item.version === "analysis.58")
      ?? ruleVersionsQuery.data?.[0],
    [ruleVersionsQuery.data],
  );
  const skillChoicesQuery = useQuery({
    queryKey: ["rule-preview", "skill-choices", skillId, ruleVersion?.fingerprint],
    queryFn: () => api.rulePreview.skillChoices(skillId!, ruleVersion!),
    enabled: Boolean(skillId && ruleVersion && !loadingChoices && !liveChoice),
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
  const incomplete = skillCompletion === "unknown" || skillCompletion === "interrupted";
  const availableChoices = incomplete || (hitIndex && hitIndex > 1 && liveChoice) ? []
    : liveChoice?.choices ?? (skillChoicesQuery.data?.status === "available"
      ? skillChoicesQuery.data.choices : []);
  const choiceInput: SkillChoiceSelectionInput[] = availableChoices
    .filter((choice) => choiceSelections[choice.id])
    .map((choice) => ({ choice_id: choice.id, option_id: choiceSelections[choice.id] }));
  const allocation = useAllocation(!incomplete && liveChoice ? selectedSkillQuery.data?.skill_name : undefined,
    state, actorSide, skillId);
  const allChoicesSelected = availableChoices.length === 0 || choiceInput.length === availableChoices.length;
  const dedicationSummary = useMemo(() => {
    const labels: Record<string, string> = {
      effect_dedication_power: "威力",
      effect_dedication_hits: "连击",
      effect_dedication_poison: "中毒",
      effect_dedication_energy: "能耗",
      effect_dedication_lifesteal: "吸血",
    };
    return (state.active_effects ?? [])
      .filter((effect) => effect.is_active !== false && effect.owner_scope === "side"
        && effect.owner_side === actorSide && labels[effect.effect_id])
      .map((effect) => `${labels[effect.effect_id]} ${effect.layers ?? 0}层`);
  }, [actorSide, state.active_effects]);
  const returnBonus = state.return_bonuses?.[actorSide];
  const activeEffectIds = useMemo(
    () => Array.from(new Set((state.active_effects ?? [])
      .filter((effect) => effect.is_active !== false && Boolean(effect.effect_id))
      .map((effect) => effect.effect_id))),
    [state.active_effects],
  );
  const activeEffectDefinitionQueries = useQueries({
    queries: activeEffectIds.map((effectId) => ({
      queryKey: ["effect", effectId],
      queryFn: () => api.effects.get(effectId),
      retry: false,
      staleTime: 5 * 60 * 1000,
    })),
  });
  const activeEffectDefinitions = new Map<string, EffectDefinitionOut>();
  activeEffectDefinitionQueries.forEach((query, index) => {
    if (query.data) activeEffectDefinitions.set(activeEffectIds[index], query.data);
  });
  const inferredStatusPrefill = useMemo(
    () => buildStatusEffectPrefill(selectedSkillQuery.data, actorSide, targetSide, skillHitCount),
    [actorSide, selectedSkillQuery.data, skillHitCount, targetSide],
  );
  const basePrefill = useMemo(
    () => buildComboDamagePrefill(selectedSkillQuery.data),
    [selectedSkillQuery.data],
  );
  const dedicationHits = useResolvedHits(state, actorSide, skillId, selectedSkillQuery.data?.skill_name);
  const received = useReceivedAttack(
    actorIsCharging && selectedSkillQuery.data?.skill_name === "怨力打击"
    && skillCompletion !== "interrupted" && skillCompletion !== "unknown"
    && (!chargeReleaseOutcome || chargeReleaseOutcome === "success"),
    actorElfId, state.battle.turn_number,
  );
  const comboPrefill = buildEffectiveComboPrefill({
    basePrefill,
    dedicationHits,
    skill: selectedSkillQuery.data,
    activeEffects: state.active_effects ?? [],
    effectDefinitions: activeEffectDefinitions,
    skillSlots: state.skill_slots ?? [],
    actorSide,
    actorElfId,
    conditionFlags,
  });
  const selectedStatusEffectQuery = useQuery({
    queryKey: ["effect", statusEffectId],
    queryFn: () => api.effects.get(statusEffectId!),
    enabled: Boolean(statusEffectId && selectedStatusEffect?.effect_id !== statusEffectId),
    retry: false,
  });

  useEffect(() => {
    if (selectedStatusEffectQuery.data) {
      setSelectedStatusEffect(selectedStatusEffectQuery.data);
    }
  }, [selectedStatusEffectQuery.data]);

  useEffect(() => {
    if (!skillId) {
      setAutoPrefilledKey(null);
      setHitCountPrefilledSkillId(null);
      return;
    }
    if (
      hitCountPrefilledSkillId !== comboPrefill.prefillKey
      && selectedSkillQuery.data?.skill_id === skillId
    ) {
      if (!hitCountManuallyEdited) {
        setSkillHitCount(comboPrefill.hitCount ?? 1);
      }
      setHitCountPrefilledSkillId(comboPrefill.prefillKey);
    }
    if (!inferredStatusPrefill) {
      if (autoPrefilledKey) {
        setStatusEffectId(null);
        setSelectedStatusEffect(null);
        setStatusDamageLayers(1);
        setRecordStatusDamage(false);
        setAutoPrefilledKey(null);
      }
      return;
    }
    const nextPrefillKey = `${skillId}:${actorSide}:${targetSide}:${inferredStatusPrefill.effectId}:${inferredStatusPrefill.layers}`;
    if (autoPrefilledKey === nextPrefillKey) return;
    setStatusEffectId(inferredStatusPrefill.effectId);
    setSelectedStatusEffect(null);
    setStatusDamageLayers(inferredStatusPrefill.layers);
    setStatusDamageDefenderSide(inferredStatusPrefill.defenderSide);
    setStatusDamageSectionOpen(true);
    setRecordStatusDamage(false);
    setAutoPrefilledKey(nextPrefillKey);
  }, [
    actorSide,
    autoPrefilledKey,
    comboPrefill.hitCount,
    comboPrefill.prefillKey,
    hitCountManuallyEdited,
    hitCountPrefilledSkillId,
    inferredStatusPrefill,
    selectedSkillQuery.data?.skill_id,
    skillId,
    targetSide,
  ]);

  useEffect(() => {
    if (!inferredStatusPrefill) setStatusDamageDefenderSide(targetSide);
  }, [inferredStatusPrefill, targetSide]);

  useEffect(() => {
    if (statusDamageDefenderSide !== "enemy") {
      setStatusHpBefore("");
      setStatusHpAfter("");
      setStatusHpValueBefore(statusDamageDefenderElf?.current_hp_value ?? "");
      setStatusHpValueAfter("");
      setStatusDamageManuallyEdited(false);
      return;
    }
    setStatusHpBefore(normalizeHpPercent(statusDamageDefenderElf?.current_hp_percent) ?? 100);
    setStatusHpAfter("");
    setStatusHpValueBefore("");
    setStatusHpValueAfter("");
    setStatusDamageManuallyEdited(false);
  }, [statusDamageDefenderSide, statusDamageDefenderElfId, statusDamageDefenderElf?.current_hp_percent, statusDamageDefenderElf?.current_hp_value]);

  const statusHpValueDelta = statusDamageDefenderSide === "self"
    && statusHpValueBefore !== "" && statusHpValueAfter !== ""
    ? Math.max(0, Number(statusHpValueBefore) - Number(statusHpValueAfter)) : null;
  const resolvedStatusDamage = !statusDamageManuallyEdited && statusHpValueDelta !== null
    ? statusHpValueDelta : statusDamageValue;

  const updateStatusDamageLayers = (value: number) => {
    const normalized = Math.max(1, value || 1);
    setStatusDamageLayers(
      selectedStatusEffect?.max_layers
        ? Math.min(normalized, selectedStatusEffect.max_layers)
        : normalized,
    );
  };

  const interrupting = optionalBool(responseStatusSuccess) === true &&
    parseEffectOperations(selectedSkillQuery.data?.effect_operations_json).some(
      (item) => item.op_type === "interrupt_action"
    );
  const glass = selectedSkillQuery.data?.skill_name === "玻璃珠"
    && optionalBool(responseAttackSuccess) === true;
  const morph = !incomplete && liveChoice && selectedSkillQuery.data?.skill_name === "焚尽";
  const breakGuard = selectedSkillQuery.data?.skill_name === "破防"
    && optionalBool(responseDefenseSuccess) === true;
  const refundsInterruptedEnergy = interrupting &&
    parseEffectOperations(selectedSkillQuery.data?.effect_operations_json).some(
      (item) => item.value_from === "responded_skill_energy_cost"
        || item.value_from === "target_skill_energy_cost"
    );
  const mutation = useMutation({
    mutationFn: async () => {
      const skillEvent = await api.battles.createSkillEvent(battleId, {
        turn_number: state.battle.turn_number,
        actor_side: actorSide,
        actor_elf_id: actorElfId,
        target_side: targetSide,
        target_elf_id: targetElfId,
        skill_id: skillId!,
        skill_confirmed: Boolean(skillId),
        responded_skill_id: interrupting || breakGuard || glass ? respondedSkill ?? undefined : undefined,
        responded_skill_energy_cost: refundsInterruptedEnergy && respondedSkill
          && respondedSkillCost !== "" ? respondedSkillCost : undefined,
        observed_energy_cost: observedEnergyCost === "" ? undefined : observedEnergyCost,
        condition_flags: Object.keys(conditionFlags).length > 0 ? conditionFlags : undefined,
        hit_count: hitDamage !== "" || damageReduced !== "" ? skillHitCount : comboPrefill.isCombo || skillHitCount > 1 ? skillHitCount : undefined,
        combo_count_source: comboPrefill.isCombo || skillHitCount > 1
          ? (hitCountManuallyEdited ? "manual_input" : comboPrefill.source)
          : undefined,
        skill_completion: skillCompletion || undefined,
        target_poison_immunity: optionalBool(targetPoisonImmunity),
        ...received.fields,
        charge_release_outcome: actorIsCharging && !["interrupted", "unknown"].includes(skillCompletion)
          ? chargeReleaseOutcome || undefined : undefined,
        hit_index: hitDamage !== "" || damageReduced !== ""
          ? (hitIndex === "" ? 1 : hitIndex)
          : comboPrefill.isCombo || skillHitCount > 1 ? (hitIndex === "" ? undefined : hitIndex) : undefined,
        hit_result: hitDamage !== ""
          ? "connected"
          : damageReduced !== "" ? (hitResult || undefined)
          : comboPrefill.isCombo || skillHitCount > 1 ? (hitResult || undefined) : undefined,
        hit_damage: hitDamage === "" ? undefined : hitDamage,
        damage_reduced: damageReduced === "" ? undefined : damageReduced,
        choices: morph && choiceSelections.morph_fire
          ? [{ choice_id: "morph_fire", option_id: choiceSelections.morph_fire }]
          : allocation.input ?? (choiceInput.length > 0 ? choiceInput : undefined),
        notes,
      });
      const statusDamageResult = recordStatusDamage && statusEffectId && resolvedStatusDamage > 0
        ? await api.battles.createDamageEvent(battleId, {
          turn_number: state.battle.turn_number,
          attacker_side: statusDamageSourceSide || undefined,
          attacker_elf_id: statusDamageSourceElfId,
          defender_side: statusDamageDefenderSide,
          defender_elf_id: statusDamageDefenderElfId,
          formula_type: "status",
          effect_id: statusEffectId,
          effect_layers: statusDamageLayers,
          damage_display_type: "single_damage",
          damage_value: resolvedStatusDamage,
          hp_percent_before: statusDamageDefenderSide === "enemy" && statusHpBefore !== "" ? Number(statusHpBefore) : undefined,
          hp_percent_after: statusDamageDefenderSide === "enemy" && statusHpAfter !== "" ? Number(statusHpAfter) : undefined,
          hp_value_before: statusDamageDefenderSide === "self" && statusHpValueBefore !== "" ? Number(statusHpValueBefore) : undefined,
          hp_value_after: statusDamageDefenderSide === "self" && statusHpValueAfter !== "" ? Number(statusHpValueAfter) : undefined,
          sync_observation: statusSyncObservation,
          damage_tolerance: statusDamageTolerance,
          percent_tolerance: 1,
          notes: `状态技能附加结算伤害：${selectedStatusEffect?.effect_name ?? statusEffectId}`,
        })
        : undefined;
      return { skillEvent, statusDamageResult };
    },
    onSuccess: ({ skillEvent, statusDamageResult }) => {
      if (statusDamageResult) onStatusDamageDone?.(statusDamageResult);
      onDone(skillEvent);
    },
  });

  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (skillId) mutation.mutate(); }}>
      {compact ? (
        <div className="rounded-xl border border-primary/25 bg-primary/5 p-3 text-sm">
          <div className="font-medium text-primary">
            {plannedAction?.skillName === "万毒鸩羽" ? "确认万毒鸩羽释放" :
              plannedAction?.kind === "defense_skill" ? "确认防御技能释放" : "确认状态技能释放"}
          </div>
          <div className="mt-1 text-xs text-muted-foreground">
            {skillId ? `当前技能：${plannedAction?.skillName ?? skillId}` : "请选择技能"}。
            {plannedAction?.kind === "defense_skill"
              ? "提交后记录防御/应对上下文，后续受击时自动继承。"
              : "提交后由技能规则自动处理状态、天气、治疗和能量变化。"}
          </div>
          <details className="mt-2 text-xs">
            <summary className="cursor-pointer text-muted-foreground">更换技能或目标</summary>
            <div className="mt-2 space-y-3">
              <SideSelect label="行动方" value={actorSide} onChange={setActorSide} />
              <SideSelect label="目标方" value={targetSide} onChange={setTargetSide} />
              <SkillSearchSelect
                label="使用技能"
                value={skillId}
                onChange={(id, item) => {
                  setSkillId(id);
                  setChoiceSelections({});
                  setHitCountManuallyEdited(false);
                  setHitCountPrefilledSkillId(null);
                  setHitIndex("");
                  setHitResult("");
                  setHitDamage("");
                  setDamageReduced("");
                  setChargeReleaseOutcome("");
                  const prefill = buildComboDamagePrefill(item);
                  if (prefill.isCombo && prefill.hitCount !== null) {
                    setSkillHitCount(prefill.hitCount);
                    setHitCountPrefilledSkillId(id);
                  } else if (!prefill.isCombo) {
                    setSkillHitCount(1);
                  }
                  setAutoPrefilledKey(null);
                  setStatusEffectId(null);
                  setSelectedStatusEffect(null);
                  setStatusDamageLayers(1);
                  setRecordStatusDamage(false);
                }}
                elfId={actor?.effective_elf_id ?? actorElfId}
                resultsMode="focus"
              />
            </div>
          </details>
        </div>
      ) : (
        <>
          <SideSelect label="行动方" value={actorSide} onChange={setActorSide} />
          <SideSelect label="目标方" value={targetSide} onChange={setTargetSide} />
          <SkillSearchSelect
            label="使用技能"
            value={skillId}
            onChange={(id, item) => {
          setSkillId(id);
          setChoiceSelections({});
          setHitCountManuallyEdited(false);
          setHitCountPrefilledSkillId(null);
          setHitIndex("");
          setHitResult("");
          setHitDamage("");
          setDamageReduced("");
          setChargeReleaseOutcome("");
          const prefill = buildComboDamagePrefill(item);
          if (prefill.isCombo && prefill.hitCount !== null) {
            setSkillHitCount(prefill.hitCount);
            setHitCountPrefilledSkillId(id);
          } else if (!prefill.isCombo) {
            setSkillHitCount(1);
          }
          setAutoPrefilledKey(null);
          setStatusEffectId(null);
          setSelectedStatusEffect(null);
          setStatusDamageLayers(1);
          setRecordStatusDamage(false);
            }}
            elfId={actor?.effective_elf_id ?? actorElfId}
            resultsMode="focus"
          />
        </>
      )}
      {morph && <SkillSearchSelect label="焚尽 · 实际巧变出的火系攻击技能"
        value={choiceSelections.morph_fire ?? null} resultsMode="focus"
        onChange={id => setChoiceSelections({ morph_fire: id ?? "" })} />}
      {allocation.fields}
      <SkillChoiceFields scope="skill" availableChoices={availableChoices} loading={mutation.isPending}
        live={Boolean(liveChoice)} choiceSelections={choiceSelections} setChoiceSelections={setChoiceSelections} />
      {(dedicationSummary.length > 0 || returnBonus?.inherit) ? (
        <div className="rounded-2xl border border-info/25 bg-info/5 p-3 text-xs">
          <div className="font-medium text-info">本次规则快照</div>
          {dedicationSummary.length > 0 ? (
            <p className="mt-1">已确认奉献：{dedicationSummary.join(" · ")}。受奉献影响的技能会读取这些层数。</p>
          ) : (
            <p className="mt-1 text-muted-foreground">尚未确认该队伍的奉献分配，不按 0 层计算。</p>
          )}
          {returnBonus?.inherit ? (
            <p className="mt-1">迸发继承：{returnBonus.effects.length > 0
              ? `已确认 ${returnBonus.effects.length} 种，当前按返场结果读取`
              : "等待逐技能确认随机结果"}。</p>
          ) : null}
        </div>
      ) : null}
      {comboPrefill.isCombo ? (
        <div className="rounded-2xl border bg-raised/60 p-3 text-sm">
          <NumberField
            label="连击次数"
            value={skillHitCount}
            onChange={(value) => {
              setSkillHitCount(Math.max(1, value || 1));
              setHitCountManuallyEdited(true);
            }}
          />
          <div className="mt-2 text-xs text-muted-foreground">
            {dedicationHits ? "已按当前技能和场上效果预填段数。" : "连击次数会随技能一起记录。"}
            {comboPrefill.modifierDelta !== 0
              ? ` 已按场上连击数状态自动修正 ${comboPrefill.modifierDelta > 0 ? "+" : ""}${comboPrefill.modifierDelta}。`
              : ""}
          </div>
        </div>
      ) : null}
      {!incomplete && (selectedSkillQuery.data?.skill_name !== "超声波" ||
        choiceSelections.ultrasound === "permanent") ? (
        <ResponseFacts
          skill={selectedSkillQuery.data}
          responseAttackSuccess={responseAttackSuccess}
          onResponseAttackSuccess={setResponseAttackSuccess}
          responseDefenseSuccess={responseDefenseSuccess}
          onResponseDefenseSuccess={setResponseDefenseSuccess}
          responseStatusSuccess={responseStatusSuccess}
          onResponseStatusSuccess={setResponseStatusSuccess}
        />
      ) : null}
      {(interrupting || breakGuard || glass) && (
        <div className="space-y-2">
        <SkillSearchSelect
          label={glass ? "被应对的攻击技能（也可在受击时确认）" : breakGuard ? "被应对的防御技能（未知可留空）" : "被打断的技能（未知可留空）"} value={respondedSkill}
          onChange={(id) => setRespondedSkill(id)} elfId={targetElfId} resultsMode="focus"
        />
        {refundsInterruptedEnergy && respondedSkill && (
          <div className="space-y-1">
            <label className="text-sm">被打断技能实际能耗</label>
            <Input type="number" min={0} step={1} value={respondedSkillCost}
              onChange={(event) => setRespondedSkillCost(event.target.value === ""
                ? "" : Math.max(0, Math.floor(Number(event.target.value))))}
              placeholder="未知可留空，聚能填 0" />
            <p className="text-xs text-muted-foreground">填写增减费后的当次能耗，未知时不自动计算截拳回能。</p>
          </div>
        )}
        </div>
      )}
      {compact ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block text-sm font-medium">
            实际结果
            <Select value={skillCompletion} onChange={(event) => setSkillCompletion(event.target.value as SkillCompletion | "")}>
              <option value="completed">已完整释放</option>
              <option value="interrupted">被打断</option>
              <option value="unknown">未确认</option>
            </Select>
          </label>
          <ObservedEnergyCost value={observedEnergyCost} onChange={setObservedEnergyCost} />
        </div>
      ) : (
        <>
          <ObservedEnergyCost value={observedEnergyCost} onChange={setObservedEnergyCost} />
          <ConditionFlagGroup
            flags={[
              ["先于目标行动", actorMovesBeforeTarget, setActorMovesBeforeTarget],
              ["后于目标行动", actorMovesAfterTarget, setActorMovesAfterTarget],
              ["目标本回合切换", targetSwitchedThisTurn, setTargetSwitchedThisTurn],
            ]}
          />
          <CompletionFacts
            skillCompletion={skillCompletion}
            onSkillCompletionChange={setSkillCompletion}
            showPoisonImmunity={skillMayApplyPoison(selectedSkillQuery.data)}
            targetPoisonImmunity={targetPoisonImmunity}
            onTargetPoisonImmunityChange={setTargetPoisonImmunity}
            hitCount={comboPrefill.isCombo || skillHitCount > 1 ? skillHitCount : null}
            hitIndex={hitIndex}
            onHitIndexChange={setHitIndex}
            hitResult={hitResult}
            onHitResultChange={setHitResult}
          />
        </>
      )}
      {actorIsCharging && skillCompletion !== "interrupted" && skillCompletion !== "unknown" && (
        <label className="block text-sm font-medium">本次蓄力结果 · 释放不再扣费
          <Select value={chargeReleaseOutcome}
            onChange={(event) => setChargeReleaseOutcome(event.target.value as typeof chargeReleaseOutcome)}>
            <option value="">按正常释放处理</option>
            <option value="interrupted">释放过程被打断</option>
            <option value="defeated">行动方力竭</option>
          </Select>
        </label>
      )}
      {!compact && received.input}
      {!compact ? <div className="rounded-2xl border border-success/25 bg-success/5 p-3">
        <label className="text-sm font-medium">本段实测伤害（可选）</label>
        <Input
          className="mt-1"
          type="number"
          min={0}
          value={hitDamage}
          onChange={(event) => setHitDamage(event.target.value === "" ? "" : Math.max(0, Number(event.target.value)))}
          placeholder="仅填写游戏中确认的伤害数字"
        />
        <p className="mt-1 text-xs text-muted-foreground">
          填写后会把当前段记为已命中。该数值用于逐段吸血等机制，不会用理论伤害自动填充。
        </p>
        <label className="mt-3 block text-sm font-medium">本段实测减免伤害（可选）</label>
        <Input
          className="mt-1"
          type="number"
          min={0}
          value={damageReduced}
          onChange={(event) => setDamageReduced(event.target.value === "" ? "" : Math.max(0, Number(event.target.value)))}
          placeholder="防御转治疗等机制填写实际减免量"
        />
        {damageReduced !== "" && hitDamage === "" && skillHitCount === 1 && (
          <Select aria-label="减免伤害的命中情况" required value={hitResult}
            onChange={(e) => setHitResult(e.target.value as HitResult | "")}>
            <option value="">确认本次命中情况</option>
            <option value="connected">命中</option>
            <option value="blocked">被挡</option>
          </Select>
        )}
        <p className="mt-1 text-xs text-muted-foreground">
          仅供出招预演，请确认本段命中或被挡。无畏之心的实际回血请在伤害录入中逐段填写。
        </p>
      </div> : null}
      {!compact ? <div className="rounded-2xl border bg-success/10 p-3 text-sm text-success">
        技能使用会记录 `skill_use` 事件；若该技能已入库结构化操作，后端会自动执行可确定的状态、天气或资源操作。
      </div> : null}
      {!compact ? <div className="rounded-2xl border bg-info/10 p-3 text-sm text-info">
        若这里记录的是防御/应对类技能，同回合下一次该精灵受击时，伤害事件可自动继承这条防御上下文。
      </div> : null}
      <details
        className="rounded-2xl border bg-warning/10 p-3 text-sm"
        open={statusDamageSectionOpen}
        onToggle={(event) => setStatusDamageSectionOpen(event.currentTarget.open)}
      >
        <summary className="cursor-pointer font-medium text-warning">
          状态/印记结算伤害（可选）{compact ? " · 仅在有额外扣血时展开" : ""}
        </summary>
        <div className="mt-3 space-y-3">
          {inferredStatusPrefill ? (
            <div className="rounded-xl border border-warning/25 bg-raised/60 p-2 text-xs text-warning">
              已从当前技能解析到：{inferredStatusPrefill.effectId} × {inferredStatusPrefill.layers} 层，
              目标为{sideName(inferredStatusPrefill.defenderSide)}。若本次还需要录入可见扣血，勾选后会默认使用这些值。
            </div>
          ) : skillId ? (
            <div className="rounded-xl border bg-raised/60 p-2 text-xs text-muted-foreground">
              当前技能没有可自动预填的状态层数；如需记录状态伤害，请手动选择状态和层数。
            </div>
          ) : null}
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={recordStatusDamage}
              onChange={(event) => setRecordStatusDamage(event.target.checked)}
            />
            <span>本次状态技能已产生可见扣血，需要一并录入</span>
          </label>
          {recordStatusDamage ? (
            <div className="space-y-3">
              <EffectSearchSelect
                label="造成伤害的状态/印记"
                value={statusEffectId}
                onChange={(id, item) => {
                  setStatusEffectId(id);
                  setSelectedStatusEffect(item);
                  setStatusDamageLayers(item.default_layers ?? 1);
                  setStatusDamageValue(0);
                  setStatusDamageManuallyEdited(false);
                }}
                resultsMode="focus"
              />
              <div className="grid grid-cols-2 gap-3">
                <SideSelect label="受伤方" value={statusDamageDefenderSide} onChange={setStatusDamageDefenderSide} />
                <label className="text-sm font-medium">状态施加方
                  <Select value={statusDamageSourceSide} onChange={(e) => setStatusSource(e.target.value as Side | "")}>
                    <option value="">未知</option>
                    <option value="self">我方</option>
                    <option value="enemy">敌方</option>
                  </Select>
                </label>
              </div>
              {!statusDamageSourceSide && (
                <p className="text-xs text-muted-foreground">来源未知时，不计入被敌方击败的额外魔力损失。</p>
              )}
              <div className="grid grid-cols-2 gap-3">
                <NumberField label="层数" value={statusDamageLayers} onChange={updateStatusDamageLayers} />
                <NumberField
                  label="实际扣血数值"
                  value={statusDamageManuallyEdited ? statusDamageValue : (resolvedStatusDamage || statusDamageValue)}
                  onChange={(value) => {
                    setStatusDamageValue(value);
                    setStatusDamageManuallyEdited(true);
                  }}
                />
              </div>
              {statusDamageDefenderSide === "enemy" ? (
                <div className="grid grid-cols-2 gap-3">
                  <NumberMaybeField label="结算前 HP%" value={statusHpBefore} onChange={setStatusHpBefore} />
                  <NumberMaybeField label="结算后 HP%" value={statusHpAfter} onChange={setStatusHpAfter} />
                </div>
              ) : (
                <div className="grid grid-cols-2 gap-3">
                  <NumberMaybeField label="我方结算前 HP" value={statusHpValueBefore} onChange={setStatusHpValueBefore} />
                  <NumberMaybeField label="我方结算后 HP" value={statusHpValueAfter} onChange={setStatusHpValueAfter} />
                </div>
              )}
              {statusDamageDefenderSide === "self" && statusHpValueDelta !== null && !statusDamageManuallyEdited ? (
                <p className="text-xs text-info">已按 HP 差值自动带入状态扣血 {statusHpValueDelta}。</p>
              ) : null}
              <label className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  checked={statusSyncObservation}
                  onChange={(event) => setStatusSyncObservation(event.target.checked)}
                />
                <span>写入实时面板估计观察</span>
              </label>
              <NumberField label="伤害容差" value={statusDamageTolerance} onChange={setStatusDamageTolerance} />
              <div className="text-xs text-warning">
                这里会先记录状态技能已发动，再追加一条 `formula_type=status` 的状态伤害事件；灼烧/中毒会由后端按状态规则计算克制或抵抗倍率，棘刺等真实伤害按各自状态定义处理。
              </div>
              {selectedStatusEffect ? (
                <div className="rounded-xl border bg-raised/60 p-2 text-xs text-foreground/80">
                  {statusLayerSummary.hasStructuredRule ? (
                    <div>
                      规则：{statusLayerSummary.ruleTexts.join("；")}；当前：{statusLayerSummary.layerText}，最终 {statusLayerSummary.finalTexts.join("；")}
                    </div>
                  ) : (
                    <div>当前：{statusLayerSummary.layerText}。该状态暂无结构化层数修正，只记录层数本身。</div>
                  )}
                </div>
              ) : null}
            </div>
          ) : (
            <div className="text-xs text-warning">
              如果只是施加状态、改天气或加印记，不产生本次可见扣血，保持不勾选即可。
            </div>
          )}
        </div>
      </details>
      {mutation.error ? <div className="rounded-xl border border-destructive/25 bg-destructive/10 p-2 text-xs text-destructive">提交失败：{String((mutation.error as Error).message)}</div> : null}
      <details className="rounded-xl border bg-raised/40 p-3">
        <summary className="cursor-pointer text-xs text-muted-foreground">高级修正与备注</summary>
        <div className="mt-3 space-y-3">
          {compact ? <ConditionFlagGroup
            flags={[
              ["先于目标行动", actorMovesBeforeTarget, setActorMovesBeforeTarget],
              ["后于目标行动", actorMovesAfterTarget, setActorMovesAfterTarget],
              ["目标本回合切换", targetSwitchedThisTurn, setTargetSwitchedThisTurn],
            ]}
          /> : null}
          {compact && !skillResponseTarget(selectedSkillQuery.data) ? <ResponseResultSelect label="应对状态" value={responseStatusSuccess} onChange={setResponseStatusSuccess} /> : null}
          <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="备注" />
        </div>
      </details>
      <SubmitButton loading={mutation.isPending} disabled={!skillId || loadingChoices || !allChoicesSelected || allocation.invalid || (recordStatusDamage && (!statusEffectId || resolvedStatusDamage <= 0))} />
    </form>
  );
}

function useActiveElfIds(state: { battle: { self_active_elf_id?: string | null; enemy_active_elf_id?: string | null } }, defaultSide?: Side | null) {
  const attackerSide = defaultSide ?? "self";
  const defenderSide = attackerSide === "self" ? "enemy" : "self";
  return {
    attackerSide,
    attackerElfId: attackerSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id,
    defenderSide,
    defenderElfId: defenderSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id,
  };
}

interface StatusEffectPrefill {
  effectId: string;
  layers: number;
  defenderSide: Side;
}

function buildStatusEffectPrefill(
  skill: SkillDefinitionOut | undefined,
  actorSide: Side,
  targetSide: Side,
  currentHitCount: number,
): StatusEffectPrefill | null {
  const operations = parseEffectOperations(skill?.effect_operations_json);
  for (const operation of operations) {
    const opType = asString(operation.op_type ?? operation.operation ?? operation.type);
    if (!["apply_effect", "add_layers", "dynamic_apply_effect"].includes(opType ?? "")) continue;
    const effectId = asString(operation.effect_id);
    if (!effectId) continue;
    const staticLayers = firstPositiveInteger(
      operation.layers,
      operation.add_layers,
      operation.layer_delta,
      operation.default_layers,
    );
    const layersPerHit = firstPositiveInteger(
      operation.layers_per_hit,
      operation.layers_per_combo,
      operation.layers_multiplier,
      operation.layers_per_source_layer,
    );
    const dynamicLayers = operation.layers_from === "current_hit_count"
      || operation.layers_from === "skill_hit_count"
      || operation.layers_from === "effective_hit_count"
      ? Math.max(1, currentHitCount || 1) * (layersPerHit ?? 1)
      : null;
    const layers = staticLayers ?? dynamicLayers;
    if (layers === null) continue;
    return {
      effectId,
      layers,
      defenderSide: resolveOperationTargetSide(operation.target, actorSide, targetSide),
    };
  }
  return null;
}

function parseEffectOperations(rawJson?: string | null): Record<string, unknown>[] {
  if (!rawJson) return [];
  try {
    const value = JSON.parse(rawJson) as unknown;
    if (!Array.isArray(value)) return [];
    return value.filter((item): item is Record<string, unknown> =>
      Boolean(item) && typeof item === "object" && !Array.isArray(item),
    );
  } catch {
    return [];
  }
}

function resolveOperationTargetSide(target: unknown, actorSide: Side, targetSide: Side): Side {
  if (target === "self") return "self";
  if (target === "enemy") return "enemy";
  if (target === "self_side" || target === "actor_side" || target === "source_side") {
    return actorSide;
  }
  if (target === "enemy_side" || target === "opponent_side" || target === "defender_side") {
    return actorSide === "self" ? "enemy" : "self";
  }
  if (target === "target_side" || target === "defender" || target === "target") {
    return targetSide;
  }
  return targetSide;
}

function firstPositiveInteger(...values: unknown[]): number | null {
  for (const value of values) {
    const numeric = typeof value === "number" ? value : Number(value);
    if (Number.isFinite(numeric) && numeric > 0) return Math.floor(numeric);
  }
  return null;
}

function integerValue(value: unknown): number | null {
  const numeric = typeof value === "number" ? value : Number(value);
  return Number.isFinite(numeric) ? Math.trunc(numeric) : null;
}

function numberValue(value: unknown): number | null {
  const numeric = typeof value === "number" ? value : Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

interface ComboDamagePrefill {
  isCombo: boolean;
  hitCount: number | null;
}

interface EffectiveComboPrefill {
  isCombo: boolean;
  hitCount: number | null;
  modifierDelta: number;
  modifierMultiplier: number;
  source: "skill_rule_prefill" | "auto_effect_prefill";
  prefillKey: string | null;
}

function buildComboDamagePrefill(skill: SkillDefinitionOut | null | undefined): ComboDamagePrefill {
  const hitRule = parseJsonRecord(skill?.hit_rule_json);
  const ruleHitCount = firstPositiveInteger(hitRule?.hit_count);
  const ruleDisplayType = asString(hitRule?.damage_display_type);
  const conditionalRule = parseRecordValue(hitRule?.conditional_hit_rule);
  const conditionalHitCount = firstPositiveInteger(conditionalRule?.hit_count);
  const descriptionHitCount = inferHitCountFromText(skill?.raw_description);
  const hitCount = [ruleHitCount, conditionalHitCount, descriptionHitCount].find(
    (value): value is number => typeof value === "number" && value > 1,
  ) ?? null;
  return {
    isCombo: ruleDisplayType === "combo_repeated_damage" || hitCount !== null,
    hitCount,
  };
}

function buildEffectiveComboPrefill({
  basePrefill,
  dedicationHits,
  skill,
  activeEffects,
  effectDefinitions,
  skillSlots,
  actorSide,
  actorElfId,
  conditionFlags,
}: {
  basePrefill: ComboDamagePrefill;
  dedicationHits: number | null;
  skill: SkillDefinitionOut | null | undefined;
  activeEffects: BattleEffectInstanceDict[];
  effectDefinitions: Map<string, EffectDefinitionOut>;
  skillSlots: NonNullable<BattleFormState["skill_slots"]>;
  actorSide: Side;
  actorElfId?: string | null;
  conditionFlags: Record<string, boolean>;
}): EffectiveComboPrefill {
  if (dedicationHits !== null) {
    return {
      isCombo: dedicationHits > 1,
      hitCount: dedicationHits,
      modifierDelta: 0,
      modifierMultiplier: 1,
      source: "auto_effect_prefill",
      prefillKey: [skill?.skill_id, actorSide, actorElfId, "dedication", dedicationHits].join(":"),
    };
  }
  if (!basePrefill.isCombo) {
    return {
      isCombo: false,
      hitCount: null,
      modifierDelta: 0,
      modifierMultiplier: 1,
      source: "skill_rule_prefill",
      prefillKey: skill?.skill_id ? `${skill.skill_id}:not_combo` : null,
    };
  }
  const baseHitCount = Math.max(1, basePrefill.hitCount ?? 1);
  const slotId = skillSlots.find(
    (slot) =>
      slot.side === actorSide
      && slot.elf_id === actorElfId
      && slot.skill_id === skill?.skill_id,
  )?.slot_id ?? "";
  const modifier = resolveHitCountModifierFromEffects({
    activeEffects,
    effectDefinitions,
    skill,
    actorSide,
    actorElfId,
    slotId,
    conditionFlags,
  });
  const hitCount = Math.max(
    1,
    Math.trunc((baseHitCount + modifier.delta) * modifier.multiplier),
  );
  return {
    isCombo: true,
    hitCount,
    modifierDelta: modifier.delta,
    modifierMultiplier: modifier.multiplier,
    source:
      modifier.delta !== 0 || modifier.multiplier !== 1
        ? "auto_effect_prefill"
        : "skill_rule_prefill",
    prefillKey: [
      skill?.skill_id ?? "",
      actorSide,
      actorElfId ?? "",
      baseHitCount,
      modifier.signature,
      hitCount,
    ].join(":"),
  };
}

function resolveHitCountModifierFromEffects({
  activeEffects,
  effectDefinitions,
  skill,
  actorSide,
  actorElfId,
  slotId,
  conditionFlags,
}: {
  activeEffects: BattleEffectInstanceDict[];
  effectDefinitions: Map<string, EffectDefinitionOut>;
  skill: SkillDefinitionOut | null | undefined;
  actorSide: Side;
  actorElfId?: string | null;
  slotId: string;
  conditionFlags: Record<string, boolean>;
}): { delta: number; multiplier: number; signature: string } {
  let delta = 0;
  let multiplier = 1;
  const signatureParts: string[] = [];
  for (const effect of activeEffects) {
    if (!effectAppliesToActorSkill(effect, actorSide, actorElfId, slotId)) continue;
    if (typeof effect.remaining_uses === "number" && effect.remaining_uses <= 0) continue;
    const definition = effectDefinitions.get(effect.effect_id);
    const rule = parseJsonRecord(definition?.skill_modifier_json);
    if (!rule || !skillModifierRuleMatches(rule, skill, conditionFlags)) continue;
    const layers = typeof effect.layers === "number" && Number.isFinite(effect.layers) ? effect.layers : 1;
    let itemDelta = integerValue(rule.hit_count_delta) ?? 0;
    const perLayer = numberValue(rule.hit_count_delta_per_layer);
    if (perLayer !== null) itemDelta += Math.trunc(perLayer * layers);
    let itemMultiplier = numberValue(rule.hit_count_multiplier) ?? 1;
    const multiplierAddPerLayer = numberValue(rule.hit_count_multiplier_add_per_layer);
    if (multiplierAddPerLayer !== null) itemMultiplier *= 1 + multiplierAddPerLayer * layers;
    itemMultiplier = Math.max(0, itemMultiplier);
    if (itemDelta === 0 && itemMultiplier === 1) continue;
    delta += itemDelta;
    multiplier *= itemMultiplier;
    signatureParts.push(
      `${effect.instance_id}:${effect.effect_id}:${layers}:${itemDelta}:${itemMultiplier}`,
    );
  }
  return { delta, multiplier, signature: signatureParts.join("|") || "no_modifier" };
}

function effectAppliesToActorSkill(
  effect: BattleEffectInstanceDict,
  actorSide: Side,
  actorElfId: string | null | undefined,
  slotId: string,
): boolean {
  if (effect.owner_scope === "field") return true;
  if (effect.owner_scope === "side") return effect.owner_side === actorSide;
  if (effect.owner_scope === "elf") {
    return effect.owner_side === actorSide && (!actorElfId || effect.owner_elf_id === actorElfId);
  }
  if (effect.owner_scope === "skill_slot") {
    return Boolean(slotId) && effect.owner_skill_slot_id === slotId;
  }
  return false;
}

function skillModifierRuleMatches(
  rule: Record<string, unknown>,
  skill: SkillDefinitionOut | null | undefined,
  conditionFlags: Record<string, boolean>,
): boolean {
  const elementType = rule.element_type;
  if (elementType !== undefined && String(elementType) !== skill?.element_type) return false;
  const requiredConditionFlag = asString(rule.required_condition_flag);
  if (requiredConditionFlag && conditionFlags[requiredConditionFlag] !== true) return false;
  if (rule.requires_burst === true && conditionFlags.burst_triggered !== true && conditionFlags.burst_active !== true) {
    return false;
  }
  const skillCategory = rule.skill_category;
  if (skillCategory === undefined || skillCategory === null) return true;
  const actualCategory = skill?.skill_category;
  if (Array.isArray(skillCategory)) {
    return skillCategory.map(String).includes(String(actualCategory));
  }
  const expected = String(skillCategory);
  if (expected === "attack" || expected === "physical_or_magic") {
    return actualCategory === "physical" || actualCategory === "magic";
  }
  return expected === actualCategory;
}

function parseJsonRecord(rawJson?: string | null): Record<string, unknown> | null {
  if (!rawJson) return null;
  try {
    return parseRecordValue(JSON.parse(rawJson) as unknown);
  } catch {
    return null;
  }
}

function parseRecordValue(value: unknown): Record<string, unknown> | null {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function skillMayApplyPoison(skill?: SkillDefinitionOut | null): boolean {
  if (!skill) return false;
  const source = [skill.raw_description, skill.effect_operations_json, skill.damage_rule_json]
    .filter(Boolean).join(" ").toLowerCase();
  return source.includes("poison") || source.includes("中毒") || source.includes("毒");
}

function skillResponseTarget(skill?: SkillDefinitionOut | null): string | null {
  const rule = parseJsonRecord(skill?.damage_rule_json);
  const explicit = asString(parseRecordValue(rule?.response_rule)?.target);
  if (explicit) return explicit;
  const target = skill?.raw_description?.match(/应对(状态|防御|攻击)(?:[：:]|时)/)?.[1];
  return target === "状态" ? "status" : target === "防御" ? "defense" : target === "攻击" ? "attack" : null;
}

function ResponseFacts({
  skill,
  responseAttackSuccess,
  onResponseAttackSuccess,
  responseDefenseSuccess,
  onResponseDefenseSuccess,
  responseStatusSuccess,
  onResponseStatusSuccess,
}: {
  skill?: SkillDefinitionOut | null;
  responseAttackSuccess: OptionalBoolInput;
  onResponseAttackSuccess: (value: OptionalBoolInput) => void;
  responseDefenseSuccess: OptionalBoolInput;
  onResponseDefenseSuccess: (value: OptionalBoolInput) => void;
  responseStatusSuccess: OptionalBoolInput;
  onResponseStatusSuccess: (value: OptionalBoolInput) => void;
}) {
  const target = skillResponseTarget(skill);
  if (target === "attack") {
    return <ResponseResultSelect label="应对攻击" value={responseAttackSuccess} onChange={onResponseAttackSuccess} />;
  }
  if (target === "defense") {
    return <ResponseResultSelect label="应对防御" value={responseDefenseSuccess} onChange={onResponseDefenseSuccess} />;
  }
  if (target === "status") {
    return <ResponseResultSelect label="应对状态" value={responseStatusSuccess} onChange={onResponseStatusSuccess} />;
  }
  return null;
}

function inferHitCountFromText(text?: string | null): number | null {
  if (!text) return null;
  const normalized = text.replace(/[\uFF10-\uFF19]/g, (char) =>
    String.fromCharCode(char.charCodeAt(0) - 0xfee0),
  );
  const hitUnit = "[\\u6B21\\u6BB5\\u4E0B]";
  const rangeMatch = normalized.match(
    new RegExp(`(\\d+)\\s*(?:[-~\\uFF5E\\u81F3\\u5230])\\s*(\\d+)\\s*${hitUnit}`),
  );
  if (rangeMatch) {
    const lower = Number(rangeMatch[1]);
    const upper = Number(rangeMatch[2]);
    if (Number.isFinite(lower) && Number.isFinite(upper) && Math.max(lower, upper) > 1) {
      return Math.min(lower, upper);
    }
  }
  const hitWords = [
    "\\u8FDE\\u51FB",
    "\\u8FDE\\u7EED",
    "\\u653B\\u51FB",
    "\\u9020\\u6210",
    "\\u91CD\\u590D",
    "\\u6BCF\\u56DE\\u5408",
    "\\u6BCF\\u6B21",
  ].join("|");
  const damageWords = ["\\u4F24\\u5BB3", "\\u653B\\u51FB", "\\u8FDE\\u51FB"].join("|");
  const patterns = [
    new RegExp(`(?:${hitWords})\\D{0,8}(\\d+)\\s*${hitUnit}`),
    new RegExp(`(\\d+)\\s*${hitUnit}\\D{0,8}(?:${damageWords})`),
  ];
  for (const pattern of patterns) {
    const match = normalized.match(pattern);
    const hitCount = match ? Number(match[1]) : Number.NaN;
    if (Number.isFinite(hitCount) && hitCount > 1) return Math.floor(hitCount);
  }
  return null;
}

function DamageForm({ battleId, state, defaultSide, plannedAction, compact = false, onDone }: { battleId: string; state: BattleFormState; defaultSide?: Side | null; plannedAction?: PlannedActionPrefill; compact?: boolean; onDone: (result: DamageEventCreateResult) => void }) {
  const activeIds = useActiveElfIds(state, defaultSide);
  const [damageDisplayType, setDamageDisplayType] = useState<DamageDisplayType>("single_damage");
  const [attackerSide, setAttackerSide] = useState<Side>(activeIds.attackerSide as Side);
  const [defenderSide, setDefenderSide] = useState<Side>(activeIds.defenderSide as Side);
  const [skillId, setSkillId] = useState<string | null>(plannedAction?.skillId ?? null);
  const [defenseSkillId, setDefenseSkillId] = useState<string | null>(null);
  const [responseAttackSuccess, setResponseAttackSuccess] = useState<OptionalBoolInput>("");
  const [responseDefenseSuccess, setResponseDefenseSuccess] = useState<OptionalBoolInput>("");
  const [responseStatusSuccess, setResponseStatusSuccess] = useState<OptionalBoolInput>("");
  const [actorMovesBeforeTarget, setActorMovesBeforeTarget] = useState(false);
  const [actorMovesAfterTarget, setActorMovesAfterTarget] = useState(false);
  const [targetSwitchedThisTurn, setTargetSwitchedThisTurn] = useState(false);
  const [targetDefeated, setTargetDefeated] = useState(false);
  const [skillCompletion, setSkillCompletion] = useState<SkillCompletion | "">("completed");
  const [targetPoisonImmunity, setTargetPoisonImmunity] = useState<OptionalBoolInput>("");
  const [hitIndex, setHitIndex] = useState<number | "">("");
  const [hitResult, setHitResult] = useState<HitResult | "">("");
  const [actionChoice, setActionChoice] = useState("");
  const timeline = useQuery({
    queryKey: ["timeline", battleId],
    queryFn: () => api.battles.timeline(battleId),
    enabled: Boolean(skillId),
  });
  const [damageReduced, setDamageReduced] = useState<number | "">("");
  const [hitCount, setHitCount] = useState(2);
  const [notes, setNotes] = useState("");
  const [syncObservation, setSyncObservation] = useState(true);
  const [resolveRules, setResolveRules] = useState(true);
  const [damageTolerance, setDamageTolerance] = useState(0);
  const [observedEnergyCost, setObservedEnergyCost] = useState<number | "">("");
  const [comboPrefilledSkillId, setComboPrefilledSkillId] = useState<string | null>(null);
  const [hitCountManuallyEdited, setHitCountManuallyEdited] = useState(false);

  const attackerElfId = attackerSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const defenderElfId = defenderSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const attackerElf = state.elves.find((elf) => elf.side === attackerSide && elf.elf_id === attackerElfId);
  const defenderElf = state.elves.find((elf) => elf.side === defenderSide && elf.elf_id === defenderElfId);
  const evidence = useDamageEvidence(
    defenderSide,
    defenderElf,
    [skillId ?? "", actionChoice, state.battle.turn_number].join(":"),
    damageDisplayType === "combo_repeated_damage" && hitIndex === "" ? hitCount : 1,
  );
  const attackerPanelStats = toPanelStats(attackerElf?.panel_stats_json);
  const defenderPanelStats = toPanelStats(defenderElf?.panel_stats_json);
  const selectedDamageSkillQuery = useQuery({
    queryKey: ["skill", skillId],
    queryFn: () => api.skills.get(skillId!),
    enabled: Boolean(skillId),
    retry: false,
  });
  const dedicationHits = useResolvedHits(state, attackerSide, skillId, selectedDamageSkillQuery.data?.skill_name);
  const segmented = damageDisplayType === "combo_repeated_damage" && hitIndex !== "";
  const acceptsReduction = (damageDisplayType === "single_damage" || segmented)
    && hitResult !== "missed" && hitResult !== "unknown";
  useEffect(() => setDamageReduced(""), [
    attackerSide, defenderElfId, skillId, defenseSkillId, hitIndex, damageDisplayType, state.battle.turn_number,
  ]);
  useEffect(() => setObservedEnergyCost(""), [attackerSide, defenderSide, skillId, actionChoice, state.battle.turn_number]);
  const resolvedSingleDamage = evidence.total;
  const observedTotalDamage = resolvedSingleDamage;
  useEffect(() => setActionChoice(""), [attackerSide, attackerElfId, skillId, state.battle.turn_number]);
  const actions = timeline.data?.find((turn) => turn.turn_number === state.battle.turn_number)
    ?.events.map(({ event }) => event).filter((event) => {
      if (event.is_voided || !event.skill_confirmed || event.actor_side !== attackerSide
        || event.actor_elf_id !== attackerElfId || event.skill_id !== skillId) return false;
      if (!["skill_use", "damage", "combo_damage"].includes(event.event_type)) return false;
      try {
        const data = JSON.parse(event.payload_json || "{}") as {
          action_event_id?: string; hit_index?: number; skill_completion?: string;
          charge_release_outcome?: string; skill_runtime?: { charge?: { phase?: string } };
        };
        if (data.skill_completion === "interrupted"
          || ["interrupted", "defeated"].includes(data.charge_release_outcome ?? "")
          || ["charge_started", "blocked_different_skill_charged"].includes(data.skill_runtime?.charge?.phase ?? "")) return false;
        if (event.event_type === "skill_use") return !data.action_event_id || data.action_event_id === event.event_id;
        return data.action_event_id === event.event_id && data.hit_index === 1;
      } catch { return false; }
    }) ?? [];
  const selectedAction = actions.some((event) => event.event_id === actionChoice) ? actionChoice : undefined;
  // 补录已确认的出招时，优先使用出招当时记录的段数，避免套用之后增加的奉献。
  const origin = selectedAction ? actions.find((event) => event.event_id === selectedAction)
    : !actionChoice && actions.length === 1 ? actions[0] : undefined;
  const { liveChoice, loadingChoices } = useLiveChoice(skillId);
  const [counterSkill, setCounterSkill] = useState<string | null>(null);
  const [counterCost, setCounterCost] = useState("");
  const counter = !origin && selectedDamageSkillQuery.data?.skill_name === "截拳"
    && optionalBool(responseStatusSuccess) === true && !["interrupted", "unknown"].includes(skillCompletion);
  useEffect(() => { setCounterSkill(null); setCounterCost(""); },
    [attackerSide, attackerElfId, skillId, actionChoice, state.battle.turn_number]);
  const [damageSelections, setDamageSelections] = useState<Record<string, string>>({});
  useEffect(() => setDamageSelections({}), [attackerSide, attackerElfId, skillId, actionChoice, state.battle.turn_number]);
  const received = useReceivedAttack(
    !origin && selectedDamageSkillQuery.data?.skill_name === "怨力打击"
    && releasing(state, attackerSide, attackerElfId, skillId)
    && skillCompletion !== "interrupted" && skillCompletion !== "unknown",
    attackerElfId, state.battle.turn_number,
  );
  const damageChoices = !origin && skillCompletion !== "interrupted" && skillCompletion !== "unknown"
    && (damageDisplayType !== "combo_repeated_damage" || !hitIndex || hitIndex === 1)
    ? liveChoice?.choices ?? [] : [];
  const allocation = useAllocation(
    !origin && skillCompletion !== "interrupted" && skillCompletion !== "unknown"
      && liveChoice && timeline.data?.some(turn => turn.turn_number === state.battle.turn_number
        && turn.events.some(({ event }) => event.event_type === "switch_elf" && !event.is_voided
          && event.actor_side !== attackerSide && event.actor_elf_id !== event.target_elf_id))
      ? selectedDamageSkillQuery.data?.skill_name : undefined,
    state, attackerSide, skillId,
  );
  const needsSelection = allocation.invalid || damageChoices.some((choice) => !damageSelections[choice.id]);
  const runtime = parseRecordValue(parseJsonRecord(origin?.payload_json)?.skill_runtime);
  const uses = runtime?.s6_uses ?? parseRecordValue(runtime?.live_rule)?.uses;
  const useCount = origin?.event_type === "skill_use" && Array.isArray(uses) ? uses.length : 0;
  const [useChoice, setUseChoice] = useState("");
  useEffect(() => setUseChoice(""), [origin?.event_id, actionChoice, skillId, state.battle.turn_number]);
  const useIndex = useCount > 1 && useChoice ? Number(useChoice) : undefined;
  const steps = Array.isArray(uses) ? uses.map(parseRecordValue) : [];
  const pendingPower = useCount > 1 && (useIndex ? [steps[useIndex - 1]] : steps).some(step =>
    !step || (Array.isArray(step.unknown) && step.unknown.length > 0) ||
    (!useIndex && (step.hits !== steps[0]?.hits ||
      JSON.stringify(step.current_attack) !== JSON.stringify(steps[0]?.current_attack))));
  const resolvedHits = origin ? firstPositiveInteger(
    steps[(useIndex ?? 1) - 1]?.hits ?? runtime?.effective_hit_count) :
    actionChoice === "new" || !actions.length ? dedicationHits : null;
  useEffect(() => {
    if (!skillId) {
      setComboPrefilledSkillId(null);
      return;
    }
    const key = [attackerSide, attackerElfId, skillId, actionChoice, resolvedHits].join(":");
    if (comboPrefilledSkillId === key || hitCountManuallyEdited) return;
    if (selectedDamageSkillQuery.data?.skill_id !== skillId) return;
    const prefill = buildComboDamagePrefill(selectedDamageSkillQuery.data);
    const combo = resolvedHits !== null ? resolvedHits > 1 : prefill.isCombo;
    if (combo) {
      setDamageDisplayType("combo_repeated_damage");
      setHitCount(resolvedHits ?? prefill.hitCount ?? 2);
    } else {
      setDamageDisplayType((current) => current === "combo_repeated_damage" ? "single_damage" : current);
    }
    setComboPrefilledSkillId(key);
  }, [actionChoice, attackerSide, attackerElfId, comboPrefilledSkillId, hitCountManuallyEdited,
    resolvedHits, selectedDamageSkillQuery.data, skillId]);
  const conditionFlags = buildConditionFlags({
    actor_moves_before_target: actorMovesBeforeTarget || undefined,
    actor_moves_after_target: actorMovesAfterTarget || undefined,
    target_switched_this_turn: targetSwitchedThisTurn || undefined,
    post_damage_defeat_condition: targetDefeated || undefined,
  });
  const enemy = attackerSide === "enemy" ? attackerElf : defenderElf;
  const enemyLeader = Boolean(enemy?.leader_form_id && enemy.runtime_form_elf_id === enemy.leader_form_id);
  const syncEstimate = syncObservation && !enemyLeader && !pendingPower && !evidence.conflict;
  const observationPayloads = buildDamageObservationPayloads({
    syncObservation: syncEstimate,
    resolveRules,
    damageDisplayType,
    battleId,
    attackerSide,
    defenderSide,
    attackerElfId,
    defenderElfId,
    attackerPanelStats,
    defenderPanelStats,
    skillId,
    defenseSkillId,
    responseAttackSuccess: optionalBool(responseAttackSuccess),
    responseDefenseSuccess: optionalBool(responseDefenseSuccess),
    responseStatusSuccess: optionalBool(responseStatusSuccess),
    observedTotalDamage: observedTotalDamage ?? 0,
    damageTolerance,
    hpBefore: defenderSide === "enemy" && typeof evidence.start === "number" ? evidence.start : null,
    hpAfter: defenderSide === "enemy" && typeof evidence.after === "number" ? evidence.after : null,
    hitCount: damageDisplayType === "combo_repeated_damage" && !segmented ? hitCount : 1,
  });

  const mutation = useMutation({ mutationFn: () => (
    api.battles.createDamageEvent(battleId, {
      turn_number: state.battle.turn_number,
      attacker_side: attackerSide,
      attacker_elf_id: attackerElfId,
      defender_side: defenderSide,
      defender_elf_id: defenderElfId,
      skill_id: skillId,
      observed_energy_cost: observedEnergyCost === "" ? undefined : observedEnergyCost,
      responded_skill_id: counter && counterSkill ? counterSkill : undefined,
      responded_skill_energy_cost: counter && counterSkill && counterCost !== "" ? Number(counterCost) : undefined,
      action_event_id: useIndex ? origin?.event_id : selectedAction,
      skill_use_index: useIndex,
      ...received.fields,
      choices: allocation.input ?? (damageChoices.length ? damageChoices.map((choice) => ({
        choice_id: choice.id, option_id: damageSelections[choice.id],
      })) : undefined),
      new_action: Boolean(skillId && actionChoice === "new"),
      skill_confirmed: Boolean(skillId),
      skill_completion: skillCompletion || undefined,
      target_poison_immunity: optionalBool(targetPoisonImmunity),
      hit_index: damageDisplayType === "combo_repeated_damage" ? (hitIndex === "" ? undefined : hitIndex) : undefined,
      hit_result: damageDisplayType === "combo_repeated_damage" ? (hitResult || undefined) : undefined,
      damage_reduced: acceptsReduction && damageReduced !== "" ? damageReduced : undefined,
      defense_skill_id: defenseSkillId,
      response_attack_success: optionalBool(responseAttackSuccess),
      response_defense_success: optionalBool(responseDefenseSuccess),
      response_status_success: optionalBool(responseStatusSuccess),
      condition_flags: Object.keys(conditionFlags).length > 0 ? conditionFlags : undefined,
      damage_display_type: damageDisplayType,
      damage_value: damageDisplayType === "single_damage" ? (resolvedSingleDamage ?? undefined) : undefined,
      per_hit_damage_value: damageDisplayType === "combo_repeated_damage"
        ? (evidence.damage === "" ? undefined : Number(evidence.damage)) : undefined,
      hit_count: damageDisplayType === "combo_repeated_damage" ? hitCount : undefined,
      combo_count_source: damageDisplayType === "combo_repeated_damage" && resolvedHits !== null
        ? (hitCountManuallyEdited ? "manual_input" : "auto_effect_prefill") : undefined,
      ...evidence.fields,
      sync_observation: syncEstimate,
      damage_tolerance: damageTolerance,
      percent_tolerance: 1,
      notes,
    })
  ), onSuccess: onDone });

  const handleSkillChange = (id: string, item: SkillDefinitionOut) => {
    setSkillId(id);
    setHitCountManuallyEdited(false);
    setHitIndex("");
    setHitResult("");
    const prefill = buildComboDamagePrefill(item);
    if (prefill.isCombo) {
      setDamageDisplayType("combo_repeated_damage");
      if (prefill.hitCount !== null) setHitCount(prefill.hitCount);
    } else {
      setDamageDisplayType("single_damage");
    }
    setComboPrefilledSkillId(null);
  };

  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); mutation.mutate(); }}>
      {compact ? (
        <div className="rounded-xl border border-primary/25 bg-primary/5 p-3 text-sm">
          <div className="font-medium text-primary">记录攻击结果</div>
          <div className="mt-1 text-xs text-muted-foreground">
            {plannedAction?.skillName ?? skillId ?? "未选择技能"} · {attackerSide === "self" ? "我方攻击" : "敌方攻击"}
          </div>
          <details className="mt-2 text-xs">
            <summary className="cursor-pointer text-muted-foreground">更换攻击方、目标或技能</summary>
            <div className="mt-2 space-y-3">
              <SideSelect label="攻击方" value={attackerSide} onChange={setAttackerSide} />
              <SideSelect label="防御方" value={defenderSide} onChange={setDefenderSide} />
              <SkillSearchSelect
                elfId={attackerElf?.effective_elf_id ?? attackerElfId}
                label="技能"
                value={skillId}
                onChange={handleSkillChange}
                resultsMode="focus"
              />
            </div>
          </details>
        </div>
      ) : (
        <>
          <SideSelect label="攻击方" value={attackerSide} onChange={setAttackerSide} />
          <SideSelect label="防御方" value={defenderSide} onChange={setDefenderSide} />
          <SkillSearchSelect
            elfId={attackerElf?.effective_elf_id ?? attackerElfId}
            label="技能"
            value={skillId}
            onChange={handleSkillChange}
            resultsMode="focus"
          />
        </>
      )}
      {skillId && actions.length > 0 && (
        <label className="block space-y-1 text-sm">
          <span>本次伤害对应的行动</span>
          <Select value={actionChoice} onChange={(e) => setActionChoice(e.target.value)}>
            <option value="">自动匹配尚未录完的行动</option>
            {actions.map((event, index) => (
              <option key={event.event_id} value={event.event_id}>
                {event.event_type === "skill_use" ? "已录出招" : "继续连击"} · 第 {index + 1} 次
                {event.action_order != null ? `（顺序 ${event.action_order}）` : ""}
                {event.notes ? ` · ${event.notes}` : ""}
              </option>
            ))}
            <option value="new">另一次出招 · 重新扣费</option>
          </Select>
        </label>
      )}
      {useCount > 1 && (
        <label className="block space-y-1 text-sm">
          <span>本次伤害对应第几次使用</span>
          <Select value={useChoice} onChange={e => setUseChoice(e.target.value)}>
            <option value="">未区分次数</option>
            {steps.map((step, i) => {
              const attack = parseRecordValue(step?.current_attack);
              const bonus = attack?.mode === "current_add" && typeof attack.value === "number" ? attack.value : null;
              const detail = typeof step?.hits === "number" && step.source === "高能脉冲"
                ? " · " + step.hits + " 段" : bonus ? " · 威力 +" + bonus : "";
              return <option key={i} value={i + 1}>第 {i + 1} 次{detail}</option>;
            })}
          </Select>
          <span className="block text-xs text-muted-foreground">
            每次使用的伤害分开录入，连击段号从 1 重新开始。
          </span>
        </label>
      )}
      <section className="space-y-2 rounded-2xl border border-primary/25 bg-primary/5 p-3">
        <div>
          <h3 className="text-sm font-semibold text-primary">先记受击血量</h3>
          <p className="mt-1 text-xs text-muted-foreground">
            这是反推面板最重要的证据。先填游戏里看到的受击前、受击后 HP，实际伤害不确定时可以留空。
          </p>
        </div>
        <div>
          <label className="text-sm font-medium">伤害显示类型</label>
          <Select value={damageDisplayType} onChange={(e) => setDamageDisplayType(e.target.value as DamageDisplayType)}>
            <option value="single_damage">单次伤害</option>
            <option value="combo_repeated_damage">连击伤害</option>
          </Select>
        </div>
        {damageDisplayType === "combo_repeated_damage" ? (
          <NumberField label="连击次数" value={hitCount} onChange={(value) => { setHitCount(value); setHitCountManuallyEdited(true); }} />
        ) : null}
        <DamageEvidence
          evidence={evidence}
          label={damageDisplayType === "combo_repeated_damage"
            ? (segmented ? `第 ${hitIndex} 段实际伤害` : "每段实际伤害")
            : "实际伤害"}
          minDamage={0}
        />
        {damageDisplayType === "combo_repeated_damage" && (
          <p className="text-xs text-muted-foreground">
            {segmented ? `只记录第 ${hitIndex} 段，系统按当前段 HP 变化保存。`
              : `未填段号，按 ${hitCount} 段计算整招总伤害。`}
          </p>
        )}
      </section>
      <ResponseFacts
        skill={selectedDamageSkillQuery.data}
        responseAttackSuccess={responseAttackSuccess}
        onResponseAttackSuccess={setResponseAttackSuccess}
        responseDefenseSuccess={responseDefenseSuccess}
        onResponseDefenseSuccess={setResponseDefenseSuccess}
        responseStatusSuccess={responseStatusSuccess}
        onResponseStatusSuccess={setResponseStatusSuccess}
      />
      {counter && <div className="space-y-2">
        <SkillSearchSelect label="截拳 · 被打断的状态技能" value={counterSkill}
          onChange={id => { setCounterSkill(id); setCounterCost(""); }} elfId={defenderElfId} resultsMode="focus" />
        {counterSkill && <Input aria-label="被打断技能实际能耗" placeholder="实际能耗（未知时不自动回能）"
          type="number" min={0} step={1} value={counterCost} onChange={e => setCounterCost(e.target.value)} />}
      </div>}
      <ObservedEnergyCost value={observedEnergyCost} onChange={setObservedEnergyCost} />
      {allocation.fields}
      {damageChoices.length > 0 ? (
        <section className="rounded-2xl border border-info/25 bg-info/5 p-3">
          <h3 className="text-sm font-semibold text-info">技能特殊选择</h3>
          <p className="mt-1 mb-2 text-xs text-muted-foreground">只有技能规则要求选择时才会出现。选择结果会和本次 HP 证据一起保存。</p>
          <SkillChoiceFields scope="damage" availableChoices={damageChoices} live loading={mutation.isPending}
            choiceSelections={damageSelections} setChoiceSelections={setDamageSelections} />
        </section>
      ) : null}
      <details className="rounded-2xl border bg-raised/60 p-3 text-sm">
        <summary className="cursor-pointer font-medium text-foreground">
          高级覆盖：手动指定防御 / 应对上下文
        </summary>
        <div className="mt-3 space-y-3">
          <div className="rounded-xl border bg-raised/60 p-3 text-xs text-muted-foreground">
            正常回合流程下先在“结算本回合”记录防御动作，这里保持空白即可。只有补录旧事件、自动继承失败或调试后端应对字段时，才需要手动覆盖。
          </div>
          <SkillSearchSelect
            label="防御/应对技能"
            value={defenseSkillId}
            onChange={(id) => setDefenseSkillId(id)}
            elfId={defenderElf?.effective_elf_id ?? defenderElfId}
            resultsMode="focus"
          />
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => {
              setDefenseSkillId(null);
              setResponseAttackSuccess("");
              setResponseDefenseSuccess("");
              setResponseStatusSuccess("");
              setActorMovesBeforeTarget(false);
              setActorMovesAfterTarget(false);
              setTargetSwitchedThisTurn(false);
              setTargetDefeated(false);
            }}
          >
            清空高级覆盖
          </Button>
        </div>
      </details>
      {compact ? (
        <details className="rounded-xl border bg-raised/40 p-3">
          <summary className="cursor-pointer text-xs text-muted-foreground">行动条件与击杀标记</summary>
          <div className="mt-3">
            <ConditionFlagGroup
              flags={[
                ["先于目标行动", actorMovesBeforeTarget, setActorMovesBeforeTarget],
                ["后于目标行动", actorMovesAfterTarget, setActorMovesAfterTarget],
                ["目标本回合切换", targetSwitchedThisTurn, setTargetSwitchedThisTurn],
                ["本次击败目标", targetDefeated, setTargetDefeated],
              ]}
            />
          </div>
        </details>
      ) : (
        <ConditionFlagGroup
          flags={[
            ["先于目标行动", actorMovesBeforeTarget, setActorMovesBeforeTarget],
            ["后于目标行动", actorMovesAfterTarget, setActorMovesAfterTarget],
            ["目标本回合切换", targetSwitchedThisTurn, setTargetSwitchedThisTurn],
            ["本次击败目标", targetDefeated, setTargetDefeated],
          ]}
        />
      )}
      <CompletionFacts
        skillCompletion={skillCompletion}
        onSkillCompletionChange={setSkillCompletion}
        showPoisonImmunity={skillMayApplyPoison(selectedDamageSkillQuery.data)}
        targetPoisonImmunity={targetPoisonImmunity}
        onTargetPoisonImmunityChange={setTargetPoisonImmunity}
        hitCount={damageDisplayType === "combo_repeated_damage" ? hitCount : null}
        hitIndex={hitIndex}
        onHitIndexChange={setHitIndex}
        hitResult={hitResult}
        onHitResultChange={setHitResult}
      />
      {received.input}
      {acceptsReduction && (
        <label className="block space-y-1 text-sm">
          <span>防御方本段实际减免（可选）</span>
          <Input type="number" min={0} step={1} value={damageReduced}
            onChange={(e) => setDamageReduced(e.target.value === "" ? "" : Math.max(0, Math.floor(Number(e.target.value))))}
            placeholder="无畏之心按此值回血，未知请留空" />
        </label>
      )}
      <details className="rounded-2xl border bg-raised/60 p-3 text-sm" open={!compact}>
        <summary className="cursor-pointer font-medium">反推与同步设置</summary>
        <div className="mt-3 space-y-3">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={syncEstimate} disabled={enemyLeader || pendingPower || evidence.conflict}
            onChange={(e) => setSyncObservation(e.target.checked)} />
          <span>{evidence.conflict ? "血量与伤害读数冲突，本笔只保存证据，不参与反推"
            : pendingPower ? (steps.some(step => step?.hits !== steps[0]?.hits)
              ? "各次段数不同，仅保存伤害。请选择第几次使用。"
              : "条件威力未确认，仅保存伤害。请核对使用次数和出招条件。")
            : enemyLeader ? "敌方已首领化，保留伤害记录，暂停反推原形面板" : "同步写入实时面板估计观察"}</span>
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={resolveRules} onChange={(e) => setResolveRules(e.target.checked)} disabled={!syncEstimate || enemyLeader || pendingPower} />
          <span>启用后端规则解析（技能、本系、克制、应对）</span>
        </label>
        <NumberField label="伤害容差" value={damageTolerance} onChange={setDamageTolerance} />
        {syncEstimate && observationPayloads.length === 0 ? (
          <div className="rounded-xl border border-warning/25 bg-warning/10 p-2 text-xs text-warning">
            当前缺少可用于反推的技能、敌方目标、伤害值或面板信息，本次只会记录事件。
          </div>
        ) : null}
        </div>
      </details>
      {mutation.error ? <div className="rounded-xl border border-destructive/25 bg-destructive/10 p-2 text-xs text-destructive">提交失败：{String((mutation.error as Error).message)}</div> : null}
      {compact ? (
        <details className="rounded-xl border bg-raised/40 p-3">
          <summary className="cursor-pointer text-xs text-muted-foreground">备注</summary>
          <Textarea className="mt-3" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="备注" />
        </details>
      ) : <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="备注" />}
      {/* 伤害读数允许暂缺。HP 前后读数、命中结果或状态变化本身仍可作为有效证据，
          后端会按 0 保存未知伤害，避免为了补录其它事实被迫填写一个猜测值。 */}
      <SubmitButton loading={mutation.isPending} disabled={loadingChoices || needsSelection} />
    </form>
  );
}

interface DamageObservationBuildInput {
  syncObservation: boolean;
  resolveRules: boolean;
  damageDisplayType: DamageDisplayType;
  battleId: string;
  attackerSide: Side;
  defenderSide: Side;
  attackerElfId?: string | null;
  defenderElfId?: string | null;
  attackerPanelStats: PanelStatsInput | null;
  defenderPanelStats: PanelStatsInput | null;
  skillId?: string | null;
  defenseSkillId?: string | null;
  responseAttackSuccess?: boolean | null;
  responseDefenseSuccess?: boolean | null;
  responseStatusSuccess?: boolean | null;
  observedTotalDamage: number;
  damageTolerance: number;
  hpBefore: number | null;
  hpAfter: number | null;
  hitCount: number;
}

function buildDamageObservationPayloads(input: DamageObservationBuildInput): ObservationCreate[] {
  if (!input.syncObservation || input.observedTotalDamage <= 0) return [];
  if (!input.skillId) return [];

  const enemyElfId = input.attackerSide === "enemy" ? input.attackerElfId : input.defenderElfId;
  if (!enemyElfId) return [];

  const enemyIsAttacker = input.attackerSide === "enemy";
  const payload: Record<string, unknown> = {
    ...buildDamageObservationPayloadV1({
      resolveRules: input.resolveRules,
      attackerSide: input.attackerSide,
      defenderSide: input.defenderSide,
      attackerElfId: input.attackerElfId,
      defenderElfId: input.defenderElfId,
      attackerPanelStats: input.attackerPanelStats,
      defenderPanelStats: input.defenderPanelStats,
      skillId: input.skillId,
      defenseSkillId: input.defenseSkillId,
      responseAttackSuccess: input.responseAttackSuccess,
      responseDefenseSuccess: input.responseDefenseSuccess,
      responseStatusSuccess: input.responseStatusSuccess,
      observedDamageValue: input.observedTotalDamage,
      damageTolerance: input.damageTolerance,
      hitCount: input.hitCount,
    }),
    skill_confirmed: Boolean(input.skillId),
    damage_display_type: input.damageDisplayType,
  };

  if (enemyIsAttacker) {
    if (!input.defenderPanelStats) return [];
  } else {
    if (!input.attackerPanelStats) return [];
  }

  const observations: ObservationCreate[] = [{
    enemy_elf_id: enemyElfId,
    observation_type: "damage_value",
    observed_value: input.observedTotalDamage,
    payload,
  }];

  if (!enemyIsAttacker && input.hpBefore !== null && input.hpAfter !== null) {
    const hpPercentDelta = Number((input.hpBefore - input.hpAfter).toFixed(4));
    const matching = payload.matching;
    const observed = payload.observed;
    observations.push({
      enemy_elf_id: enemyElfId,
      observation_type: "hp_percent_delta",
      observed_value: hpPercentDelta,
      payload: {
        ...payload,
        observed_hp_percent_before: input.hpBefore,
        observed_hp_percent_after: input.hpAfter,
        percent_display_mode: integerPercentPair(input.hpBefore, input.hpAfter)
          ? "floor_remaining_percent"
          : undefined,
        matching: {
          ...(typeof matching === "object" && matching !== null
            ? matching
            : {}),
          percent_tolerance: 0,
        },
        observed: {
          ...(typeof observed === "object" && observed !== null
            ? observed
            : {}),
          hp_percent_delta: hpPercentDelta,
        },
      },
    });
  }

  return observations;
}

function toPanelStats(rawJson?: string | null): PanelStatsInput | null {
  if (!rawJson) return null;
  try {
    const value = JSON.parse(rawJson) as Partial<Record<keyof PanelStatsInput, unknown>>;
    const stats: PanelStatsInput = {
      hp: Number(value.hp),
      physical_attack: Number(value.physical_attack),
      physical_defense: Number(value.physical_defense),
      magic_attack: Number(value.magic_attack),
      magic_defense: Number(value.magic_defense),
      speed: Number(value.speed),
    };
    return Object.values(stats).every((item) => Number.isFinite(item)) ? stats : null;
  } catch {
    return null;
  }
}

function normalizeHpPercent(value?: number | null): number | null {
  if (value === null || value === undefined) return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function integerPercentPair(before: number, after: number): boolean {
  return Number.isInteger(before) && Number.isInteger(after);
}

function ResourceForm({ battleId, state, defaultSide, onDone }: { battleId: string; state: { elves: BattleElfStateDict[]; battle: { turn_number: number; self_active_elf_id?: string | null; enemy_active_elf_id?: string | null } }; defaultSide?: Side | null; onDone: () => void }) {
  const [targetSide, setTargetSide] = useState<Side>(defaultSide ?? "self");
  const [resourceType, setResourceType] = useState("energy");
  const [changeType, setChangeType] = useState("gain");
  const [valueType, setValueType] = useState("value");
  const [value, setValue] = useState(1);
  const [afterValue, setAfterValue] = useState<number | "">("");
  const settingEnergy = resourceType === "energy" && changeType === "manual_set";
  const targetElfId = targetSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const mutation = useMutation({ mutationFn: () => api.battles.createResourceEvent(battleId, {
    turn_number: state.battle.turn_number,
    resource_type: resourceType,
    change_type: changeType,
    target_side: targetSide,
    target_elf_id: targetElfId,
    value_type: resourceType === "energy" ? "value" : valueType,
    value,
    after_value: settingEnergy || afterValue === "" ? undefined : Number(afterValue),
  }), onSuccess: onDone });
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); mutation.mutate(); }}>
      <SideSelect label="目标方" value={targetSide} onChange={setTargetSide} />
      <div className="grid grid-cols-2 gap-3">
        <div><label className="text-sm font-medium">资源</label><Select value={resourceType} onChange={(e) => setResourceType(e.target.value)}><option value="energy">能量</option><option value="hp">生命</option></Select></div>
        <div><label className="text-sm font-medium">变化类型</label><Select value={changeType} onChange={(e) => setChangeType(e.target.value)}><option value="gain">获得</option><option value="consume">消耗</option><option value="heal">治疗</option><option value="damage">扣除</option><option value="manual_set">手动设定</option></Select></div>
      </div>
      <div className="grid grid-cols-2 gap-3">
        {resourceType !== "energy" && <div><label className="text-sm font-medium">数值类型</label><Select value={valueType} onChange={(e) => setValueType(e.target.value)}><option value="value">数值</option><option value="percent">百分比</option></Select></div>}
        <NumberField label={settingEnergy ? "设定为多少能量" : "变化值"} value={value} onChange={setValue} />
      </div>
      {!settingEnergy && <NumberMaybeField label="变化后观测值（可空）" value={afterValue} onChange={setAfterValue} />}
      {mutation.error && <div role="alert" className="text-sm text-destructive">{mutation.error.message}</div>}
      <SubmitButton loading={mutation.isPending} />
    </form>
  );
}

function EffectForm({ battleId, state, defaultSide, onDone }: { battleId: string; state: { elves: BattleElfStateDict[]; battle: { turn_number: number; self_active_elf_id?: string | null; enemy_active_elf_id?: string | null } }; defaultSide?: Side | null; onDone: () => void }) {
  const [effectId, setEffectId] = useState<string | null>(null);
  const [selectedEffect, setSelectedEffect] = useState<EffectDefinitionOut | null>(null);
  const [ownerScope, setOwnerScope] = useState("elf");
  const [ownerSide, setOwnerSide] = useState<Side>(defaultSide ?? "self");
  const [layers, setLayers] = useState(1);
  const [remainingTurns, setRemainingTurns] = useState<number | "">("");
  const ownerElfId = ownerSide === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const layerSummary = buildEffectLayerSummary(selectedEffect ?? undefined, layers);
  const updateLayers = (value: number) => {
    const normalized = Math.max(1, value || 1);
    setLayers(selectedEffect?.max_layers ? Math.min(normalized, selectedEffect.max_layers) : normalized);
  };
  const mutation = useMutation({ mutationKey: ["battle-effects", battleId], mutationFn: () => api.effects.apply({
    battle_id: battleId,
    effect_id: effectId!,
    owner_scope: ownerScope,
    owner_side: ownerScope === "field" ? undefined : ownerSide,
    owner_elf_id: ownerScope === "elf" ? ownerElfId : undefined,
    field_id: ownerScope === "field" ? "main" : undefined,
    turn_number: state.battle.turn_number,
    layers,
    remaining_turns: remainingTurns === "" ? undefined : Number(remainingTurns),
  }), onSuccess: onDone });
  return (
    <form className="space-y-4" onSubmit={(e) => {
      e.preventDefault();
      if (!effectId) return;
      mutation.mutate();
    }}>
      <div className="rounded-2xl border bg-raised/60 p-3 text-sm text-foreground/80">
        这里只用于施加、更新或修正最终状态/天气结果。灼烧、中毒、棘刺等可见扣血请在“记录状态技能已发动”的抽屉里勾选“状态/印记结算伤害”录入，避免和普通状态修正混在一起。
      </div>
      <EffectSearchSelect
        label="状态"
        value={effectId}
        onChange={(id, item) => {
          setEffectId(id);
          setSelectedEffect(item);
          setLayers(item.default_layers ?? 1);
          setOwnerScope(item.owner_scope || "elf");
        }}
        resultsMode="focus"
      />
      <div><label className="text-sm font-medium">归属范围</label><Select value={ownerScope} onChange={(e) => setOwnerScope(e.target.value)}><option value="elf">精灵</option><option value="side">队伍侧</option><option value="field">全战场</option><option value="skill_slot">技能槽</option><option value="turn">当前回合</option></Select></div>
      {ownerScope !== "field" ? <SideSelect label="归属方" value={ownerSide} onChange={setOwnerSide} /> : null}
      <div className="grid grid-cols-2 gap-3">
        <NumberField label="层数" value={layers} onChange={updateLayers} />
        <NumberMaybeField label="剩余回合" value={remainingTurns} onChange={setRemainingTurns} />
      </div>
      {selectedEffect ? (
        <div className="rounded-2xl border bg-raised/60 p-3 text-xs text-foreground/80">
          <div className="font-medium text-foreground">层数预览</div>
          {layerSummary.hasStructuredRule ? (
            <div className="mt-1 space-y-1">
              <div>规则：{layerSummary.ruleTexts.join("；")}</div>
              <div>本次输入 {layerSummary.layerText}，对应 {layerSummary.finalTexts.join("；")}</div>
            </div>
          ) : (
            <div className="mt-1 text-muted-foreground">
              当前：{layerSummary.layerText}。该状态暂无结构化层数修正，只记录层数本身。
            </div>
          )}
        </div>
      ) : null}
      <SubmitButton loading={mutation.isPending} disabled={!effectId} />
    </form>
  );
}

function SwitchForm({ battleId, state, defaultSide, plannedAction, onDone }: { battleId: string; state: { elves: BattleElfStateDict[]; battle: { turn_number: number; self_active_elf_id?: string | null; enemy_active_elf_id?: string | null } }; defaultSide: Side; plannedAction?: PlannedActionPrefill; onDone: () => void }) {
  const [side, setSide] = useState<Side>(defaultSide);
  const [elfId, setElfId] = useState(plannedAction?.switchElfId ?? "");
  const activeElfId = side === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const candidates = useMemo(
    () => state.elves.filter((elf) => elf.side === side && elf.elf_id !== activeElfId),
    [state.elves, side, activeElfId],
  );
  useEffect(() => {
    if (!candidates.some((elf) => elf.elf_id === elfId)) {
      setElfId(candidates[0]?.elf_id ?? "");
    }
  }, [candidates, elfId]);
  const mutation = useMutation({ mutationFn: () => api.battles.switchElf(battleId, { side, elf_id: elfId, turn_number: state.battle.turn_number }), onSuccess: onDone });
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); mutation.mutate(); }}>
      <SideSelect label="切换方" value={side} onChange={(v) => { setSide(v); setElfId(""); }} />
      <div><label className="text-sm font-medium">新上场精灵</label><Select value={elfId} onChange={(e) => setElfId(e.target.value)}>{candidates.map((elf) => <option key={elf.elf_id} value={elf.elf_id}>{elf.elf_name ?? elf.elf_id}</option>)}</Select></div>
      <div className="rounded-2xl border bg-warning/10 p-3 text-sm text-warning">切换会由后端处理 clear_on_switch 状态：可切换清除的状态失效，不可清除的状态保留。</div>
      <SubmitButton loading={mutation.isPending} disabled={!elfId} />
    </form>
  );
}

function SideSelect({ label, value, onChange }: { label: string; value: Side; onChange: (side: Side) => void }) {
  return <div><label className="text-sm font-medium">{label}</label><Select value={value} onChange={(e) => onChange(e.target.value as Side)}><option value="self">我方</option><option value="enemy">敌方</option></Select></div>;
}

function NumberField({ label, value, onChange }: { label: string; value: number; onChange: (value: number) => void }) {
  return <div><label className="text-sm font-medium">{label}</label><Input type="number" value={value} onChange={(e) => onChange(Number(e.target.value))} /></div>;
}
function NumberMaybeField({ label, value, onChange }: { label: string; value: number | ""; onChange: (value: number | "") => void }) {
  return <div><label className="text-sm font-medium">{label}</label><Input type="number" value={value} onChange={(e) => onChange(e.target.value === "" ? "" : Number(e.target.value))} /></div>;
}
type OptionalBoolInput = "" | "true" | "false";
function ResponseResultSelect({ label, value, onChange }: { label: string; value: OptionalBoolInput; onChange: (value: OptionalBoolInput) => void }) {
  return (
    <div>
      <label className="text-sm font-medium">{label}</label>
      <Select value={value} onChange={(e) => onChange(e.target.value as OptionalBoolInput)}>
        <option value="">未指定</option>
        <option value="false">失败</option>
        <option value="true">成功</option>
      </Select>
    </div>
  );
}
function CompletionFacts({
  skillCompletion,
  onSkillCompletionChange,
  showPoisonImmunity = false,
  targetPoisonImmunity,
  onTargetPoisonImmunityChange,
  hitCount,
  hitIndex,
  onHitIndexChange,
  hitResult,
  onHitResultChange,
}: {
  skillCompletion: SkillCompletion | "";
  onSkillCompletionChange: (value: SkillCompletion | "") => void;
  showPoisonImmunity?: boolean;
  targetPoisonImmunity: OptionalBoolInput;
  onTargetPoisonImmunityChange: (value: OptionalBoolInput) => void;
  hitCount: number | null;
  hitIndex: number | "";
  onHitIndexChange: (value: number | "") => void;
  hitResult: HitResult | "";
  onHitResultChange: (value: HitResult | "") => void;
}) {
  return (
    <div className="rounded-2xl border border-info/25 bg-info/5 p-3 text-sm">
      <div className="mb-2 font-medium text-foreground">结算事实（可选）</div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <label className="text-sm font-medium">整招完成</label>
          <Select
            value={skillCompletion}
            onChange={(event) => onSkillCompletionChange(event.target.value as SkillCompletion | "")}
          >
            <option value="">未确认</option>
            <option value="completed">已完成</option>
            <option value="interrupted">被打断</option>
            <option value="unknown">无法判断</option>
          </Select>
        </div>
        {showPoisonImmunity ? (
          <div>
            <label className="text-sm font-medium">目标中毒免疫</label>
            <Select
              value={targetPoisonImmunity}
              onChange={(event) => onTargetPoisonImmunityChange(event.target.value as OptionalBoolInput)}
            >
              <option value="">未确认</option>
              <option value="false">不免疫</option>
              <option value="true">免疫</option>
            </Select>
          </div>
        ) : null}
      </div>
      {hitCount && hitCount > 1 ? (
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
          <NumberMaybeField
            label={`当前连击段（共 ${hitCount} 段）`}
            value={hitIndex}
            onChange={(value) => onHitIndexChange(value === "" ? "" : Math.min(hitCount, Math.max(1, value)))}
          />
          <div>
            <label className="text-sm font-medium">当前段结果</label>
            <Select value={hitResult} onChange={(event) => onHitResultChange(event.target.value as HitResult | "")}>
              <option value="">未确认</option>
              <option value="connected">命中</option>
              <option value="blocked">被挡</option>
              <option value="missed">未命中</option>
              <option value="unknown">无法判断</option>
            </Select>
          </div>
        </div>
      ) : null}
      <div className="mt-2 text-xs text-muted-foreground">
        连击只在最后一段确认整招完成。正常释放后即使被挡或未命中也会触发奉献中毒，免疫按手动确认或目标系别判断。吸血按每段实际伤害计算，只有总伤害时不推算单段。
      </div>
    </div>
  );
}
function ConditionFlagGroup({
  flags,
}: {
  flags: Array<[string, boolean, (value: boolean) => void]>;
}) {
  return (
    <div className="grid grid-cols-1 gap-2 rounded-2xl border bg-raised/60 p-3 text-sm sm:grid-cols-2">
      {flags.map(([label, checked, onChange]) => (
        <label key={label} className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={checked}
            onChange={(event) => onChange(event.target.checked)}
          />
          <span>{label}</span>
        </label>
      ))}
    </div>
  );
}

function ObservedEnergyCost({
  value,
  onChange,
}: {
  value: number | "";
  onChange: (value: number | "") => void;
}) {
  return (
    <label className="block text-sm font-medium">
      实际扣除能量（可选）
      <Input
        type="number"
        min={0}
        step={1}
        inputMode="numeric"
        value={value}
        onChange={(event) => onChange(event.target.value === ""
          ? "" : Math.max(0, Math.floor(Number(event.target.value))))}
        placeholder="按游戏显示填写，未知留空"
      />
      <span className="mt-1 block text-xs font-normal text-muted-foreground">
        记录本次实际扣费，用于区分基础费用和局内增减费。
      </span>
    </label>
  );
}

function optionalBool(value: OptionalBoolInput): boolean | undefined {
  if (value === "true") return true;
  if (value === "false") return false;
  return undefined;
}
function buildConditionFlags(flags: Record<string, boolean | undefined>): Record<string, boolean> {
  return Object.fromEntries(
    Object.entries(flags).filter((entry): entry is [string, boolean] => typeof entry[1] === "boolean"),
  );
}
function SubmitButton({ loading, disabled }: { loading: boolean; disabled?: boolean }) {
  return <Button className="w-full" type="submit" disabled={loading || disabled}>{loading ? "提交中..." : "提交事件"}</Button>;
}
