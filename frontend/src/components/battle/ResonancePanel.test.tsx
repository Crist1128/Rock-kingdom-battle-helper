import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { BattleElfStateDict, ResonanceState } from "@/types/api";
import { BloodlineSelect, ResonancePanel } from "./ResonancePanel";

afterEach(cleanup);

it("配队血脉选择显示明确标签并提交所选血脉", () => {
  const onChange = vi.fn();
  render(<BloodlineSelect label="配队血脉" placeholder="未知可留空" onChange={onChange} />);
  const select = screen.getByLabelText("配队血脉");
  expect(select).toBeTruthy();
  fireEvent.change(select, { target: { value: "污染" } });
  expect(onChange).toHaveBeenCalledWith("污染");
  expect(screen.getByRole("option", { name: "未知可留空" })).toBeTruthy();
});

function show(config: ResonanceState) {
  const elf: BattleElfStateDict = { battle_id: "b", side: "self", elf_id: "d" };
  const onSubmit = vi.fn();
  const onSelect = vi.fn();
  const defender: BattleElfStateDict = { ...elf, side: "enemy", elf_id: "e" };
  render(<ResonancePanel elf={elf} config={config} turn={2} onSubmit={onSubmit}
    view={{ canAct: true, onSelect, refreshing: false, defender }} />);
  return { onSelect, onSubmit };
}

it("愿力显示应对状态预演，点击只填写计划", () => {
  const { onSelect, onSubmit } = show({
    magic: "wish", remaining: 2, bloodline: "火",
    wish: {
      battle_id: "b", slot_id: "v", side: "self", elf_id: "d", slot_index: 0,
      skill_id: "core_wish_team_fire", slot_kind: "resonance", skill_name: "火系愿力冲击",
      skill_category: "physical", wish_attack: true, damage_preview: {
        status: "resolved", current_target: {
          status: "calculated", side: "enemy", elf_id: "e", damage_percent: 32,
          total_damage: 80, wish_response_percent: 80, wish_response_damage: 200,
        },
      },
    },
  });
  expect(screen.getByText("应对状态 80%")).toBeTruthy();
  expect(screen.queryByLabelText("调整技能威力")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /选为本回合行动/ }));
  expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ skill_id: "core_wish_team_fire" }));
  expect(onSubmit).not.toHaveBeenCalled();
});

it("多分支首领不能自动选择，确认进化不改行动", () => {
  const { onSelect, onSubmit } = show({ magic: "leader", remaining: 1, forms: [
    { elf_id: "fire", name: "圣火迪莫" }, { elf_id: "water", name: "圣水迪莫", first_skill: "水系愿力冲击" },
  ] });
  const button = screen.getByRole("button", { name: "确认首领血脉并进化" });
  fireEvent.click(button);
  expect(onSubmit).not.toHaveBeenCalled();
  expect(screen.queryByText("水系愿力冲击")).toBeNull();
  fireEvent.change(screen.getByLabelText("首领形态"), { target: { value: "water" } });
  expect(screen.getByText("水系愿力冲击")).toBeTruthy();
  fireEvent.click(button);
  expect(onSubmit).toHaveBeenCalledWith({ side: "self", elf_id: "d", turn_number: 2,
    magic: "leader", bloodline: "首领", form_id: "water", activate: true });
  expect(onSelect).not.toHaveBeenCalled();
});

it("光合治愈用尽后仅显示剩余结算次数", () => {
  show({ magic: "heal", remaining: 0, ticks: 2 });
  expect(screen.getByText("回合末 +15% × 2")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});
