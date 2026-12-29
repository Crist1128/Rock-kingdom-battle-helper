import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "@/components/ui/toast";
import { api } from "@/lib/api";
import type { BattleStateOut } from "@/types/api";
import { ReturnBonusPanel } from "./ReturnBonusPanel";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("踏雷只为实际攻击技能逐项确认，单个候选也不自动选择", async () => {
  const client = new QueryClient();
  const state: BattleStateOut = {
    battle: { battle_id: "b", turn_number: 4, phase: "battle" },
    elves: [], active_effects: [],
    skill_slots: ["电弧", "引雷", "踏雷", "热门推荐", "额外技能", "共鸣"].map((name, i) => ({
      battle_id: "b", slot_id: name, skill_id: name, skill_name: name, slot_index: i,
      side: "self", elf_id: "elf", skill_category: i === 2 ? "status" : "magic",
      slot_kind: i === 3 ? "recommended_virtual" : i === 4 ? "extra" : i === 5 ? "resonance" : "carried",
    })),
    return_bonuses: { self: {
      elf_id: "elf", entry_id: "return", inherit: "manual", next_use_count: 0,
      effects: [{ effect_key: "power", power_add: 20 }], choices: {},
    } },
  };
  const submit = vi.spyOn(api.battles, "confirmStep").mockResolvedValue(state);
  render(<QueryClientProvider client={client}><ToastProvider>
    <ReturnBonusPanel state={state} disabled={false} />
  </ToastProvider></QueryClientProvider>);
  const fields = screen.getAllByRole("combobox") as HTMLSelectElement[];
  expect(fields.map((field) => field.value)).toEqual(["", ""]);
  expect(screen.getByText(/已确认 0\/2 招/)).toBeTruthy();
  expect(submit).not.toHaveBeenCalled();
  fireEvent.change(fields[1], { target: { value: "power" } });
  await waitFor(() => expect(submit).toHaveBeenCalledWith("b", {
    entry_id: "return", skill_id: "引雷", effect_key: "power",
  }));
});
