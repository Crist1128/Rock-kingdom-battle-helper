import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EnergyPips } from "@/components/EnergyPips";
import type { BattleElfStateDict, BattleSkillSlotDict, SkillDamageTargetPreview } from "@/types/api";
import { damageDisplay } from "./damageDisplay";
import { SkillDamagePreview } from "./SkillDamagePreview";

const active: SkillDamageTargetPreview = {
  side: "enemy", elf_id: "enemy1", elf_name: "场上精灵", is_active_target: true,
  status: "calculated", single_damage: 20, hit_count: 3, total_damage: 60, damage_percent: 30,
};
const bench: SkillDamageTargetPreview = {
  side: "enemy", elf_id: "enemy2", elf_name: "场下精灵",
  status: "calculated", single_use_total_damage: 45, effective_use_count: 2,
  effective_total_damage: 90, effective_total_damage_percent: 50,
};
const slot: BattleSkillSlotDict = {
  slot_id: "slot1", battle_id: "battle", side: "self", elf_id: "self1", slot_index: 0, skill_id: "skill1", skill_name: "三连击",
  damage_preview: { status: "resolved", current_target: active, targets: [active, bench] },
};

afterEach(cleanup);

describe("工作台伤害预览", () => {
  const enemy: BattleElfStateDict = {
    battle_id: "battle", side: "enemy", elf_id: active.elf_id, elf_name: active.elf_name,
    current_hp_percent: 30,
  };
  const reserve = { ...enemy, elf_id: bench.elf_id, elf_name: bench.elf_name, current_hp_percent: 55 };

  function card(refreshing = false, skill = slot, onSelect = vi.fn()) {
    const bench = [
      { ...reserve, elf_id: "missing", elf_name: "未知精灵" },
      { ...reserve, effective_elf_id: "form", effective_elf_name: "变化形态", current_hp_percent: 50 },
      { ...reserve, elf_id: "defeated", elf_name: "退场精灵", is_defeated: true },
    ];
    return <SkillDamagePreview slot={skill} view={{ defender: enemy, bench, refreshing, onSelect }}>
      技能描述
    </SkillDamagePreview>;
  }

  it("按整次行动的总伤害判断，恰好等于剩余血量也提示", () => {
    expect(damageDisplay(active, { current_hp_value: 60 }).knockout).toBe("estimated");
    expect(damageDisplay(active, { current_hp_value: 61 }).knockout).toBe("short");
    expect(damageDisplay(bench, { current_hp_value: 90 }).knockout).toBe("estimated");
    expect(damageDisplay({ ...bench, effective_total_damage: null, effective_total_damage_percent: null },
      { current_hp_value: 40 }).knockout).toBe("unknown");
    expect(damageDisplay(active, enemy).knockout).toBe("estimated");
  });

  it("倒下、血量不明、估算冲突或存在未知因素时不提示理论斩杀", () => {
    expect(damageDisplay(active, { current_hp_value: 0 }).knockout).toBe("defeated");
    expect(damageDisplay(active, { is_defeated: true }).knockout).toBe("defeated");
    expect(damageDisplay(active).knockout).toBe("unknown");
    expect(damageDisplay(active, { current_hp_value: 61, current_hp_percent: 20 }).knockout).toBe("unknown");
    expect(damageDisplay({ ...active, unknown_factors: ["天气"] }, enemy).knockout).toBe("uncertain");
    expect(damageDisplay({ ...active, status: "formula_unavailable" }, enemy).knockout).toBe("unknown");
  });

  it("按总伤害与最大生命比较，避免显示百分比四舍五入造成误判", () => {
    expect(damageDisplay({ ...active, total_damage: 10000, defender_max_hp: 30001, damage_percent: 33.33 },
      { current_hp_percent: 33.333 }).knockout).toBe("short");
  });

  it("技能卡突出当前伤害，明细和行动选择互不干扰", () => {
    const onSelect = vi.fn();
    render(<SkillDamagePreview slot={slot} view={{ defender: enemy, refreshing: false, onSelect }}>
      技能描述
    </SkillDamagePreview>);
    expect(screen.getByText("理论斩杀")).toBeTruthy();
    expect(screen.getByText("30%")).toBeTruthy();
    expect(screen.getByText("60 HP")).toBeTruthy();
    expect(screen.queryByText("场下精灵")).toBeNull();
    expect(screen.queryByText("技能描述")).toBeNull();
    const info = screen.getByRole("button", { name: "技能信息" });
    fireEvent.click(info);
    expect(screen.getByText(/单段 20 × 3 段/)).toBeTruthy();
    expect(screen.getByText("技能描述")).toBeTruthy();
    fireEvent.click(info);
    expect(screen.queryByText("技能描述")).toBeNull();
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("三连击"));
    expect(onSelect).toHaveBeenCalledWith(slot);
  });

  it("仅在存在特性费用修正时展示来源与变化", () => {
    render(card(false, {
      ...slot,
      effective_energy_cost: 4,
      trait_energy_cost_modifier: {
        energy_cost_delta: 1,
        items: [{ source: "冰封", scope: "opponent_all_skills", energy_cost_delta: 1 }],
      },
    }));
    expect(screen.getByLabelText("特性能耗修正").textContent).toContain("冰封 +1 能耗");
  });

  it("奉献区分未确认和已生效，固定连击覆盖增段，刷新时隐藏旧加成", () => {
    const { rerender } = render(card(false, { ...slot, dedication_bonus: null }));
    expect(screen.getByLabelText("队伍奉献").textContent).toContain("奉献未确认");
    const boosted = { ...slot, dedication_bonus: {
      power_add: 140, hit_count_delta: 7, energy_cost_delta: -2, poison_layers: 2, lifesteal_percent: 10,
    } };
    rerender(card(false, boosted));
    expect(screen.getByLabelText("队伍奉献").textContent).toBe(
      "奉献 · 威力 +140 · 连击 +7 · 能耗 -2 · 整招结束中毒 +2 层 · 每段吸血 10%",
    );
    rerender(card(false, { ...boosted, trait_fixed_hit_count: {
      status: "resolved", hit_count: 1, items: [],
    } }));
    expect(screen.getByLabelText("队伍奉献").textContent).toContain("增段被固定连击覆盖");
    rerender(card(true, boosted));
    expect(screen.queryByLabelText("队伍奉献")).toBeNull();
  });

  it("区分踏雷逐招待确认和雷暴按种继承，展示实际增量及来源", () => {
    const bonus = {
      status: "resolved" as const, unique_effect_count: 1, thunder_effect_keys: ["pulse"],
      power_add: 10, energy_cost_delta: 1, use_count_delta: 1,
      effects: [{ effect_key: "pulse", label: "双联脉冲" }],
      step: { mode: "manual" as const, entry_id: "entry", pending: true, effect_keys: [] },
    };
    render(card(false, { ...slot, power_preview: { burst_inheritance: bonus } }));
    expect(screen.getByLabelText("迸发继承").textContent).toBe(
      "雷暴 1 种 · 踏雷待确认 · 威力 +10 · 能耗 +1 · 使用次数 +1",
    );
    fireEvent.click(screen.getByLabelText("技能信息"));
    expect(screen.getByText("继承来源 · 双联脉冲")).toBeTruthy();
  });

  it("明确展示过滤特性固定连击，冲突时提示伤害段数待确认", () => {
    const { rerender } = render(card(false, {
      ...slot,
      trait_fixed_hit_count: {
        status: "resolved", hit_count: 2,
        items: [{ source: "无差别过滤", hit_count: 2 }],
      },
    }));
    expect(screen.getByLabelText("特性固定连击数").textContent).toContain("固定连击 2 段");
    expect(screen.getByLabelText("特性固定连击数").textContent).toContain("无差别过滤");
    rerender(card(false, {
      ...slot,
      trait_fixed_hit_count: {
        status: "conflict", hit_count: null,
        items: [
          { source: "无差别过滤", hit_count: 2 },
          { source: "强制过滤", hit_count: 1 },
        ],
      },
    }));
    expect(screen.getByRole("status").textContent).toContain("固定连击特性冲突");
  });

  it("特性加成只在展开明细时出现", () => {
    render(card(false, { ...slot, trait_hit_delta: 2 }));
    expect(screen.queryByText(/特性加成/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "技能信息" }));
    expect(screen.getByText("特性加成 · 连击 +2")).toBeTruthy();
  });

  it.each([
    ["carried", null, "50"],
    ["recommended_virtual", null, "50"],
    ["recommended_virtual", 80, "80"],
    ["carried", 0, "0"],
  ] as const)("独立调威力入口 %s 覆盖值 %s，重开时填入 %s", (kind, power, expected) => {
    const onSelect = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient()}>
        {card(false, {
          ...slot, side: kind === "carried" ? "self" : "enemy", slot_kind: kind,
          current_power: power, static_base_power: 50,
        }, onSelect)}
      </QueryClientProvider>,
    );
    const toggle = screen.getByRole("button", { name: "调整技能威力" });
    expect(screen.queryByRole("spinbutton")).toBeNull();
    fireEvent.click(toggle);
    const input = () => screen.getByRole<HTMLInputElement>("spinbutton", { name: "技能威力" });
    expect(input().value).toBe(expected);
    expect(screen.queryByText("技能描述")).toBeNull();
    fireEvent.change(input(), { target: { value: "90" } });
    fireEvent.click(screen.getByRole("button", { name: "技能信息" }));
    expect(screen.queryByRole("spinbutton")).toBeNull();
    fireEvent.click(toggle);
    expect(input().value).toBe(expected);
    fireEvent.keyDown(input(), { key: "Escape" });
    expect(screen.queryByRole("spinbutton")).toBeNull();
    expect(document.activeElement).toBe(toggle);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("敌方热门攻击可预填行动，查看场下伤害或明细不触发选择", () => {
    const onSelect = vi.fn();
    const attack = {
      ...slot, side: "enemy" as const, slot_kind: "recommended_virtual",
      skill_category: "physical", recommendation_rank: 2,
    };
    const { rerender } = render(card(false, attack, onSelect));
    expect(screen.getByText("#2")).toBeTruthy();
    fireEvent.click(screen.getByText("技能信息"));
    fireEvent.mouseEnter(screen.getByText("场下伤害"));
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.mouseLeave(screen.getByText("场下伤害"));
    fireEvent.click(screen.getByRole("button", { name: "填入敌方本回合攻击 · 三连击" }));
    expect(onSelect).toHaveBeenCalledWith(attack);
    rerender(<SkillDamagePreview slot={attack} view={{
      refreshing: false, onSelect, selectedSkillId: attack.skill_id, canAct: false,
    }}>技能描述</SkillDamagePreview>);
    expect(screen.getByText("已选")).toBeTruthy();
    fireEvent.click(screen.getByText("三连击"));
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it("悬停才展示场下，按原始 ID 对应形态，查看伤害不选择技能", async () => {
    const onSelect = vi.fn();
    render(card(false, slot, onSelect));
    const trigger = screen.getByRole("button", { name: "场下伤害" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.mouseEnter(trigger);
    const popup = await screen.findByRole("tooltip");
    const rows = within(popup).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0].textContent).toContain("暂无可用伤害");
    expect(rows[1].textContent).toContain("变化形态");
    expect(within(rows[1]).getByText("50%")).toBeTruthy();
    expect(within(rows[1]).getByText("90 HP")).toBeTruthy();
    expect(within(rows[1]).getByText("理论斩杀")).toBeTruthy();
    expect(rows[2].textContent).toContain("已倒下");
    fireEvent.mouseLeave(trigger, { relatedTarget: popup });
    expect(screen.getByRole("tooltip")).toBeTruthy();
    fireEvent.mouseLeave(popup);
    await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("聚焦或点按均能查看，重算不残留威胁或伤害，Esc 和外部点击可关闭", () => {
    const incoming = { ...slot, side: "enemy" as const };
    const { rerender } = render(card(false, incoming));
    const trigger = screen.getByRole("button", { name: "场下伤害" });
    act(() => trigger.focus());
    const popup = within(screen.getByRole("tooltip"));
    expect(popup.getByText("斩杀威胁")).toBeTruthy();
    rerender(card(true, incoming));
    expect(popup.queryByText("90 HP")).toBeNull();
    expect(popup.queryByText("斩杀威胁")).toBeNull();
    rerender(card(false, { ...incoming, damage_preview: { status: "resolved", targets: [
      { ...bench, unknown_factors: ["天气"] },
    ] } }));
    expect(popup.getByText("可能斩杀")).toBeTruthy();
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(trigger);
    expect(screen.getByRole("tooltip")).toBeTruthy();
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("当前面板缺失时仍可查看场下伤害，非攻击技能不显示入口", () => {
    const missing = { ...active, status: "formula_unavailable", missing_parts: ["防御面板"] };
    const { rerender } = render(card(false, { ...slot, damage_preview: { status: "resolved", targets: [bench, missing] } }));
    expect(screen.getAllByText("缺 防御面板").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByText("场下伤害"));
    expect(screen.getByText("90 HP")).toBeTruthy();
    rerender(card(false, { ...slot, damage_preview: { status: "not_attack_skill" } }));
    expect(screen.queryByText("场下伤害")).toBeNull();
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("能量到 99 时图形数量固定", () => {
    const { container, rerender } = render(<EnergyPips value={1} />);
    const count = container.querySelectorAll("span").length;
    rerender(<EnergyPips value={99} />);
    expect(screen.getByText("99/99")).toBeTruthy();
    expect(container.querySelectorAll("span")).toHaveLength(count);
  });
});


it("四槽信息不足时展示缺失原因且不误报斩杀", () => {
  const target: SkillDamageTargetPreview = {
    side: "enemy", elf_id: "e", status: "formula_unavailable",
    missing_parts: ["skill_formation"], unknown_factors: ["目标四槽单次费用未确认"],
  };
  const result = damageDisplay(target, { current_hp_value: 1 });
  expect(result.reason).toBe("目标四槽单次费用未确认");
  expect(result.total).toBeNull();
  expect(result.knockout).toBe("unknown");
});
