import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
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
