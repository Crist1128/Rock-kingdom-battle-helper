import { useState } from "react";
import { ChevronDown, ChevronRight, CloudSun, Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { effectRuleHint } from "@/lib/effectLayerSummary";
import { cn, safeJsonParse, sideName } from "@/lib/utils";
import type {
  BattleEffectInstanceDict, BattleElfStateDict, BattleOut, EffectDefinitionOut, Side,
} from "@/types/api";
import { useBattleEffects } from "./useBattleEffects";

type Group = "属性" | "异常" | "其他" | "队伍" | "天气";

function groupOf(def: EffectDefinitionOut): Group | null {
  if (def.owner_scope === "field" && def.category === "weather") return "天气";
  if (def.owner_scope === "side") return "队伍";
  if (def.owner_scope !== "elf") return null;
  if (def.category === "stat_modifier" || def.category === "skill_modifier" || def.category === "combo_modifier") return "属性";
  if (def.category === "abnormal" || def.category === "mark") return "异常";
  return "其他";
}

function shortName(def: EffectDefinitionOut) {
  return def.category === "stat_modifier"
    ? def.effect_name.replace(/增加$/, "↑").replace(/降低$/, "↓")
    : def.effect_name;
}

const statOrder = ["物攻", "魔攻", "物防", "魔防", "速度", "双攻", "双防"];
function statPosition(def: EffectDefinitionOut) {
  if (def.category !== "stat_modifier") return 100;
  const name = shortName(def);
  const position = statOrder.findIndex((stat) => name.startsWith(stat));
  return (position < 0 ? statOrder.length : position) * 2 + Number(name.endsWith("↓"));
}

export function BattleEffectBar({ battle, elf, effects, disabled }: {
  battle: BattleOut;
  elf?: BattleElfStateDict;
  effects: BattleEffectInstanceDict[];
  disabled: boolean;
}) {
  const { definitions, applyMutation, removeMutation, clearLayersMutation } =
    useBattleEffects(battle.battle_id, battle.turn_number);
  const [group, setGroup] = useState<Group | null>(null);
  const [selectedId, setSelectedId] = useState("");
  const [amount, setAmount] = useState("1");
  const [source, setSource] = useState<Side | "">("");
  const [showMoreModifiers, setShowMoreModifiers] = useState(false);
  const defs = definitions.data ?? [];
  const visible = effects.filter((item) => item.is_active !== false && (elf
    ? item.owner_side === elf.side && (item.owner_scope === "side" ||
      (item.owner_scope === "elf" && item.owner_elf_id === elf.elf_id))
    : item.owner_scope === "field" && item.category === "weather" && (item.field_id ?? "main") === "main"));
  const choices = defs.filter((def) => groupOf(def) === group);
  if (group === "属性") choices.sort((a, b) => statPosition(a) - statPosition(b));
  const statChoices = choices.filter((def) => def.category === "stat_modifier");
  const skillChoices = choices.filter((def) => def.category !== "stat_modifier");
  const primarySkillChoices = skillChoices.filter(isPrimarySkillModifier);
  const secondarySkillChoices = skillChoices.filter((def) => !isPrimarySkillModifier(def));
  const selected = defs.find((item) => item.effect_id === selectedId);
  const current = visible.find((item) => item.effect_id === selectedId);
  const additive = selected?.stack_rule === "add_layers" || selected?.stack_rule === "add";
  const refresh = current && (selected?.stack_rule === "refresh" || selected?.max_layers === 1);
  const layers = Number(amount);
  const valid = Number.isSafeInteger(layers) && layers > 0;
  const next = layers + (additive ? current?.layers ?? 0 : 0);
  const error = applyMutation.error ?? removeMutation.error ?? clearLayersMutation.error;
  const close = () => setGroup(null);
  function open(nextGroup: Group, def?: EffectDefinitionOut) {
    setGroup(nextGroup);
    setSelectedId(def?.effect_id ?? "");
    setAmount(String(def?.default_layers ?? 1));
    setSource("");
    applyMutation.reset();
    removeMutation.reset();
    clearLayersMutation.reset();
  }

  return (
    <div className="space-y-1 text-xs" role="group" aria-label={elf ? sideName(elf.side) + "常驻状态" : "战场天气"}>
      <div className="flex flex-wrap items-center gap-1">
        {!elf && <span className="inline-flex items-center gap-1 text-muted-foreground"><CloudSun size={14} />天气{!visible.length && " · 无"}</span>}
        {visible.map((item) => {
          const def = defs.find((d) => d.effect_id === item.effect_id);
          const hint = def && effectRuleHint(def, defs);
          const itemGroup = def && groupOf(def);
          return (
            <button type="button" key={item.instance_id} title={hint} disabled={disabled || !itemGroup}
              onClick={() => itemGroup && open(itemGroup, def)}
              className={cn("rounded-md border bg-background/70 px-1.5 py-1 font-medium hover:border-primary",
                def?.polarity === "positive" && "border-success/30 text-success",
                def?.polarity === "negative" && "border-enemy/30 text-enemy",
                item.owner_scope === "side" && "border-info/40 text-info")}>
              {item.owner_scope === "side" && "队 · "}{def ? shortName(def) : item.effect_id}
              {elf && def?.max_layers !== 1 && " " + (item.layers ?? 1) + "层"}
              {item.remaining_turns != null && " · 余" + item.remaining_turns + "回合"}
              {item.remaining_uses != null && " · 余" + item.remaining_uses + "次"}
              {!elf && hint && " · " + hint}
            </button>
          );
        })}
        {definitions.isError ? (
          <button type="button" className="text-warning" onClick={() => definitions.refetch()}>加载状态失败，重试</button>
        ) : (
          <>
            <Button type="button" size="sm" variant="outline" className="h-6 gap-0.5 px-1.5"
              disabled={disabled || definitions.isPending} onClick={() => open(elf ? "属性" : "天气")}>
              <Plus size={12} />{elf ? "状态" : visible.length ? "切换天气" : "设置天气"}
            </Button>
            {elf && <Button type="button" size="sm" variant="ghost" className="h-6 gap-0.5 px-1.5"
              disabled={disabled || definitions.isPending} onClick={() => open("队伍")}><Plus size={12} />队伍印记</Button>}
          </>
        )}
      </div>
      {group && (
        <fieldset disabled={disabled} className="min-w-0 space-y-2 rounded-lg border bg-background/80 p-2"
          onKeyDown={(e) => { if (e.key === "Escape") close(); }}>
          <div className="flex flex-wrap items-center gap-1">
            {elf ? (["属性", "异常", "其他", "队伍"] as const).map((name) => (
              <Button key={name} type="button" size="sm" className="h-6 px-1.5"
                variant={group === name ? "secondary" : "ghost"} aria-pressed={group === name}
                onClick={() => open(name)}>{name}</Button>
            )) : <span>全场天气</span>}
            <Button type="button" variant="ghost" size="sm" className="ml-auto h-6 px-1" aria-label="关闭状态编辑" onClick={close}><X size={14} /></Button>
          </div>
          {group === "属性" ? (
            <div className="space-y-2">
              <div>
                <div className="mb-1 text-[11px] font-semibold text-muted-foreground">面板阶段</div>
                <div className="grid grid-cols-4 gap-1">
                  {statChoices.map((def) => <EffectChoice key={def.effect_id} def={def} selectedId={selectedId} onSelect={() => open(group, def)} />)}
                </div>
              </div>
              {skillChoices.length > 0 && <div>
                <div className="mb-1 text-[11px] font-semibold text-muted-foreground">技能与连击</div>
                <div className="grid grid-cols-2 gap-1 sm:grid-cols-3">
                  {primarySkillChoices.map((def) => <EffectChoice key={def.effect_id} def={def} selectedId={selectedId} onSelect={() => open(group, def)} />)}
                </div>
                {secondarySkillChoices.length > 0 && <div className="mt-1">
                  <Button type="button" variant="ghost" size="sm" className="h-6 gap-1 px-1 text-[11px] text-muted-foreground"
                    aria-expanded={showMoreModifiers} onClick={() => setShowMoreModifiers((shown) => !shown)}>
                    {showMoreModifiers ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                    更多修正（能耗等）
                  </Button>
                  {showMoreModifiers && <div className="mt-1 grid grid-cols-2 gap-1 sm:grid-cols-3">
                    {secondarySkillChoices.map((def) => <EffectChoice key={def.effect_id} def={def} selectedId={selectedId} onSelect={() => open(group, def)} />)}
                  </div>}
                </div>}
              </div>}
            </div>
          ) : (
            <div className="flex flex-wrap gap-1">
              {choices.map((def) => <EffectChoice key={def.effect_id} def={def} selectedId={selectedId} onSelect={() => open(group, def)} />)}
            </div>
          )}
          {selected && (
            <>
              <div className="text-muted-foreground">
                <strong className="text-foreground">{group === "队伍" ? "全队 · " : ""}{selected.effect_name}</strong>
                {current && " · 当前 " + current.layers + " 层"}
                <div>{effectRuleHint(selected, defs)}</div>
              </div>
              {!refresh && selected.max_layers !== 1 && (
                <div className="flex flex-wrap items-center gap-1">
                  {additive && current ? "变动层数" : "层数"}
                  {[1, 2, 3].map((n) => <Button type="button" key={n} size="sm" className="h-7 px-2"
                    variant={layers === n ? "secondary" : "outline"} onClick={() => setAmount(String(n))}>{n}</Button>)}
                  <Input type="number" aria-label="层数" className="h-7 w-16 px-1 text-xs" min={1}
                    value={amount} onChange={(e) => setAmount(e.target.value)} />
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1">
                <Select aria-label="施加来源" className="h-7 w-auto px-1 py-0 text-xs" value={source}
                  onChange={(e) => setSource(e.target.value as Side | "")}>
                  <option value="">来源未指定</option>
                  {(["self", "enemy"] as const).map((side) => <option key={side} value={side}>{sideName(side)}施加</option>)}
                </Select>
                <Button type="button" size="sm" className="h-7 px-2"
                  disabled={!valid || (!refresh && next > (selected.max_layers ?? Infinity))}
                  onClick={() => applyMutation.mutate({
                    battle_id: battle.battle_id, turn_number: battle.turn_number,
                    effect_id: selected.effect_id, owner_scope: selected.owner_scope,
                    owner_side: elf?.side, owner_elf_id: selected.owner_scope === "elf" ? elf?.elf_id : undefined,
                    field_id: elf ? undefined : "main", layers,
                    source_side: source || undefined,
                    source_elf_id: source === "self" ? battle.self_active_elf_id : source === "enemy" ? battle.enemy_active_elf_id : undefined,
                  }, { onSuccess: close })}>
                  {refresh ? "刷新" : current && additive ? "加至 " + (valid ? next : "—") + " 层" : current ? "设置" : "施加"}
                </Button>
                {current && additive && (current.layers ?? 1) > 1 && (
                  <Button type="button" size="sm" className="h-7 px-2" variant="outline"
                    disabled={!valid || layers >= (current.layers ?? 1)}
                    onClick={() => clearLayersMutation.mutate({ effect: current, layers }, { onSuccess: close })}>
                    消层
                  </Button>
                )}
                {current && <Button type="button" size="sm" className="h-7 px-2" variant="destructive"
                  onClick={() => removeMutation.mutate(current.instance_id, { onSuccess: close })}>移除</Button>}
              </div>
              {error && <div role="alert" className="text-destructive">{error.message}</div>}
            </>
          )}
        </fieldset>
      )}
    </div>
  );
}

function isPrimarySkillModifier(def: EffectDefinitionOut) {
  const rule = safeJsonParse<Record<string, unknown>>(def.skill_modifier_json, {});
  return ["skill_power_add", "skill_power_multiplier", "hit_count_delta", "hit_count_multiplier"].includes(
    String(rule.modifier_type ?? ""),
  ) || typeof rule.power_add_per_layer === "number"
    || typeof rule.power_multiplier_add_per_layer === "number"
    || typeof rule.power_multiplier === "number"
    || typeof rule.hit_count_delta_per_layer === "number"
    || typeof rule.hit_count_multiplier_add_per_layer === "number";
}

function EffectChoice({ def, selectedId, onSelect }: {
  def: EffectDefinitionOut;
  selectedId: string;
  onSelect: () => void;
}) {
  return (
    <Button
      type="button"
      size="sm"
      className={cn(
        "h-auto min-h-7 justify-start px-2 py-1 text-left text-xs leading-tight",
        selectedId !== def.effect_id && def.polarity === "positive" && "text-success",
        selectedId !== def.effect_id && def.polarity === "negative" && "text-enemy",
      )}
      variant={selectedId === def.effect_id ? "default" : "outline"}
      aria-pressed={selectedId === def.effect_id}
      onClick={onSelect}
    >
      {shortName(def)}
    </Button>
  );
}
