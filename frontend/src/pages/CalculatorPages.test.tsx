import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DamageCalculatorPage } from "./DamageCalculatorPage";
import { StarfallCalculatorPage } from "./StarfallCalculatorPage";

vi.mock("@/lib/api", () => ({
  api: {
    damageCalculator: { bootstrap: async () => ({ latest_battle: null }) },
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
