import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmProvider } from "@/components/ui/confirm";
import { ToastProvider } from "@/components/ui/toast";
import { api } from "@/lib/api";
import { readDraft, saveDraft } from "@/lib/preparationDraft";
import { useAppStore } from "@/store/useAppStore";
import type { TeamPresetOut } from "@/types/api";
import { PreparationPage } from "./PreparationPage";

const elves = ["火神", "水灵"].map((name) => ({
  elf_id: name, elf_name: name, avatar: "/avatar.png", element_types_json: '["fire"]',
  base_hp_talent: 80, base_physical_attack_talent: 80, base_physical_defense_talent: 80,
  base_magic_attack_talent: 80, base_magic_defense_talent: 80, base_speed_talent: 80,
}));
const builds = elves.map((elf) => ({
  ...elf, build_id: elf.elf_id, build_name: elf.elf_name + "配置", bloodline: "火" as const,
  nature_id: "fast", individual_talent_distribution_json: "{}", skill_ids: [], is_default: false,
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  saveDraft("test", null);
  useAppStore.getState().setCurrentBattleId(null);
  useAppStore.getState().clearRecentBattles();
});

function setup(teams: TeamPresetOut[] = []) {
  useAppStore.getState().setCurrentBattleId("test");
  vi.spyOn(api.battles, "get").mockResolvedValue({ battle_id: "test", phase: "preparation", turn_number: 0 });
  vi.spyOn(api.battles, "setupLineup").mockResolvedValue({ battle_id: "test", created_elf_state_count: 2 });
  vi.spyOn(api.battles, "start").mockResolvedValue({ battle_id: "test", phase: "battle", turn_number: 1 });
  vi.spyOn(api.playerBuilds, "list").mockResolvedValue(builds);
  vi.spyOn(api.teamPresets, "list").mockImplementation(async (params) =>
    teams.filter((team) => team.side_usage === params?.side_usage));
  vi.spyOn(api.elves, "list").mockResolvedValue(elves);
  vi.spyOn(api.elves, "get").mockImplementation(async (id) => elves.find((elf) => elf.elf_id === id)!);
  return () => render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <ToastProvider><ConfirmProvider><PreparationPage /></ConfirmProvider></ToastProvider>
  </MemoryRouter></QueryClientProvider>);
}

it("双方只显示一个待选位，候选有头像，清空首发后自动递补", async () => {
  setup()();
  for (const side of ["己方", "敌方"]) {
    for (const index of [1, 2]) {
      expect(screen.queryByLabelText(`${side}第 ${index + 1} 位`)).toBeNull();
      fireEvent.focus(await screen.findByLabelText(`${side}第 ${index} 位`));
      const pick = await within(screen.getByRole("listbox")).findByRole("option", {
        name: index === 1 ? /火神/ : /水灵/,
      });
      expect(pick.querySelector("img")).toBeTruthy();
      fireEvent.click(pick);
      await screen.findByLabelText(`${side}第 ${index + 1} 位`);
    }
    expect((await screen.findByText(new RegExp(side + " 2/6 · 首发 火神")))).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "设为首发" }));
    await screen.findByText(new RegExp(side + " 2/6 · 首发 水灵"));
    expect(screen.getAllByText("当前首发")).toHaveLength(side === "己方" ? 1 : 2);
    fireEvent.click(screen.getByRole("button", { name: "设为首发" }));
    await screen.findByText(new RegExp(side + " 2/6 · 首发 火神"));
    fireEvent.click(screen.getAllByText("清空此槽")[side === "己方" ? 0 : 1]);
    await screen.findByText(new RegExp(side + " 1/6 · 首发 水灵"));
    expect(screen.queryByLabelText(`${side}第 3 位`)).toBeNull();
    expect(screen.getByLabelText(`${side}第 1 位`)).toBeTruthy();
  }
});

it("配队保留的已删配置从稀疏槽位载入，恢复草稿后可直接开战", async () => {
  const mount = setup([{
    preset_id: "p", preset_name: "常用队", side_usage: "self", source_type: "custom",
    slots: [{ slot_id: "s", slot_index: 3, preset_id: "p", elf_id: "甲", elf_name: "甲",
      avatar: "/a.png", build_id: "deleted", build_retained: true, build_bloodline: "水" }],
  }]);
  const page = mount();
  await screen.findByText("常用队 · 1 只");
  fireEvent.change(screen.getByLabelText("己方配队"), { target: { value: "p" } });
  expect((screen.getByLabelText("己方配队") as HTMLSelectElement).value).toBe("p");
  expect(screen.getByAltText("甲")).toBeTruthy();
  expect(screen.getByText("配队保留")).toBeTruthy();
  expect(readDraft("test").selfSlots[3].source_preset_id).toBe("p");
  page.unmount();
  mount();
  await screen.findByText("配队保留");
  fireEvent.focus(screen.getByLabelText("敌方第 1 位"));
  fireEvent.click(await screen.findByRole("option", { name: /水灵/ }));
  fireEvent.click(screen.getAllByText("提交阵容并进入战斗")[0]);
  await waitFor(() => expect(api.battles.start).toHaveBeenCalled());
  expect(vi.mocked(api.battles.setupLineup).mock.calls[0][1].elves[0]).toMatchObject({
    source_preset_id: "p", build_id: "deleted", elf_id: "甲", is_active_elf: true,
  });
});

it("旧草稿引用失效时能看到提示并局部更换", async () => {
  const draft = readDraft("test");
  draft.selfSlots[0] = { build_id: "missing", elf_id: "甲", active: true };
  saveDraft("test", draft);
  setup()();
  await screen.findByText(/原配置不可用/);
  fireEvent.click(screen.getByText("更换"));
  fireEvent.focus(screen.getByLabelText("更换己方配置"));
  fireEvent.click(await screen.findByRole("option", { name: /火神/ }));
  expect(screen.queryByText(/原配置不可用/)).toBeNull();
  expect(readDraft("test").selfSlots[0]).toMatchObject({ build_id: "火神", active: true });
});
