import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { useAppStore } from "@/store/useAppStore";
import type { DataPackageInfo, DataPackageResult, ModuleVersion } from "@/types/api";
import { ConfirmProvider } from "./ui/confirm";
import { DataPackagePanel } from "./DataPackagePanel";

// jsdom 尚未实现原生模态框的打开与关闭，保留真实确认组件和延时。
HTMLDialogElement.prototype.showModal ??= function () { this.open = true; };
HTMLDialogElement.prototype.close ??= function () { this.open = false; };

const bundle: DataPackageInfo = {
  package_id: "pkg", kind: "public", created_at: "2026-12-22T00:00:00Z",
  modules: ["season"], season_id: "S2", package_version: "v2", counts: { season: 1 }, size: 1024,
};
const installed: ModuleVersion = {
  module: "season", package_id: "pkg", package_version: "v2", created_at: bundle.created_at,
  installed_at: bundle.created_at, season_id: "S2", strategy: "merge",
};
const job = { job_id: "test", status: "queued", message: "" } as const;
function mount(...responses: DataPackageResult[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.spyOn(api.dataPackages, "status").mockResolvedValue({
    versions: {}, source_versions: {}, schema: "0011", modules: { season: "培养预设模块" },
    counts: { elves: 2, season: 2 }, history: [bundle, { ...bundle, kind: "auto", package_id: "locked" }],
    storage: { total_bytes: 2048, free_bytes: 1024, unmanaged_bytes: 0, protected_id: "locked",
      by_kind: { public: 1024, personal: 0, auto: 1024 }, auto_keep: null },
  });
  vi.spyOn(api.dataPackages, "load").mockResolvedValue(job);
  vi.spyOn(api.dataPackages, "cleanup").mockResolvedValue(job);
  vi.spyOn(api.adminDataUpdates, "getRocomJob").mockImplementation(async () => ({
    ...job, status: "succeeded", created_at: "", job_type: "package", params: {},
    result: { ...responses.shift() },
  }));
  render(<QueryClientProvider client={client}>
    <ConfirmProvider><DataPackagePanel token="" /></ConfirmProvider>
  </QueryClientProvider>);
  return userEvent.setup();
}
const button = (name: string) => screen.findByRole("button", { name });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("默认合并时优先展示有变化的资料，区分新增和覆盖更新", async () => {
  const user = mount({
    package: { ...bundle, modules: ["elves", "skills", "effects", "season"] },
    season_mode: "merge", changed: true, preview_token: "preview", warnings: [],
    diff: {
      elves: { added: 0, updated: 0, removed: 0, unchanged: 674 },
      skills: { added: 0, updated: 18, removed: 0, unchanged: 591 },
      effects: { added: 9, updated: 0, removed: 0, unchanged: 58 },
    },
  });
  await user.click(await button("个人备份与历史"));
  await user.click(await button("预览导入"));
  await screen.findByText("新增 9 项 · 覆盖更新 18 项 · 移除 0 项");
  expect((screen.getByLabelText("增量合并") as HTMLInputElement).checked).toBe(true);
  expect(screen.getAllByRole("row").slice(1).map(row => row.firstElementChild?.textContent))
    .toEqual(["技能", "状态", "精灵"]);
});

it("清空必须单独预览、输入确认文字并确认未结束对局，成功后可预览恢复", async () => {
  const base = { package: bundle, selected: bundle.modules, season_mode: "merge" as const,
    changed: true, diff: {}, warnings: [] };
  const reset = { ...base, reset: true,
    active_battles: [{ battle_id: "b", battle_name: "对战", phase: "battle", turn_number: 1 }],
    diff: { battle: { added: 0, updated: 0, removed: 3, unchanged: 0 } } };
  const user = mount(
    { ...base, preview_token: "normal" },
    { ...reset, preview_token: "reset" },
    { ...reset, committed: true, backup_id: "undo" },
    { package: { ...bundle, kind: "personal" }, preview_token: "restore", warnings: [],
      diff: {}, changed: true },
  );
  useAppStore.getState().addRecentBattle({ battle_id: "b" });
  sessionStorage.setItem("rock-pvp-helper.preparation.v1.b", "{}");
  await user.click(await button("个人备份与历史"));
  await user.click(await button("预览导入"));
  await user.click(await screen.findByLabelText("清空并重新开始"));
  expect(screen.queryByText("导入所选数据")).toBeNull();
  await user.click(await button("预览清空范围"));
  expect(api.dataPackages.load).toHaveBeenLastCalledWith("pkg", "", bundle.modules, undefined,
    { reset: true, season_mode: "merge" });
  const apply = await button("备份并清空旧数据");
  expect(screen.getByText(/3 场对局/)).toBeTruthy();
  const input = screen.getByLabelText("重置确认文字");
  await user.type(input, "清空");
  expect(apply.hasAttribute("disabled")).toBe(true);
  await user.type(input, "并重新开始");
  expect(apply.hasAttribute("disabled")).toBe(true);
  await user.click(screen.getByLabelText(/我确认清空上述/));
  await user.click(apply);
  expect(api.dataPackages.load).toHaveBeenCalledTimes(2);
  await user.click(await button("确认清空并导入"));
  const undo = await button("预览恢复重置前备份");
  expect(api.dataPackages.load).toHaveBeenLastCalledWith("pkg", "", bundle.modules, "reset",
    { reset: true, season_mode: "merge", reset_confirmation: "清空并重新开始", acknowledge_battles: true });
  expect(useAppStore.getState().currentBattleId).toBeNull();
  expect(useAppStore.getState().recentBattles).toEqual([]);
  expect(sessionStorage.getItem("rock-pvp-helper.preparation.v1.b")).toBeNull();
  await user.click(undo);
  await button("恢复个人备份");
  expect(api.dataPackages.load).toHaveBeenLastCalledWith("undo", "");
  expect(screen.queryByLabelText("清空并重新开始")).toBeNull();
});

it("完整替换会废弃旧预览，三项风险需逐项确认", async () => {
  const base = { package: bundle, selected: ["season"], diff: {}, warnings: [] };
  const user = mount(
    { ...base, season_mode: "merge", changed: false, preview_token: "first",
      version_changes: [{ module: "season", before: null, after: installed, older: false }] },
    { ...base, season_mode: "replace", changed: true, preview_token: "second",
      version_changes: [{ module: "season", before: installed, after: installed, older: true }],
      removed_presets: [{ elf_id: "a", elf_name: "迪莫" }],
      active_battles: [{ battle_id: "b", battle_name: "排位", phase: "battle", turn_number: 3 }] },
    { ...base, changed: true, committed: true },
  );
  await user.click(await button("个人备份与历史"));
  await user.click(await button("预览导入"));
  await button("登记模块版本");
  await user.click(screen.getByLabelText("完整替换"));
  expect(screen.queryByText("登记模块版本")).toBeNull();
  await user.click(await button("重新预览"));
  expect(api.dataPackages.load).toHaveBeenLastCalledWith("pkg", "", ["season"], undefined, { season_mode: "replace" });
  const apply = await button("导入所选数据");
  expect(screen.getByText("迪莫")).toBeTruthy();
  expect(screen.getByText(/排位 · 第 3 回合/)).toBeTruthy();
  for (const text of [/现有对局/, /较旧的版本/, /确认清空名单/]) {
    expect(apply.hasAttribute("disabled")).toBe(true);
    await user.click(screen.getByLabelText(text));
  }
  await user.click(apply);
  expect(api.dataPackages.load).toHaveBeenCalledTimes(2);
  await user.click(await button("确认导入"));
  await screen.findByText(/已写入，回滚点/);
  expect(api.dataPackages.load).toHaveBeenLastCalledWith("pkg", "", ["season"], "second", {
    season_mode: "replace", acknowledge_battles: true, acknowledge_removal: true, acknowledge_downgrade: true,
  });
});

it("最新回滚点禁选，选中归档必须经过预览和确认才能删除", async () => {
  const user = mount(
    { cleanup_items: [bundle], cleanup_bytes: bundle.size, cleanup_token: "preview", warnings: [] },
    { cleanup_items: [bundle], cleaned: 1, warnings: [] },
  );
  await user.click(await button("个人备份与历史"));
  expect((await screen.findByLabelText(/选择自动备份/)).hasAttribute("disabled")).toBe(true);
  await user.click(screen.getByLabelText(/选择公共包/));
  await user.click(await button("预览删除 (1)"));
  await screen.findByText(/预计释放 1.0 KiB/);
  await user.click(await button("执行清理"));
  expect(api.dataPackages.cleanup).toHaveBeenCalledTimes(1);
  await user.click(await button("确认永久删除"));
  await waitFor(() => expect(api.dataPackages.cleanup).toHaveBeenLastCalledWith({ ids: ["pkg"] }, "", "preview"));
  await screen.findByText(/已清理 1 个归档/);
});
