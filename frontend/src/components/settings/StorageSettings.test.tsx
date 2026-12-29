import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { ConfirmProvider } from "@/components/ui/confirm";
import { StorageSettings } from "./StorageSettings";

HTMLDialogElement.prototype.showModal ??= function () { this.open = true; };
HTMLDialogElement.prototype.close ??= function () { this.open = false; };

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("呈现实际数据位置与备份占用，按需打开目录并重新检查", async () => {
  const status = {
    managed: true, can_open: true, database: "用户目录/app.db", assets: "用户目录/rocom",
    database_bytes: 2000, backup_bytes: 4096, archive_bytes: 512, asset_bytes: 100, free_bytes: 88,
  };
  vi.spyOn(api.dataPackages, "storage")
    .mockResolvedValueOnce({ ...status, issues: ["数据库不可写"] })
    .mockResolvedValue({ ...status, issues: [] });
  const open = vi.spyOn(api.dataPackages, "openStorage").mockResolvedValue(undefined);
  render(<QueryClientProvider client={new QueryClient()}>
    <StorageSettings token="local" />
  </QueryClientProvider>);
  await screen.findByText("数据库不可写");
  expect(screen.getByText(status.database)).toBeTruthy();
  expect(screen.getByText("4.0 KB")).toBeTruthy();
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("打开数据文件夹"));
  await waitFor(() => expect(open).toHaveBeenCalledWith("local"));
  fireEvent.click(screen.getByText("重新检查"));
  await screen.findByText("数据库正常");
  expect(screen.queryByText("数据库不可写")).toBeNull();
});

it("手动预览，未匹配的旧库不可选，二次确认后只回收已选资源", async () => {
  vi.spyOn(api.dataPackages, "storage").mockResolvedValue({
    managed: true, can_open: true, database: "用户目录/app.db", assets: "用户目录/rocom",
    database_bytes: 2000, backup_bytes: 4096, archive_bytes: 512, asset_bytes: 100, free_bytes: 88,
    issues: [], legacy_available: true,
  });
  const legacy = vi.spyOn(api.dataPackages, "legacy").mockResolvedValueOnce({
    directory: "旧目录", preview_token: "test", recycled: null,
    groups: [
      { group: "database", files: [], size: 0, skipped: 1, reason: "旧库已改动" },
      { group: "rocom", files: ["rocom/头像.png"], size: 6000, skipped: 0, reason: "" },
    ],
  }).mockResolvedValue({ directory: "旧目录", preview_token: null, recycled: "资料-示例", groups: [] });
  render(<QueryClientProvider client={new QueryClient()}>
    <ConfirmProvider><StorageSettings token="local" /></ConfirmProvider>
  </QueryClientProvider>);
  fireEvent.click(await screen.findByText("预览清理"));
  await screen.findByText("旧库已改动");
  expect(screen.getByLabelText("旧数据库及日志").hasAttribute("disabled")).toBe(true);
  expect(screen.queryByText("移入回收站")).toBeNull();
  fireEvent.click(screen.getByLabelText("旧图鉴与识别资源"));
  fireEvent.click(screen.getByText("移入回收站"));
  expect(legacy).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("确认移入回收站"));
  await screen.findByText(/已移入 Windows 回收站/);
  expect(legacy).toHaveBeenLastCalledWith("local", { groups: ["rocom"], preview_token: "test" });
});
