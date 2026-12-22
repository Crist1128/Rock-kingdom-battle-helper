import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmProvider } from "@/components/ui/confirm";
import { api } from "@/lib/api";
import { SettingsPage } from "./SettingsPage";

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.spyOn(api, "health").mockResolvedValue({ status: "ok" });
  vi.spyOn(api.dataPackages, "status").mockResolvedValue({
    versions: {}, source_versions: {},
    storage: { total_bytes: 0, unmanaged_bytes: 0, free_bytes: 1000, auto_keep: null,
      protected_id: null, by_kind: { public: 0, auto: 0, personal: 0 } },
    counts: { elves: 0 }, schema: "test", modules: { elves: "精灵图鉴" }, history: [],
  });
  vi.spyOn(api.adminDataUpdates, "listRocomJobs").mockResolvedValue([]);
  vi.spyOn(api.adminDataUpdates, "bootstrapStatus").mockRejectedValue(new Error("测试空目录"));
  vi.spyOn(api.recognition, "captureAgentStatus");
  vi.spyOn(api.adminDataUpdates, "checkRocom");
  render(
    <QueryClientProvider client={client}>
      <ConfirmProvider><SettingsPage /></ConfirmProvider>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

afterEach(() => { cleanup(); localStorage.clear(); });

it("默认仅显示离线数据包，不连接截屏或旧维护服务", async () => {
  mount();
  await screen.findByText(/首次使用建议导入完整公共包/);
  expect(screen.queryByText(/爬虫|本地 JSON|维护工具/)).toBeNull();
  expect(api.adminDataUpdates.bootstrapStatus).not.toHaveBeenCalled();
  expect(api.adminDataUpdates.listRocomJobs).not.toHaveBeenCalled();
  expect(api.recognition.captureAgentStatus).not.toHaveBeenCalled();
});

it("维护工具按需加载，切换设置分区后重新隐藏", async () => {
  const user = mount();
  await user.click(screen.getByText("连接与管理"));
  await user.click(screen.getByText("本机维护工具"));
  await screen.findByText("爬虫调试");
  expect(api.adminDataUpdates.checkRocom).not.toHaveBeenCalled();
  expect(api.adminDataUpdates.bootstrapStatus).not.toHaveBeenCalled();
  await user.click(screen.getByText("本地 JSON"));
  expect(api.adminDataUpdates.bootstrapStatus).toHaveBeenCalledTimes(1);
  await user.click(screen.getByText("连接与管理"));
  await user.click(screen.getByText("连接与管理"));
  expect(screen.queryByText("爬虫调试")).toBeNull();
  expect(screen.getByText("本机维护工具")).toBeTruthy();
});
