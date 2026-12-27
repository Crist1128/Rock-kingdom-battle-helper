import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { BattleStateOut, Side, ThreatConfirmationState } from "@/types/api";
import { ThreatConfirmationPanel } from "./ThreatConfirmationPanel";

afterEach(cleanup);

function fact(overrides: Partial<ThreatConfirmationState> = {}): ThreatConfirmationState {
  return { elf_id: "elf", ability_name: "预警", entry_event_id: "entry", turn_number: 2,
    can_confirm: true, reason: null, lethal_threat: null, confirmation_event_id: null,
    activated_this_entry: false, speed_bonus: 50, dual_attack_bonus: 0, ...overrides };
}

function state(side: Side, value = fact()): BattleStateOut {
  return {
    battle: { battle_id: "battle", phase: "battle", turn_number: 2,
      self_active_elf_id: "elf", enemy_active_elf_id: "enemy" },
    elves: [{ battle_id: "battle", side, elf_id: value.elf_id, elf_name: "测试精灵" }],
    active_effects: [], skill_slots: [], threat_confirmations: { [side]: value },
  };
}

function show(data = state("self"), disabled = false) {
  const onSubmit = vi.fn();
  const view = render(<MemoryRouter><ThreatConfirmationPanel state={data} disabled={disabled}
    onSubmit={onSubmit} /></MemoryRouter>);
  return { ...view, onSubmit };
}

it.each([true, false])("未知保持未确认，仅按点击提交 %s", (lethal) => {
  const { onSubmit } = show();
  expect(screen.getByRole("status").textContent).toBe("尚未确认");
  expect(onSubmit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: lethal ? "有致命威胁" : "无致命威胁" }));
  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(onSubmit).toHaveBeenCalledWith({ side: "self", elf_id: "elf",
    entry_event_id: "entry", turn_number: 2, lethal_threat: lethal });
});

it("双方各自使用服务端的身份、入场和奖励参数", () => {
  const data = state("self");
  data.threat_confirmations!.enemy = fact({ elf_id: "enemy", ability_name: "先知",
    entry_event_id: "enemy-entry", speed_bonus: 60, dual_attack_bonus: 20 });
  const { onSubmit } = show(data);
  const enemy = screen.getByRole("region", { name: "敌方当前精灵 · 先知" });
  expect(enemy.textContent).toContain("速度 +60 · 双攻 +20%");
  fireEvent.click(within(enemy).getByRole("button", { name: "无致命威胁" }));
  expect(onSubmit).toHaveBeenCalledWith({ side: "enemy", elf_id: "enemy",
    entry_event_id: "enemy-entry", turn_number: 2, lethal_threat: false });
});

it.each([true, false])("已确认 %s 时禁止直接改写，并提供事件日志入口", (lethal) => {
  show(state("self", fact({ can_confirm: false, lethal_threat: lethal,
    confirmation_event_id: "confirmed", reason: "请先作废并回放" })));
  expect(screen.getByRole("status").textContent).toBe(lethal ? "已确认有致命威胁" : "已确认无致命威胁");
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByRole("link").getAttribute("href")).toBe("/events");
});

it("哨兵本次入场已激活时，不再提供重复加速按钮", () => {
  show(state("self", fact({ ability_name: "哨兵", can_confirm: false,
    activated_this_entry: true, reason: "本次入场已激活，后续回合不重复加速" })));
  expect(screen.getByRole("status").textContent).toBe("本次入场已激活");
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText(/按实际结果录入离场和替补/)).toBeTruthy();
});

it.each(["行动已开始", "中途换入", "缺少凭据"])("%s 时显示后端原因并阻止补领", (reason) => {
  const { onSubmit } = show(state("self", fact({ can_confirm: false, reason })));
  expect(screen.getByText(reason)).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  expect(onSubmit).not.toHaveBeenCalled();
});

it("正在提交或刷新时禁止点击，缺少凭据也不会提交", () => {
  const { onSubmit, rerender } = show(undefined, true);
  fireEvent.click(screen.getByRole("button", { name: "有致命威胁" }));
  expect(onSubmit).not.toHaveBeenCalled();
  rerender(<MemoryRouter><ThreatConfirmationPanel state={state("self", fact({ entry_event_id: null }))}
    disabled={false} onSubmit={onSubmit} /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: "有致命威胁" }));
  expect(onSubmit).not.toHaveBeenCalled();
});

it.each(["finished", "preparation", "missing", "wrong-elf", "stale-turn"])("%s 不显示可操作确认", (kind) => {
  const data = state("self");
  if (kind === "missing") delete data.threat_confirmations;
  else if (kind === "wrong-elf") data.battle.self_active_elf_id = "another";
  else if (kind === "stale-turn") data.battle.turn_number = 3;
  else data.battle.phase = kind === "preparation" ? "preparation" : "finished";
  const { container } = show(data);
  expect(container.textContent).toBe("");
});
