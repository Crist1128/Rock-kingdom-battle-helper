import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EnergyPips } from "@/components/EnergyPips";
import { HealthBar } from "@/components/HealthBar";
import { api } from "@/lib/api";
import { LevelEditor } from "./LevelEditor";
import { EnergyEditor } from "./EnergyEditor";
import { minimumLethalDamage, projectHealth } from "./healthProjection";
import type { BattleElfStateDict, BattleSkillSlotDict, SkillDamageTargetPreview } from "@/types/api";
import { damageDisplay, highlightedAttack } from "./damageDisplay";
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

  it("按当前目标展示四层、单段取整与额外使用，异常和刷新不复用旧结果", () => {
    const target: SkillDamageTargetPreview = {
      ...active, effective_use_count: 2, effective_total_damage: 150, effective_total_damage_percent: 75,
      damage_layers: {
        attack: { stat: "magic_attack", panel: 150, sources: [] },
        defense: { stat: "magic_defense", panel: 150, sources: [{ name: "囤积", value: "0.8" }] },
        power: { base: "60", response: "1", flat: "20", skill: "1", trait: "1.2", effective: "96",
          stab: "1.25", type: "0.5", weather: "1", stage: "0.555555555555", stage_terms: ["1", "1.8"] },
        settlement: { display_power: "33.33333333333", level_factor: "37/41", extra: "1",
          reductions: ["0.15"], reduction_product: "0.85", raw_single: "25.5691",
          single: 25, hits: 3, total: 75, rounding: "floor_per_hit" },
      },
    };
    const skill = { ...slot, damage_preview: { current_target: target, status: "resolved" } };
    const view = render(card(false, skill));
    expect(screen.queryByText("攻击层")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "技能信息" }));
    const detail = screen.getByLabelText("伤害计算明细");
    for (const name of ["攻击层", "防御层", "威力层", "结算层", "魔攻 150", "囤积", "+80%",
      "攻防状态 1 ÷ 1.8 ≈ 0.5556", "单段 25.5691 → 向下取整 25", "25 × 3 段 = 75 HP", "75 × 2 次 = 150 HP"]) {
      expect(within(detail).getByText(name)).toBeTruthy();
    }
    const layers = target.damage_layers!;
    const second = { ...layers, power: { ...layers.power!, effective: "216" },
      settlement: { ...layers.settlement, single: 56, total: 168, raw_single: "56.1" } };
    view.rerender(card(false, { ...slot, damage_preview: { status: "resolved", current_target: {
      ...target, effective_total_damage: 243, damage_by_use: [
        { use_index: 1, damage: 75, layers }, { use_index: 2, damage: 168, layers: second },
      ],
    } } }));
    expect(screen.getByText("75 + 168 = 243 HP")).toBeTruthy();
    expect(screen.getByText("第 2 次 · 威力 216 · 168 HP")).toBeTruthy();
    expect(screen.getAllByLabelText("伤害计算明细")).toHaveLength(2);
    expect(screen.queryByText("75 × 2 次 = 150 HP")).toBeNull();
    view.rerender(card(true, skill));
    expect(screen.queryByText("结算层")).toBeNull();
    view.rerender(card(false, { ...slot, damage_preview: { status: "resolved",
      current_target: { ...target, status: "formula_unavailable", unknown_factors: ["未知系数"] } } }));
    expect(screen.getByText("伤害待确认 · 未知系数")).toBeTruthy();
    expect(screen.queryByText("结算层")).toBeNull();
  });

  it("技能卡按分支显示条件伤害，不覆盖基础预览", () => {
    const target = { ...active, attack_options: [
      { option_id: "option_1", label: "永久成长", damage: 60, percent: 30, requires_response: false, layers: null },
      { option_id: "option_2", label: "威力翻倍", damage: 120, percent: 60, requires_response: true, layers: null },
    ] };
    render(card(false, { ...slot, damage_preview: { current_target: target, status: "resolved" } }));
    expect(screen.getByText("选项 1 · 30%")).toBeTruthy();
    expect(screen.getByText("选项 2 应对成功 · 60%")).toBeTruthy();
  });

  it("技能名旁显示实际单次费用，明细解释囤积的攻防倍率", () => {
    const target = {
      ...active, multipliers: { type: 2, stab: "1.25", stat_stage: "0.555555555" },
      stat_modifiers: [{ effect_name: "囤积", role: "defender", stat: "magic_defense", value: "0.8" }],
    };
    const view = render(card(false, { ...slot, base_energy_cost: 3, effective_energy_cost: 0,
      damage_preview: { current_target: target, status: "resolved" } }));
    expect(screen.getByText("0 费")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "技能信息" }));
    expect(screen.getByText(/克制 ×2 · 本系 ×1.25 · 攻防状态 ×0.5556（守方「囤积」魔防 \+80%）/)).toBeTruthy();
    view.rerender(card(false, { ...slot, base_energy_cost: 3, effective_energy_cost: null }));
    expect(screen.getByText("? 费")).toBeTruthy();
  });

  it("冻结从零起算并优先显示，无论何时施加", () => {
    const { container } = render(<HealthBar currentHpPercent={75} preview={{ loss_percent: 20, items: [
      { effect_id: "effect_burn", layers: 10, name: "灼烧", loss_percent: 20 },
      { effect_id: "effect_freeze", layers: 4, name: "冻结", loss_percent: 0, threshold_percent: 20 },
    ] }} />);
    expect(screen.getByText(/异常预扣 ≈ −20%/)).toBeTruthy();
    expect(screen.getByText("冻结线 20%").parentElement?.title).toBe("冻结 4 层 · ≤20% 力竭");
    const [freeze, burn] = container.querySelectorAll<HTMLElement>("div[aria-hidden=true]");
    expect([freeze.style.left, freeze.style.width]).toEqual(["0%", "20%"]);
    expect([burn.style.left, burn.style.width]).toEqual(["20%", "20%"]);
  });

  it("冻结最左，其他异常按施加顺序从左到右，冻结力竭不重复扣血", () => {
    const { container } = render(<HealthBar currentHpPercent={39} preview={{ loss_percent: 39, items: [
      { effect_id: "effect_poison", name: "中毒", layers: 1, loss_percent: 3 },
      { effect_id: "effect_burn", name: "灼烧", layers: 5, loss_percent: 10 },
      { effect_id: "effect_leech_seed", name: "寄生", layers: 3, loss_percent: 6 },
      { effect_id: "effect_freeze", name: "冻结", layers: 4, threshold_percent: 20, loss_percent: 20 },
    ] }} />);
    const segments = Array.from(container.querySelectorAll<HTMLElement>("div[aria-hidden=true]"));
    expect(segments.map(s => [s.style.left, s.style.width, s.className.split(" ").pop()])).toEqual([
      ["0%", "20%", "bg-sky-300"], ["20%", "3%", "bg-purple-300"],
      ["23%", "10%", "bg-red-300"], ["33%", "6%", "bg-green-800"],
    ]);
    expect(screen.getByText("预计力竭")).toBeTruthy();
  });

  it("寄生回血与本方失血分行显示，回血以结算时的空缺为限", () => {
    const { container } = render(<HealthBar currentHpPercent={98} preview={{
      loss_percent: 2, gain_percent: 4, items: [
        { effect_id: "effect_burn", name: "灼烧", layers: 1, loss_percent: 2 },
        { effect_id: "effect_leech_seed", name: "寄生回血", layers: 5, loss_percent: 0, gain_percent: 4 },
      ],
    }} />);
    const [loss, gain] = container.querySelectorAll<HTMLElement>("div[aria-hidden=true]");
    expect(loss.style.left).toBe("0%");
    expect(loss.className).toContain("top-0");
    expect(gain.className).toContain("bottom-0");
    expect(gain.className).toContain("h-1/2");
    expect([gain.style.left, gain.style.width]).toEqual(["96%", "4%"]);
    expect(screen.getByText("预计剩余 ≈ 100%")).toBeTruthy();
    expect(screen.getByText("寄生回血 +4%")).toBeTruthy();
  });

  it.each([
    [30, "直接斩杀"], [20, "冻结斩杀"], [14, "回合末斩杀"], [13, "预计剩余 11%"],
  ] as const)("技能伤害 %s%% 在冻结与中毒下显示 %s", (percent, label) => {
    const onHighlight = vi.fn();
    const defender = { ...enemy, ailment_preview: { loss_percent: 6, items: [
      { effect_id: "effect_poison", name: "中毒", layers: 2, loss_percent: 6 },
      { effect_id: "effect_freeze", name: "冻结", layers: 2, loss_percent: 0, threshold_percent: 10 },
    ] } };
    const skill = { ...slot, damage_preview: { ...slot.damage_preview!, current_target: { ...active, damage_percent: percent } } };
    render(<SkillDamagePreview slot={skill} view={{ defender, refreshing: false, onSelect: vi.fn(), onHighlight }}>
      技能描述
    </SkillDamagePreview>);
    expect(screen.getByText(label)).toBeTruthy();
    fireEvent.mouseEnter(screen.getByRole("article"));
    expect(onHighlight).toHaveBeenCalledWith(slot.slot_id);
    fireEvent.mouseLeave(screen.getByRole("article"));
    expect(onHighlight).toHaveBeenLastCalledWith(null);
  });

  it("悬停临时覆盖已选槽，移开恢复，刷新改用新伤害，切人和取消均不残留", () => {
    const temp = { ...slot, slot_id: "preview", damage_preview: {
      ...slot.damage_preview!, current_target: { ...active, damage_percent: 12 },
    } };
    const choices = [slot, temp];
    expect(highlightedAttack(choices, slot.elf_id, enemy, "preview", slot.skill_id, "slot1")?.percent).toBe(12);
    expect(highlightedAttack(choices, slot.elf_id, enemy, null, slot.skill_id, "slot1")?.percent).toBe(30);
    temp.damage_preview.current_target.damage_percent = 17;
    expect(highlightedAttack(choices, slot.elf_id, enemy, null, slot.skill_id, "preview")?.percent).toBe(17);
    expect(highlightedAttack(choices, "other", enemy, "preview", slot.skill_id)).toBeUndefined();
    expect(highlightedAttack(choices, slot.elf_id, enemy, null, null, "preview")).toBeUndefined();
  });

  it("技能先扣血后重算可回血空间，扣至冻结线不能再回血", () => {
    const preview = { loss_percent: 10, items: [
      { effect_id: "effect_leech_seed", name: "寄生回血", layers: 5, loss_percent: 0, gain_percent: 0, heal_percent: 10 },
      { effect_id: "effect_burn", name: "灼烧", layers: 5, loss_percent: 10 },
      { effect_id: "effect_freeze", name: "冻结", layers: 4, loss_percent: 0, threshold_percent: 20 },
    ] };
    const attack = { name: "花火", percent: 79, uncertain: false };
    expect(projectHealth(100, preview, attack).remaining).toBe(21);
    expect(projectHealth(100, preview, { ...attack, percent: 80 }).kind).toBe("freeze");
    const { container } = render(<HealthBar currentHpPercent={100} preview={preview} attack={attack} />);
    const damage = container.querySelector<HTMLElement>('[title="花火 −79%"]');
    expect(damage?.style.width).toBe("79%");
    expect(screen.getByText("寄生回血 +10%")).toBeTruthy();
    expect(minimumLethalDamage(100, preview, 500)).toMatchObject({ percent: 80, hp: 400 });
  });

  it("上下两条对齐，技能伤害只占主条，冻结和三种异常保留独立刻度", () => {
    const preview = { loss_percent: 41, items: [
      { effect_id: "effect_burn", name: "灼烧", layers: 10, loss_percent: 20 },
      { effect_id: "effect_freeze", name: "冻结", layers: 4, loss_percent: 0, threshold_percent: 20 },
      { effect_id: "effect_poison", name: "中毒", layers: 5, loss_percent: 15 },
      { effect_id: "effect_leech_seed", name: "寄生", layers: 3, loss_percent: 6 },
    ] };
    const renderBar = (percent: number) => <HealthBar currentHpPercent={80} currentHpValue={400}
      maxHp={500} preview={preview} attack={{ name: "花火", percent, uncertain: false }} />;
    const { rerender } = render(renderBar(25));
    const main = screen.getByRole("meter");
    const effects = screen.getByRole("group", { name: "异常与寄生回血" });
    expect(Array.from(main.children, e => (e as HTMLElement).style.width)).toEqual(["55%", "25%"]);
    expect(main.getAttribute("aria-valuenow")).toBe("80");
    expect(Array.from(effects.children, e => (e as HTMLElement).style.left)).toEqual(["0%", "20%", "40%", "55%"]);
    expect(main.parentElement?.querySelector("span")?.style.left).toBe("55%");
    expect(screen.getByText(/最低斩杀伤害/).textContent).toContain("19% · 95 HP");
    rerender(renderBar(18));
    expect(screen.getByText("预计剩余 21%")).toBeTruthy();
    rerender(renderBar(19));
    expect(screen.getByText("回合末斩杀")).toBeTruthy();
    expect(screen.getByText(/命中后 61%/)).toBeTruthy();
  });

  it("最低斩杀伤害按整数 HP 向上找边界，资料不足时不报确定值", () => {
    const frost = { effect_id: "effect_freeze", name: "冻结", layers: 4, loss_percent: 0, threshold_percent: 20 };
    const preview = { loss_percent: 0, items: [frost] };
    expect(minimumLethalDamage(100, preview, 499)?.hp).toBe(400);
    expect(minimumLethalDamage(100, preview)?.percent).toBe(80);
    expect(minimumLethalDamage(20, preview)?.percent).toBe(0);
    expect(minimumLethalDamage(100, { ...preview, items: [{ ...frost, reason: "资料不足" }] })).toBeNull();
  });

  it("工作台锁定时不能改级，解锁后满血可一键从 99 回到 60", async () => {
    const client = new QueryClient();
    const save = vi.spyOn(api.battles, "changeLevel").mockRejectedValue(new Error("测试错误"));
    const editor = (disabled: boolean) => (
      <QueryClientProvider client={client}>
        <LevelEditor elf={{ ...enemy, state_id: "e", level: 99, current_hp_percent: 100 }} disabled={disabled} />
      </QueryClientProvider>
    );
    try {
      const { rerender } = render(editor(true));
      const quick = screen.getByRole<HTMLButtonElement>("button", { name: /切换到 60 级/ });
      expect(quick.disabled).toBe(true);
      expect(screen.getByLabelText<HTMLSelectElement>("实际等级").disabled).toBe(true);
      rerender(editor(false));
      fireEvent.click(quick);
      await screen.findByRole("alert");
      expect(save).toHaveBeenCalledWith("battle", "e", 60);
    } finally {
      save.mockRestore();
    }
  });

  it("等级主按钮一键升至 99，精确降级在受伤时先确认", async () => {
    const client = new QueryClient();
    const save = vi.spyOn(api.battles, "changeLevel").mockRejectedValue(new Error("测试错误"));
    try {
      render(<QueryClientProvider client={client}>
        <LevelEditor elf={{ ...enemy, battle_id: "b", state_id: "e", level: 89, pending_level_gain: 2 }} disabled={false} />
      </QueryClientProvider>);
      expect(screen.getByText("下次入场 +2")).toBeTruthy();
      const input = screen.getByLabelText<HTMLSelectElement>("实际等级");
      expect(input.options).toHaveLength(99);
      fireEvent.change(input, { target: { value: "79" } });
      expect(screen.getByText("降至 79 级可能力竭")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "取消" }));
      expect(save).not.toHaveBeenCalled();
      fireEvent.change(input, { target: { value: "79" } });
      fireEvent.click(screen.getByRole("button", { name: "确定" }));
      await screen.findByRole("alert");
      expect(save).toHaveBeenCalledWith("b", "e", 79);
      fireEvent.click(screen.getByRole("button", { name: /调整等级，当前 89 级/ }));
      await waitFor(() => expect(save).toHaveBeenLastCalledWith("b", "e", 99));
    } finally {
      save.mockRestore();
    }
  });

  it("能量可归零，记录当前回合和目标，提交后刷新对局和时间线", async () => {
    const client = new QueryClient();
    const refresh = vi.spyOn(client, "invalidateQueries");
    const save = vi.spyOn(api.battles, "createResourceEvent").mockResolvedValue({});
    try {
      render(<QueryClientProvider client={client}>
        <EnergyEditor elf={{ ...enemy, energy: 8 }} battleId="battle" turn={3} disabled={false} />
      </QueryClientProvider>);
      fireEvent.click(screen.getByRole("button", { name: /调整能量/ }));
      fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "0" } });
      fireEvent.click(screen.getByRole("button", { name: "确定" }));
      await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
      expect(save).toHaveBeenCalledWith("battle", expect.objectContaining({
        target_side: "enemy", target_elf_id: "enemy1", change_type: "manual_set", value: 0, turn_number: 3,
      }));
    } finally {
      save.mockRestore();
    }
  });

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
    expect(screen.getByText("直接斩杀")).toBeTruthy();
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
