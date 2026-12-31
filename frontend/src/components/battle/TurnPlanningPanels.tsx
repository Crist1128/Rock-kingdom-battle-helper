import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { SkillSearchSelect } from "@/components/EntitySearchSelect";
import { cn } from "@/lib/utils";
import type { BattleElfStateDict, Side, SkillDefinitionOut } from "@/types/api";

export type PlannedActionKind = "unknown" | "attack_skill" | "defense_skill" | "status_skill" | "switch";
const FOCUS_SKILL_ID = "core_skill_focus_energy";
type ActionChoice = PlannedActionKind | "focus";

export interface PlannedAction {
  kind: PlannedActionKind;
  skillId: string | null;
  skillName: string | null;
  switchElfId: string | null;
  switchElfName: string | null;
  cancelled: boolean;
  cancelReason: string | null;
}

export type PlannedActions = Record<Side, PlannedAction>;
export type DrawerActionMode = "skill" | "damage" | "resource" | "effect" | "supplement" | "switch";

export function createEmptyAction(): PlannedAction {
  return {
    kind: "unknown",
    skillId: null,
    skillName: null,
    switchElfId: null,
    switchElfName: null,
    cancelled: false,
    cancelReason: null,
  };
}

export function createEmptyActions(): PlannedActions {
  return {
    self: createEmptyAction(),
    enemy: createEmptyAction(),
  };
}

function planningElfDisplayName(elf?: BattleElfStateDict | null): string | null {
  if (!elf) return null;
  return elf.effective_form_source === "runtime_form" && elf.effective_elf_id !== elf.elf_id
    ? elf.effective_elf_name ?? elf.effective_elf_id ?? elf.elf_name ?? elf.elf_id
    : elf.elf_name ?? elf.elf_id;
}

export function TurnActionPlanner({
  state,
  plannedActions,
  onChange,
}: {
  state: {
    battle: {
      self_active_elf_id?: string | null;
      enemy_active_elf_id?: string | null;
      turn_number: number;
    };
    elves: BattleElfStateDict[];
  };
  plannedActions: PlannedActions;
  onChange: (actions: PlannedActions) => void;
}) {
  const updateAction = (side: Side, action: PlannedAction) => {
    onChange({ ...plannedActions, [side]: action });
  };

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <CardTitle>本回合行动选择（可跳过）</CardTitle>
          <Badge variant="outline">第 {state.battle.turn_number} 回合</Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          <ActionDraftEditor
            side="self"
            title="我方行动"
            state={state}
            action={plannedActions.self}
            onChange={(action) => updateAction("self", action)}
          />
          <ActionDraftEditor
            side="enemy"
            title="敌方行动"
            state={state}
            action={plannedActions.enemy}
            onChange={(action) => updateAction("enemy", action)}
          />
        </div>
        <div className="rounded-xl border bg-raised/60 p-3 text-xs text-muted-foreground">
          这里可以预选双方本回合行动，也可以完全跳过。真正的伤害、状态、天气、切换和未出手结果，在下面“结算本回合”里按实际发生顺序录入。
        </div>
      </CardContent>
    </Card>
  );
}

function ActionDraftEditor({
  side,
  title,
  state,
  action,
  onChange,
}: {
  side: Side;
  title: string;
  state: {
    battle: {
      self_active_elf_id?: string | null;
      enemy_active_elf_id?: string | null;
    };
    elves: BattleElfStateDict[];
  };
  action: PlannedAction;
  onChange: (action: PlannedAction) => void;
}) {
  const activeElfId = side === "self" ? state.battle.self_active_elf_id : state.battle.enemy_active_elf_id;
  const activeElf = state.elves.find((elf) => elf.side === side && elf.elf_id === activeElfId);
  const switchCandidates = state.elves.filter((elf) => elf.side === side && elf.elf_id !== activeElfId);
  const needsSkill = action.kind === "attack_skill" || action.kind === "defense_skill" || action.kind === "status_skill";

  const updateKind = (kind: PlannedActionKind) => {
    onChange({
      ...createEmptyAction(),
      kind,
    });
  };

  const chooseAction = (choice: ActionChoice) => {
    if (choice === "focus") {
      onChange({
        ...createEmptyAction(),
        kind: "status_skill",
        skillId: FOCUS_SKILL_ID,
        skillName: "聚能",
      });
      return;
    }
    updateKind(choice);
  };

  const updateSkill = (id: string, skill: SkillDefinitionOut) => {
    onChange({
      ...action,
      kind: plannedKindFromSkillCategory(skill.skill_category),
      skillId: id,
      skillName: skill.skill_name,
      cancelled: false,
      cancelReason: null,
    });
  };

  const updateSwitchTarget = (elfId: string) => {
    const elf = switchCandidates.find((item) => item.elf_id === elfId);
    onChange({
      ...action,
      switchElfId: elfId || null,
      switchElfName: elf?.elf_name ?? null,
      cancelled: false,
      cancelReason: null,
    });
  };

  return (
    <div className="space-y-3 rounded-xl border bg-raised/60 p-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="font-semibold">{title}</div>
          <div className="text-xs text-muted-foreground">{planningElfDisplayName(activeElf) ?? activeElfId ?? "未选择上场精灵"}</div>
        </div>
        <Badge variant={action.kind === "unknown" ? "secondary" : "success"}>
          {action.skillId === FOCUS_SKILL_ID ? "聚能" : plannedActionKindName(action.kind)}
        </Badge>
      </div>

      <div>
        <label className="text-sm font-medium">行动类型</label>
        <div className="mt-1.5 grid grid-cols-5 gap-1 rounded-lg border border-border/70 bg-raised/40 p-1">
          {ACTION_KIND_OPTIONS.map((option) => (
            <button
              key={option.value}
              type="button"
              onClick={() => chooseAction(option.value)}
              className={cn(
                "rounded-md px-1 py-1.5 text-[11px] font-medium transition-colors",
                (option.value === "focus" ? action.skillId === FOCUS_SKILL_ID : action.kind === option.value)
                  ? "bg-primary/15 text-primary shadow-glow-sm"
                  : "text-muted-foreground hover:bg-raised hover:text-foreground",
              )}
            >
              {option.label}
            </button>
          ))}
        </div>
      </div>

      {needsSkill ? (
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <label className="text-sm font-medium">计划使用技能</label>
            <span className="text-[11px] text-muted-foreground">选择后只展示预期结果，不会立即写入战斗</span>
          </div>
          {action.skillId === FOCUS_SKILL_ID ? (
            <div className="rounded-lg border border-info/30 bg-info/5 px-3 py-2 text-xs text-info">
              聚能 · 无系别 · 回复 5 点能量 · 消耗本回合行动
            </div>
          ) : (
            <SkillSearchSelect
              label="搜索技能"
              value={action.skillId}
              onChange={updateSkill}
              elfId={activeElf?.effective_elf_id ?? activeElfId}
              resultsMode="focus"
            />
          )}
        </div>
      ) : null}

      {action.kind === "switch" ? (
        <div>
          <label className="text-sm font-medium">计划切换到</label>
          <Select value={action.switchElfId ?? ""} onChange={(event) => updateSwitchTarget(event.target.value)}>
            <option value="">未选择</option>
            {switchCandidates.map((elf) => (
              <option key={elf.elf_id} value={elf.elf_id}>
                {elf.elf_name ?? elf.elf_id}
              </option>
            ))}
          </Select>
        </div>
      ) : null}

      {action.skillId ? <ActionExpectationHint action={action} /> : null}

      {action.cancelled ? (
        <div className="rounded-xl border border-warning/25 bg-warning/10 p-2 text-xs text-warning">
          已标记未执行：{action.cancelReason ?? "未填写原因"}
        </div>
      ) : null}
    </div>
  );
}

export function TurnResolutionPanel({
  plannedActions,
  canEndTurn,
  endingTurn,
  onOpenDrawer,
  onChange,
  onEndTurn,
  onRefresh,
}: {
  plannedActions: PlannedActions;
  canEndTurn: boolean;
  endingTurn: boolean;
  onOpenDrawer: (mode: DrawerActionMode, side?: Side | null) => void;
  onChange: (actions: PlannedActions) => void;
  onEndTurn: () => void;
  onRefresh: () => void;
}) {
  const updateAction = (side: Side, action: PlannedAction) => {
    onChange({ ...plannedActions, [side]: action });
  };

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <CardTitle>结算本回合</CardTitle>
          <Badge variant="secondary">按实际发生顺序录入</Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          <ResolutionActionItem
            side="self"
            title="我方实际结果"
            action={plannedActions.self}
            onOpenDrawer={onOpenDrawer}
            onChange={(action) => updateAction("self", action)}
          />
          <ResolutionActionItem
            side="enemy"
            title="敌方实际结果"
            action={plannedActions.enemy}
            onOpenDrawer={onOpenDrawer}
            onChange={(action) => updateAction("enemy", action)}
          />
        </div>

        <div className="rounded-xl border bg-info/10 p-3 text-xs text-info">
          选择技能后，系统会在录入实际结果时自动带出已适配的伤害、状态和资源变化。这里只需要补充释放、命中、应对和打断等实际事实。
        </div>

        <details className="rounded-xl border bg-raised/40 p-3">
          <summary className="cursor-pointer text-sm font-medium">添加修正或补充事实</summary>
          <div className="mt-3 space-y-2">
            <p className="text-xs text-muted-foreground">
              已适配技能会自动生成结果。只有规则缺失、识别不完整或实战与预期不同的时候，才需要从这里手动修正。
            </p>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <Button variant="outline" onClick={() => onOpenDrawer("supplement", "self")}>打开补充录入</Button>
            </div>
          </div>
        </details>
        <Button variant="ghost" className="w-full" onClick={onRefresh}>刷新当前状态</Button>
        <Button className="w-full" variant="secondary" disabled={!canEndTurn || endingTurn} onClick={onEndTurn}>
          {endingTurn ? "结算中..." : "结束回合并处理回合末效果"}
        </Button>
      </CardContent>
    </Card>
  );
}

function ResolutionActionItem({
  side,
  title,
  action,
  onOpenDrawer,
  onChange,
}: {
  side: Side;
  title: string;
  action: PlannedAction;
  onOpenDrawer: (mode: DrawerActionMode, side?: Side | null) => void;
  onChange: (action: PlannedAction) => void;
}) {
  const cancelled = action.cancelled;
  const markCancelled = (reason: string) => {
    onChange({
      ...action,
      cancelled: true,
      cancelReason: reason,
    });
  };
  const clearCancelled = () => {
    onChange({
      ...action,
      cancelled: false,
      cancelReason: null,
    });
  };

  return (
    <div className="space-y-3 rounded-xl border bg-raised/60 p-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="font-semibold">{title}</div>
          <div className="text-xs text-muted-foreground">{plannedActionSummary(action)}</div>
        </div>
        <Badge variant={cancelled ? "warning" : action.kind === "unknown" ? "secondary" : "outline"}>
          {cancelled ? "未执行" : plannedActionKindName(action.kind)}
        </Badge>
      </div>

      {cancelled ? (
        <div className="space-y-2">
          <div className="rounded-xl border border-warning/25 bg-warning/10 p-2 text-xs text-warning">
            原计划未写入真实技能/伤害事件。原因：{action.cancelReason ?? "--"}
          </div>
          <Button variant="outline" size="sm" onClick={clearCancelled}>恢复为待结算</Button>
        </div>
      ) : (
        <div className="space-y-2">
          {action.kind === "attack_skill" && action.skillName === "万毒鸩羽" ? (
            <Button className="w-full" onClick={() => onOpenDrawer("skill", side)}>
              录入万毒鸩羽 · 仅结算中毒与印记
            </Button>
          ) : action.kind === "attack_skill" ? (
            <>
              <Button className="w-full" onClick={() => onOpenDrawer("damage", side)}>
                录入攻击行动
              </Button>
              <Button variant="outline" className="w-full" onClick={() => onOpenDrawer("switch", side === "self" ? "enemy" : "self")}>
                目标被击败 · 记录换宠
              </Button>
              <details className="rounded-lg border bg-background/40 p-2">
                <summary className="cursor-pointer text-xs text-muted-foreground">查看自动结算与补充事实</summary>
                <AutomaticResultHint action={action} />
                <Button className="mt-2 w-full" variant="outline" onClick={() => onOpenDrawer("supplement", side)}>
                  添加修正或补充事实
                </Button>
              </details>
            </>
          ) : null}

          {action.kind === "defense_skill" ? (
            <>
              <Button className="w-full" onClick={() => onOpenDrawer("skill", side)}>
                记录防御 / 应对已发动
              </Button>
              <AutomaticResultHint action={action} />
            </>
          ) : null}

          {action.kind === "status_skill" ? (
            <>
              <Button className="w-full" onClick={() => onOpenDrawer("skill", side)}>
                {action.skillId === FOCUS_SKILL_ID ? "确认聚能已使用" : "录入状态行动"}
              </Button>
              {action.skillId !== FOCUS_SKILL_ID ? <details className="rounded-lg border bg-background/40 p-2">
                <summary className="cursor-pointer text-xs text-muted-foreground">查看自动结算与补充事实</summary>
                <AutomaticResultHint action={action} />
                <Button className="mt-2 w-full" variant="outline" onClick={() => onOpenDrawer("supplement", side)}>
                  添加修正或补充事实
                </Button>
              </details> : null}
            </>
          ) : null}

          {action.kind === "switch" ? (
            <Button className="w-full" onClick={() => onOpenDrawer("switch", side)}>
              记录切换已发生
            </Button>
          ) : null}

          {action.kind === "unknown" ? (
            <div className="space-y-2 rounded-xl border bg-raised/60 p-3">
              <p className="text-xs text-muted-foreground">
                行动前未知时可以先不录。看到游戏里的技能名称或伤害后，直接从这里补录，不必回到行动选择区重填。
              </p>
              <div className="grid grid-cols-2 gap-2">
                <Button variant="outline" size="sm" onClick={() => onOpenDrawer("skill", side)}>
                  记录实际技能
                </Button>
                <Button variant="outline" size="sm" onClick={() => onOpenDrawer("damage", side)}>
                  直接记录伤害
                </Button>
              </div>
            </div>
          ) : null}

          {action.kind !== "unknown" ? (
            <div className="grid grid-cols-2 gap-2">
              <Button variant="outline" size="sm" onClick={() => markCancelled("被先手击倒")}>被击倒未出手</Button>
              <Button variant="outline" size="sm" onClick={() => markCancelled("目标变化或行动未发生")}>目标变化 / 未发生</Button>
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}

function ActionExpectationHint({ action }: { action: PlannedAction }) {
  if (action.skillId === FOCUS_SKILL_ID) {
    return (
      <div className="rounded-lg border border-info/20 bg-info/10 p-2 text-xs text-info">
        预期结果 · 本回合消耗行动，完整释放后回复 5 点能量。
      </div>
    );
  }
  if (action.skillName === "万毒鸩羽") {
    return <p className="text-xs text-muted-foreground">先录入对方防御，再按减伤后的威力结算中毒与印记，无需填写伤害。</p>;
  }
  if (action.kind === "attack_skill") {
    return (
      <div className="rounded-lg border border-border/70 bg-background/50 p-2 text-xs text-muted-foreground">
        预期结果 · 录入完整释放后，系统自动处理伤害和技能附带状态。
      </div>
    );
  }
  if (action.kind === "defense_skill") {
    return (
      <div className="rounded-lg border border-border/70 bg-background/50 p-2 text-xs text-muted-foreground">
        预期结果 · 录入技能事件后，可继续补充实际应对和减伤结果。
      </div>
    );
  }
  if (action.kind === "status_skill") {
    return (
      <div className="rounded-lg border border-border/70 bg-background/50 p-2 text-xs text-muted-foreground">
        预期结果 · 录入完整释放后，系统自动处理技能附带的状态、治疗或能量变化。
      </div>
    );
  }
  return null;
}

function AutomaticResultHint({ action }: { action: PlannedAction }) {
  if (action.skillId === FOCUS_SKILL_ID) {
    return (
      <div className="mt-2 rounded-lg border border-info/20 bg-info/10 p-2 text-xs text-info">
        聚能完整释放后自动回复 5 点能量，按普通能量上限处理。它不造成伤害，也不占用携带技能槽。
      </div>
    );
  }
  if (action.kind === "attack_skill") {
    return (
      <div className="mt-2 rounded-lg border border-border/70 bg-raised/60 p-2 text-xs text-muted-foreground">
        完整释放后，系统会按技能规则自动处理附带状态、奉献、吸血和能量变化。命中段或免疫结果需要在攻击录入中确认。
      </div>
    );
  }
  if (action.kind === "defense_skill") {
    return (
      <div className="mt-2 rounded-lg border border-border/70 bg-raised/60 p-2 text-xs text-muted-foreground">
        记录技能事件后，系统会等待实际受击结果补充应对效果和减伤结果。
      </div>
    );
  }
  return (
    <div className="mt-2 rounded-lg border border-border/70 bg-raised/60 p-2 text-xs text-muted-foreground">
      完整释放后，系统会按当前技能规则自动处理状态、治疗和能量变化。随机或未适配分支会标记为待确认。
    </div>
  );
}

function plannedActionKindName(kind: PlannedActionKind) {
  if (kind === "attack_skill") return "攻击";
  if (kind === "defense_skill") return "防御";
  if (kind === "status_skill") return "状态";
  if (kind === "switch") return "切换";
  return "未知";
}

const ACTION_KIND_OPTIONS: { value: ActionChoice; label: string }[] = [
  { value: "focus", label: "聚能" },
  { value: "status_skill", label: "状态技能" },
  { value: "attack_skill", label: "攻击技能" },
  { value: "defense_skill", label: "防御技能" },
  { value: "switch", label: "切换" },
];

export function plannedKindFromSkillCategory(category?: string | null): PlannedActionKind {
  if (category === "physical" || category === "magic") return "attack_skill";
  if (category === "defense") return "defense_skill";
  return "status_skill";
}

function plannedActionSummary(action: PlannedAction) {
  if (action.skillId === FOCUS_SKILL_ID) return "聚能 · 回复 5 点能量";
  if (action.kind === "switch") return action.switchElfName ?? action.switchElfId ?? "计划切换，目标未选";
  if (action.kind === "attack_skill" || action.kind === "defense_skill" || action.kind === "status_skill") {
    return action.skillName ?? action.skillId ?? "计划使用技能，技能未选";
  }
  return "暂未记录行动意图";
}
