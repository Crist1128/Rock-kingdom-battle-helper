import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { SkillSearchSelect } from "@/components/EntitySearchSelect";
import { cn } from "@/lib/utils";
import type { BattleElfStateDict, Side, SkillDefinitionOut } from "@/types/api";

export type PlannedActionKind = "unknown" | "attack_skill" | "defense_skill" | "status_skill" | "switch";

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
export type DrawerActionMode = "skill" | "damage" | "resource" | "effect" | "switch";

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
          <CardTitle>本回合行动选择</CardTitle>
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
          这里先记录双方本回合选择了什么，不会立刻写入后端事件。真正的伤害、状态、天气、切换和未出手结果，在下面“结算本回合”里按实际发生顺序录入。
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

  const updateSkill = (id: string, skill: SkillDefinitionOut) => {
    onChange({
      ...action,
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
        <Badge variant={action.kind === "unknown" ? "secondary" : "success"}>{plannedActionKindName(action.kind)}</Badge>
      </div>

      <div>
        <label className="text-sm font-medium">行动类型</label>
        <div className="mt-1.5 grid grid-cols-5 gap-1 rounded-lg border border-border/70 bg-raised/40 p-1">
          {ACTION_KIND_OPTIONS.map((option) => (
            <button
              key={option.value}
              type="button"
              onClick={() => updateKind(option.value)}
              className={cn(
                "rounded-md px-1 py-1.5 text-[11px] font-medium transition-colors",
                action.kind === option.value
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
        <SkillSearchSelect
          label="计划使用技能"
          value={action.skillId}
          onChange={updateSkill}
          elfId={activeElf?.effective_elf_id ?? activeElfId}
          resultsMode="focus"
        />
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
          如果一方先手击杀、切换导致攻击没发生，先把对应行动标记为“未执行”，不要录入伤害。防御技能先按技能事件录入；之后另一方攻击伤害会继续使用后端自动继承的防御上下文。
        </div>

        <div className="grid grid-cols-2 gap-2 xl:grid-cols-4">
          <Button variant="outline" onClick={() => onOpenDrawer("resource", "self")}>治疗 / 能量</Button>
          <Button variant="outline" onClick={() => onOpenDrawer("effect", "self")}>我方状态</Button>
          <Button variant="outline" onClick={() => onOpenDrawer("effect", "enemy")}>敌方状态</Button>
          <Button variant="ghost" onClick={onRefresh}>刷新</Button>
        </div>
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
          {action.kind === "attack_skill" ? (
            <>
              <Button className="w-full" onClick={() => onOpenDrawer("damage", side)}>
                录入攻击伤害结果
              </Button>
              <Button className="w-full" variant="outline" onClick={() => onOpenDrawer("effect", side)}>
                补充攻击附带状态 / 天气
              </Button>
            </>
          ) : null}

          {action.kind === "defense_skill" ? (
            <Button className="w-full" onClick={() => onOpenDrawer("skill", side)}>
              记录防御 / 应对已发动
            </Button>
          ) : null}

          {action.kind === "status_skill" ? (
            <>
              <Button className="w-full" onClick={() => onOpenDrawer("skill", side)}>
                记录状态技能已发动
              </Button>
              <Button className="w-full" variant="outline" onClick={() => onOpenDrawer("effect", side)}>
                补充最终状态 / 天气结果
              </Button>
            </>
          ) : null}

          {action.kind === "switch" ? (
            <Button className="w-full" onClick={() => onOpenDrawer("switch", side)}>
              记录切换已发生
            </Button>
          ) : null}

          {action.kind === "unknown" ? (
            <div className="rounded-xl border bg-raised/60 p-3 text-xs text-muted-foreground">
              这方行动未知时可以先不录；等观察到真实结果后，再补充技能、伤害、状态或切换事件。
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

function plannedActionKindName(kind: PlannedActionKind) {
  if (kind === "attack_skill") return "攻击";
  if (kind === "defense_skill") return "防御";
  if (kind === "status_skill") return "状态";
  if (kind === "switch") return "切换";
  return "未知";
}

const ACTION_KIND_OPTIONS: { value: PlannedActionKind; label: string }[] = [
  { value: "unknown", label: "未知" },
  { value: "attack_skill", label: "攻击" },
  { value: "defense_skill", label: "防御" },
  { value: "status_skill", label: "状态" },
  { value: "switch", label: "切换" },
];

export function plannedKindFromSkillCategory(category?: string | null): PlannedActionKind {
  if (category === "physical" || category === "magic") return "attack_skill";
  return "status_skill";
}

function plannedActionSummary(action: PlannedAction) {
  if (action.kind === "switch") return action.switchElfName ?? action.switchElfId ?? "计划切换，目标未选";
  if (action.kind === "attack_skill" || action.kind === "defense_skill" || action.kind === "status_skill") {
    return action.skillName ?? action.skillId ?? "计划使用技能，技能未选";
  }
  return "暂未记录行动意图";
}
