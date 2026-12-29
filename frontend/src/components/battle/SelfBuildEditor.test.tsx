import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { BattleElfStateDict, BattleStateOut } from "@/types/api";
import { SelfBuildEditor } from "./SelfBuildEditor";
import { EMPTY_TALENTS } from "./TalentGrid";

HTMLDialogElement.prototype.showModal ??= function () { this.open = true; };
HTMLDialogElement.prototype.close ??= function () { this.open = false; };
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const active: BattleElfStateDict = {
  battle_id: "match", side: "self", state_id: "first", elf_id: "a", elf_name: "火神",
  nature_name: "固执", nature_id: "strong", individual_talent_distribution_json: '{"speed":8}',
};
const bench = { ...active, state_id: "bench", elf_id: "b", elf_name: "迪莫", individual_talent_distribution_json: '{"hp":9}' };
const response: BattleStateOut = {
  battle: { battle_id: "match", phase: "battle", turn_number: 1 },
  elves: [active, bench], active_effects: [], skill_slots: [], latest_snapshot_id: "new",
};

function setup(source_build_id?: string) {
  const client = new QueryClient();
  const user = userEvent.setup();
  const nature = { positive_multiplier: 1.2, negative_multiplier: 0.9, neutral_multiplier: 1, negative_stat: "magic_attack" };
  vi.spyOn(api.natures, "list").mockResolvedValue([
    { ...nature, nature_name: "固执", nature_id: "strong", positive_stat: "physical_attack" },
    { ...nature, nature_name: "开朗", nature_id: "quick", positive_stat: "speed" },
  ]);
  const save = vi.spyOn(api.battles, "changeSelfBuild").mockResolvedValue(response);
  render(<QueryClientProvider client={client}>
    <SelfBuildEditor active={{ ...active, source_build_id }} team={[active, bench]} disabled={false} />
  </QueryClientProvider>);
  return { user, save, client };
}

it("选择场下精灵后预填已加点项为10再微调，应用时一次性写入本局并刷新预览", async () => {
  const { user, save, client } = setup();
  await user.click(screen.getByRole("button", { name: /固执/ }));
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByRole("button", { name: /固执，加物攻/ });
  expect((dialog.getByLabelText("速度资质数值") as HTMLSelectElement).value).toBe("10");
  await user.selectOptions(dialog.getByLabelText("我方精灵"), "bench");
  expect((dialog.getByLabelText("生命资质数值") as HTMLSelectElement).value).toBe("10");
  await user.click(dialog.getByRole("button", { name: "速度 ↑" }));
  expect(dialog.queryByRole("button", { name: /固执，加物攻/ })).toBeNull();
  await user.click(dialog.getByRole("button", { name: /开朗，加速度减魔攻/ }));
  await user.click(dialog.getByLabelText("物攻资质快捷切换"));
  await user.selectOptions(dialog.getByLabelText("速度资质数值"), "7");
  expect(save).not.toHaveBeenCalled();
  await user.click(dialog.getByText("应用到本场"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(save).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledWith("match", "bench", {
    nature_id: "quick", individual_talent_distribution: { ...EMPTY_TALENTS, hp: 10, physical_attack: 10, speed: 7 },
  });
  expect(client.getQueryData(["battle-state", "match"])).toEqual(response);
});

it("重置与取消不写入，重开时恢复当前对局的数值", async () => {
  const { user, save } = setup();
  await user.click(screen.getByRole("button", { name: /固执/ }));
  await user.click(screen.getByLabelText("速度资质快捷切换"));
  await user.click(screen.getByText("还原本场数值"));
  expect((screen.getByLabelText("速度资质数值") as HTMLSelectElement).value).toBe("8");
  expect(screen.getByText("应用到本场").hasAttribute("disabled")).toBe(true);
  await user.click(screen.getByLabelText("物防资质快捷切换"));
  await user.click(screen.getByText("取消"));
  await user.click(screen.getByRole("button", { name: /固执/ }));
  expect((screen.getByLabelText("物防资质数值") as HTMLSelectElement).value).toBe("0");
  expect(save).not.toHaveBeenCalled();
});

const build = {
  build_id: "one", build_name: "物攻组", elf_id: "a", nature_id: "strong",
  bloodline: "火" as const,
  individual_talent_distribution_json: "{}", skill_ids: [], is_default: false,
};

it.each([true, false])("全局确认只写入指定配置，已知开局来源 %s", async known => {
  const { user, save, client } = setup(known ? "two" : undefined);
  const invalidate = vi.spyOn(client, "invalidateQueries");
  vi.spyOn(api.playerBuilds, "list").mockResolvedValue([build, { ...build, build_id: "two", build_name: "速攻组" }]);
  vi.spyOn(api.teamPresets, "list").mockResolvedValue([{
    preset_id: "team", preset_name: "速攻队", side_usage: "self", source_type: "custom",
    slots: [{ preset_id: "team", slot_id: "s", slot_index: 0, elf_id: "a", build_id: "two" }],
  }]);
  await user.click(screen.getByRole("button", { name: /固执/ }));
  await screen.findByText("速度 ↑");
  await user.click(screen.getByText("应用到全局"));
  if (!known) {
    const select = await screen.findByLabelText("选择要同步的己方配置");
    expect(screen.getByText("确认同步").hasAttribute("disabled")).toBe(true);
    await user.selectOptions(select, "two");
  } else {
    await screen.findByText(/速攻组/);
    expect(screen.queryByText(/物攻组/)).toBeNull();
  }
  await screen.findByText(/关联配队 · 速攻队/);
  expect(save).not.toHaveBeenCalled();
  await user.click(screen.getByText("确认同步"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(save).toHaveBeenCalledWith("match", "first", {
    scope: "global", build_id: "two", nature_id: "strong",
    individual_talent_distribution: { ...EMPTY_TALENTS, speed: 10 },
  });
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["player-builds"] });
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["team-presets"] });
});
