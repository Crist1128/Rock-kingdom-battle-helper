import { statLayers, stagePreview } from "@/lib/damageModifiers";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DamageCalculatorPage } from "./DamageCalculatorPage";
import { StarfallCalculatorPage } from "./StarfallCalculatorPage";

vi.mock("@/lib/api", () => ({
  api: {
    elves: { get: async () => ({ elf_id: "dragon", elf_name: "冥古龙", ability: { name: "恶龙的奢望" } }) },
    damageCalculator: { bootstrap: async () => ({ latest_battle: {
      self_lineup: [{
        side: "self", elf_id: "dragon", elf_name: "冥古龙", level: 89, nature_id: "strong",
        individual_talent_distribution: { speed: 8 }, skill_ids: [],
        panel_stats: { hp: 623, physical_attack: 221, physical_defense: 150, magic_attack: 100, magic_defense: 100, speed: 176 },
      }],
      enemy_lineup: [],
    } }) },
    natures: { list: async () => [
      { nature_id: "strong", nature_name: "固执", positive_stat: "physical_attack" },
      { nature_id: "fast", nature_name: "开朗", positive_stat: "speed" },
    ].map(nature => ({ ...nature, negative_stat: "magic_attack", positive_multiplier: 1.2, negative_multiplier: 0.9 })) },
  },
}));
vi.mock("@/components/EntitySearchSelect", () => ({
  ElfSearchSelect: () => null, SkillSearchSelect: () => null,
}));

afterEach(cleanup);

it.each([
  ["伤害计算器", DamageCalculatorPage],
  ["星陨计算器", StarfallCalculatorPage],
] as const)("%s 两侧独立选择性格、快捷加点与细调", async (_, Page) => {
  render(<QueryClientProvider client={new QueryClient()}><Page /></QueryClientProvider>);
  fireEvent.click((await screen.findAllByRole("button", { name: "速度 ↑" }))[0]);
  const levels = screen.getAllByLabelText<HTMLSelectElement>("实际等级");
  const quick = screen.getAllByLabelText("实际等级快捷切换")[0];
  fireEvent.click(quick);
  expect(levels.map(level => level.value)).toEqual(["99", "60"]);
  expect(quick.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(quick);
  expect(levels[0].value).toBe("60");
  expect(levels[0].options).toHaveLength(99);
  fireEvent.change(levels[0], { target: { value: "79" } });
  expect(levels[0].value).toBe("79");
  fireEvent.click(quick);
  expect(levels[0].value).toBe("99");
  const fast = screen.getByRole("button", { name: "开朗，加速度减魔攻" });
  fireEvent.click(fast);
  expect(screen.getByText("速度 +20%")).toBeTruthy();
  expect(screen.getByText("魔攻 -10%")).toBeTruthy();
  const speeds = screen.getAllByLabelText<HTMLSelectElement>("速度资质数值");
  expect(speeds.map(input => input.value)).toEqual(["10", "0"]);
  fireEvent.click(screen.getAllByLabelText("速度资质快捷切换")[0]);
  expect(speeds[0].value).toBe("0");
  fireEvent.change(speeds[0], { target: { value: "8" } });
  fireEvent.click(screen.getByRole("button", { name: "开朗，加速度减魔攻" }));
  expect(speeds[0].value).toBe("8");
  if (Page === DamageCalculatorPage) {
    const modes = within(screen.getByRole("group", { name: "伤害计算模式" }));
    for (const name of ["反推防御方", "反推攻击方", "单纯计算伤害"]) {
      const button = modes.getByText(name);
      fireEvent.click(button);
      expect(button.getAttribute("aria-pressed")).toBe("true");
      expect(speeds[0].value).toBe("8");
    }
  }
  fireEvent.click(screen.getAllByText("按性格重置资质")[0]);
  expect(speeds.map(input => input.value)).toEqual(["10", "0"]);
});


it.each([
  ["伤害计算器", DamageCalculatorPage],
  ["星陨计算器", StarfallCalculatorPage],
] as const)("%s 改级后按原培养重算，重新使用导入面板时恢复原等级", async (_, Page) => {
  render(<QueryClientProvider client={new QueryClient()}><Page /></QueryClientProvider>);
  if (Page === DamageCalculatorPage) {
    const option = await screen.findByRole("option", { name: /冥古龙 · 89 级/ });
    fireEvent.change(option.closest("select")!, { target: { value: "self:dragon" } });
  } else {
    fireEvent.click(await screen.findByText("导入到我方"));
  }
  const level = screen.getAllByLabelText<HTMLSelectElement>("实际等级")[0];
  const imported = screen.getByRole<HTMLInputElement>("checkbox", { name: /使用.*89 级/ });
  expect(level.value).toBe("89");
  expect(imported.checked).toBe(true);
  fireEvent.change(level, { target: { value: "79" } });
  expect(imported.checked).toBe(false);
  expect(screen.getAllByLabelText<HTMLSelectElement>("速度资质数值")[0].value).toBe("8");
  fireEvent.click(imported);
  expect(level.value).toBe("89");
});

it("工具包只提交技能对应通道的整数层数", () => {
  const form = {
    attacker_magic_attack_up_layers: "2", attacker_magic_attack_down_layers: "",
    defender_magic_defense_up_layers: "8", defender_magic_defense_down_layers: "1",
    attacker_physical_attack_up_layers: "", attacker_physical_attack_down_layers: "",
    defender_physical_defense_up_layers: "", defender_physical_defense_down_layers: "",
  };
  expect(statLayers(form, "physical")).toBeNull();
  expect(statLayers(form, "magic")).toEqual({ attack_up: 2, attack_down: 0, defense_up: 8, defense_down: 1 });
  expect(stagePreview(statLayers(form, "magic"))).toBeCloseTo(13 / 18);
});
