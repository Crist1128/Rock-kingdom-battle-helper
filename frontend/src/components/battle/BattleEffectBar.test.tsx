import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { effectRuleHint } from "@/lib/effectLayerSummary";
import type { BattleEffectInstanceDict, BattleOut, DedicationSubmitOut, EffectDefinitionOut } from "@/types/api";
import { BattleEffectBar } from "./BattleEffectBar";
import { damageBreakdown } from "./damageDisplay";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const battle: BattleOut = {
  battle_id: "match", turn_number: 2, phase: "battle",
  self_active_elf_id: "fire", enemy_active_elf_id: "fire",
};
const elf = { battle_id: "match", side: "self" as const, elf_id: "fire" };
const attack: BattleEffectInstanceDict = {
  battle_id: "match", instance_id: "up", effect_id: "attack", category: "stat_modifier",
  owner_scope: "elf", owner_side: "self", owner_elf_id: "fire", layers: 2,
};
const effects: BattleEffectInstanceDict[] = [
  attack, { ...attack, instance_id: "other", owner_side: "enemy", layers: 8 },
  { ...attack, instance_id: "reserve", owner_elf_id: "other", layers: 9 },
  { ...attack, instance_id: "ended", is_active: false, layers: 7 },
  { ...attack, instance_id: "team", effect_id: "wind", owner_scope: "side", owner_elf_id: null, category: "mark" },
  { ...attack, instance_id: "field", effect_id: "rain", owner_scope: "field", field_id: "main",
    category: "weather", owner_side: null, owner_elf_id: null, layers: 1, remaining_turns: 3 },
];

function setup(field = false) {
  const query = new QueryClient();
  query.setQueryData(["effects", "all"], [
    { effect_id: "attack", owner_scope: "elf", category: "stat_modifier", effect_name: "物攻增加", stack_rule: "add_layers" },
    { effect_id: "wind", owner_scope: "side", category: "mark", effect_name: "风起印记",
      skill_modifier_json: '{"required_condition_flag":"actor_moves_before_target","power_multiplier_add_per_layer":0.2}' },
    { effect_id: "rain", owner_scope: "field", category: "weather", effect_name: "雨天", max_layers: 1,
      skill_modifier_json: '{"modifier_type":"damage_bonus","element_type":"水","value":0.75}' },
    { effect_id: "power", owner_scope: "elf", category: "skill_modifier", effect_name: "技能威力增加",
      skill_modifier_json: '{"modifier_type":"skill_power_add","power_add_per_layer":10}' },
    { effect_id: "double", owner_scope: "elf", category: "skill_modifier", effect_name: "下次攻击威力翻倍",
      skill_modifier_json: '{"modifier_type":"skill_power_multiplier","power_multiplier":2}' },
    { effect_id: "combo", owner_scope: "elf", category: "combo_modifier", effect_name: "连击数增加",
      skill_modifier_json: '{"modifier_type":"hit_count_delta","hit_count_delta_per_layer":1}' },
    { effect_id: "cost", owner_scope: "elf", category: "skill_modifier", effect_name: "能耗减少",
      skill_modifier_json: '{"modifier_type":"energy_cost_delta","energy_cost_delta_per_layer":-1}' },
  ] satisfies Partial<EffectDefinitionOut>[]);
  const invalidate = vi.spyOn(query, "invalidateQueries");
  render(<QueryClientProvider client={query}>
    <BattleEffectBar battle={battle} elf={field ? undefined : elf} effects={effects} disabled={false} />
  </QueryClientProvider>);
  return invalidate;
}

describe("常驻状态栏", () => {
  it("仅本方当前精灵眩晕时提示仍可录入", () => {
    effects.push({ ...attack, instance_id: "stun", effect_id: "effect_stun", layers: 1 });
    try {
      setup();
      expect(screen.getByText(/本回合眩晕，仍可按实战录入行动/)).toBeTruthy();
    } finally {
      effects.pop();
    }
  });

  it("区分额外伤害、资源结算和天气施加的状态", () => {
    const hint = (hook: string, event: Record<string, unknown>, special?: string) =>
      effectRuleHint({
        formula_hooks_json: JSON.stringify([hook]),
        resource_modifier_json: JSON.stringify(event),
        special_rule_id: special,
      } as EffectDefinitionOut, [{ effect_id: "freeze", effect_name: "冻结" } as EffectDefinitionOut]);
    expect(hint("post_attack_trigger_damage", {}, "starfall_damage")).toContain("非幻系攻击后追加幻系伤害");
    expect(hint("end_turn_resource_change", {
      operation: "resource_change", resource_type: "energy", change_type: "gain", value_per_layer: 1,
    })).toBe("回合结束 · 能量每层 +1");
    expect(hint("switch_in_status_damage", {
      percent_of: "target_max_hp", percent_per_layer: 0.06,
    })).toBe("上场时结算 · 每层基础伤害为目标最大生命的 6%");
    expect(hint("end_turn_apply_effect", {
      operation: "apply_effect", target: "both_active_elves", effect_id: "freeze", layers: 2,
    })).toBe("回合结束 · 双方上场精灵获得 2 层冻结");
  });

  it("只显示本方上场精灵及全队的有效状态，提示条件", () => {
    setup();
    expect(screen.getAllByText(/物攻↑/)).toHaveLength(1);
    expect(screen.getByText("物攻↑ 2层")).toBeTruthy();
    expect(screen.getByText("队 · 风起印记 2层").title).toContain("先出手时");
    expect(screen.queryByText(/雨天/)).toBeNull();
  });

  it("只提交新增层数，区分施加来源和目标，重新拉取战斗和时间线", async () => {
    const apply = vi.spyOn(api.effects, "apply").mockResolvedValue({});
    const invalidate = setup();
    fireEvent.click(screen.getByText("物攻↑ 2层"));
    fireEvent.change(screen.getByLabelText("施加来源"), { target: { value: "enemy" } });
    fireEvent.click(screen.getByText("加至 3 层"));
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["battle-state", "match"] }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["timeline", "match"] });
    expect(apply.mock.calls[0][0]).toMatchObject({
      owner_scope: "elf", owner_side: "self", owner_elf_id: "fire", source_side: "enemy", layers: 1,
    });
  });

  it("消层指定状态实例，失败时保留编辑区", async () => {
    const create = vi.spyOn(api.battles, "createEvent").mockRejectedValue(new Error("消层失败"));
    setup();
    fireEvent.click(screen.getByText("物攻↑ 2层"));
    fireEvent.click(screen.getByText("消层"));
    expect((await screen.findByRole("alert")).textContent).toContain("消层失败");
    expect(JSON.parse(create.mock.calls[0][1].payload_json!).manual_effect_operations[0])
      .toMatchObject({ op_type: "clear_effect_layers", selected_effect_instance_layers: [{ instance_id: "up", layers: 1 }] });
  });

  it("天气提示适用技能，只有实际生效时显示伤害倍率", () => {
    setup(true);
    expect(screen.getByText(/雨天 · 余3回合 · 水系伤害固定 \+75%/)).toBeTruthy();
    expect(screen.queryByText(/物攻↑/)).toBeNull();
    const target = { side: "enemy" as const, elf_id: "fire", status: "calculated" };
    expect(damageBreakdown({ ...target, multipliers: { weather: "1" } })).toBe("");
    expect(damageBreakdown({ ...target, multipliers: { weather: "1.75" } })).toContain("天气 ×1.75");
  });

  it("把威力和连击修正归入属性，并按面板/技能分组", () => {
    setup();
    fireEvent.click(screen.getByText("状态"));
    expect(screen.getByText("面板阶段")).toBeTruthy();
    expect(screen.getByText("技能与连击")).toBeTruthy();
    expect(screen.getByText("技能威力增加")).toBeTruthy();
    expect(screen.getByText("下次攻击威力翻倍")).toBeTruthy();
    expect(screen.getByText("连击数增加")).toBeTruthy();
    expect(screen.queryByText("能耗减少")).toBeNull();
    fireEvent.click(screen.getByText("更多修正（能耗等）"));
    expect(screen.getByText("能耗减少")).toBeTruthy();
  });

  it("随机奉献只按用户录入的分配提交，并要求按下确认", async () => {
    const submit = vi.spyOn(api.battles, "submitRandomDedication").mockResolvedValue({
      battle_id: "match", side: "self", counts: [], source: "manual", effect_instance_ids: [],
    } satisfies DedicationSubmitOut);
    setup();
    fireEvent.click(screen.getByText("奉献 手动录入"));
    expect(screen.getByText(/不会根据技能名称或局外数据猜测/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("威力 +20"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("吸血 10%"), { target: { value: "1" } });
    fireEvent.click(screen.getByText("确认并记录"));
    await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
    expect(submit.mock.calls[0]).toMatchObject([
      "match",
      {
        side: "self", expected_layers: 3, confirmed: true, source: "manual",
        allocations: [{ kind: "power", layers: 2 }, { kind: "lifesteal", layers: 1 }],
      },
    ]);
  });
});
