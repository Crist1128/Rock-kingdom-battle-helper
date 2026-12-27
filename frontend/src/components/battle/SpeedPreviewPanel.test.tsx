import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { BattleSpeedPreview, SpeedPreviewRow } from "@/types/api";
import { SpeedPreviewPanel } from "./SpeedPreviewPanel";

afterEach(() => { cleanup(); vi.useRealTimers(); });

const current: SpeedPreviewRow = {
  label: "推定配置", source: "enemy_estimated_panel", enemy_base_speed: 273,
  enemy_speed_modifier: 0, enemy_current_speed: 273, self_current_speed: 229,
  relation: "enemy_faster", delta: -44,
};

function preview(rows: SpeedPreviewRow[]): BattleSpeedPreview {
  const active = { side: "enemy" as const, elf_id: "fire", elf_name: "火神", rows };
  return {
    status: "resolved", self: { side: "self", elf_id: "fire", current_speed: 229 },
    active_enemy: active,
    enemy_team: [active, {
      side: "enemy", elf_id: "reserve", elf_name: "场下精灵",
      rows: [{ ...current, enemy_current_speed: 199, delta: 30, relation: "self_faster" }],
    }],
  };
}

describe("当前速度对比", () => {
  it("同精灵、场下更慢时仍突出敌方加速配置的先手", () => {
    render(<SpeedPreviewPanel preview={preview([{ ...current, source: "assumption_positive_speed_10" }, current])} />);
    expect(screen.getByText("敌方 273")).toBeTruthy();
    expect(screen.getByText(/敌方预计先手 · 快 44/)).toBeTruthy();
    expect(screen.queryByText("敌方场下")).toBeNull();
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getAllByText("当前敌方：火神")).toHaveLength(1);
    expect(screen.getByText("场下精灵")).toBeTruthy();
  });

  it("霞光梦境保留速度数值，改为同级慢速先手", () => {
    render(<SpeedPreviewPanel preview={{ ...preview([current]), slower_first: true }} />);
    expect(screen.getByText("霞光梦境 · 同级慢速先手")).toBeTruthy();
    expect(screen.getByText(/我方预计先手 · 慢 44/)).toBeTruthy();
    expect(screen.getByText("敌方 273")).toBeTruthy();
  });

  it("同速、未知修正、只有假设或重算中都不判定先手", () => {
    const { rerender } = render(<SpeedPreviewPanel preview={preview([{
      ...current, enemy_current_speed: 229, relation: "speed_tie", delta: 0,
    }])} />);
    expect(screen.getByText(/同速 · 先手未定/)).toBeTruthy();
    rerender(<SpeedPreviewPanel preview={preview([{ ...current, unknown_factors: ["未知"] }])} />);
    expect(screen.getByText(/有未计入因素/)).toBeTruthy();
    expect(screen.queryByText(/预计先手/)).toBeNull();
    rerender(<SpeedPreviewPanel preview={preview([{ ...current, source: "assumption_positive_speed_10" }])} />);
    expect(screen.getByText("当前对位速度未知")).toBeTruthy();
    rerender(<SpeedPreviewPanel preview={preview([current])} refreshing />);
    expect(screen.queryByText(/预计先手/)).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("正在重算");
  });

  it("快速掠过不展开，移入浮层不会闪退，移出后平滑收起", () => {
    vi.useFakeTimers();
    const { container } = render(<SpeedPreviewPanel preview={preview([{ ...current, source: "assumption_positive_speed_10" }, current])} />);
    const region = container.firstElementChild!;
    expect(screen.queryByText("敌方场下速度参考")).toBeNull();
    fireEvent.mouseEnter(region);
    fireEvent.mouseLeave(region);
    act(() => vi.advanceTimersByTime(200));
    expect(screen.queryByRole("region")).toBeNull();
    fireEvent.mouseEnter(region);
    act(() => vi.advanceTimersByTime(150));
    expect(screen.getByText("敌方场下速度参考")).toBeTruthy();
    expect(screen.getAllByText("推定配置")).toHaveLength(3);
    const panel = screen.getByRole("region");
    expect(region.contains(panel)).toBe(false);
    fireEvent.mouseLeave(region);
    act(() => vi.advanceTimersByTime(40));
    fireEvent.mouseEnter(panel);
    act(() => vi.advanceTimersByTime(200));
    expect(screen.getByRole("region")).toBe(panel);
    fireEvent.mouseLeave(panel);
    act(() => vi.advanceTimersByTime(100));
    expect(panel.getAttribute("aria-hidden")).toBe("true");
    act(() => vi.advanceTimersByTime(160));
    expect(screen.queryByText("敌方场下速度参考")).toBeNull();
  });

  it("点击前的聚焦和滚动不会抵消展开，方向键可翻看，Esc 立即关闭", () => {
    render(<SpeedPreviewPanel preview={preview([current])} />);
    const button = screen.getByRole("button");
    fireEvent.pointerDown(button);
    act(() => button.focus());
    fireEvent.click(button, { detail: 1 });
    fireEvent.scroll(document);
    const popup = screen.getByRole("region", { name: "速度对比明细" });
    fireEvent.keyDown(button, { key: "ArrowDown" });
    expect(popup.scrollTop).toBeGreaterThan(0);
    fireEvent.keyDown(button, { key: "Escape" });
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("region")).toBeNull();
  });
});
