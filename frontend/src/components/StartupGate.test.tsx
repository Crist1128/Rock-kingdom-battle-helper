import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { StartupGate } from "./StartupGate";

const progress = {
  status: "starting" as const, stage: "正在迁移本地资料", percent: 50,
  copied_bytes: 1024 ** 2, total_bytes: 2 * 1024 ** 2, error: null,
};
const ready = { ...progress, status: "ready" as const, percent: 100 };

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("连接期不虚报百分比，迁移时显示复制量，就绪前不挂载业务页面", async () => {
  vi.useFakeTimers();
  const page = vi.fn(() => <div>工作台</div>);
  const Page = page;
  vi.spyOn(api, "startup").mockResolvedValueOnce({ status: "connecting" })
    .mockResolvedValueOnce(progress).mockResolvedValue(ready);
  await act(async () => { render(<StartupGate><Page /></StartupGate>); });
  expect(screen.getByRole("progressbar").hasAttribute("aria-valuenow")).toBe(false);
  await act(async () => { await vi.advanceTimersByTimeAsync(610); });
  expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("50");
  expect(screen.getByText("1.0 / 2.0 MiB")).toBeTruthy();
  expect(page).not.toHaveBeenCalled();
  await act(async () => { await vi.advanceTimersByTimeAsync(610); });
  expect(screen.getByText("工作台")).toBeTruthy();
  expect(page).toHaveBeenCalledOnce();
});

it("启动失败展示具体步骤，手动重试后再放行", async () => {
  vi.spyOn(api, "startup").mockResolvedValueOnce({
    ...progress, status: "failed", error: "磁盘空间不足",
  }).mockResolvedValue(ready);
  const retry = vi.spyOn(api, "retryStartup").mockResolvedValue(progress);
  render(<StartupGate>工作台</StartupGate>);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("磁盘空间不足");
  expect(alert.textContent).toContain(progress.stage);
  expect(screen.queryByText("工作台")).toBeNull();
  fireEvent.click(screen.getByText("重新尝试启动"));
  expect(await screen.findByText("工作台")).toBeTruthy();
  expect(retry).toHaveBeenCalledOnce();
});

it("已迁移用户可以定位到清理设置，关闭后不重复提示", async () => {
  localStorage.clear();
  vi.spyOn(api, "startup").mockResolvedValue({ ...ready, legacy_available: true });
  const first = render(<StartupGate>工作台</StartupGate>);
  expect((await screen.findByText("查看旧数据")).getAttribute("href")).toBe("/settings#storage");
  fireEvent.click(screen.getByText("知道了"));
  first.unmount();
  render(<StartupGate>工作台</StartupGate>);
  await screen.findByText("工作台");
  expect(screen.queryByText("查看旧数据")).toBeNull();
  localStorage.clear();
});

it("迁移提示在就绪后自动消失，悬停和键盘操作期间保留", async () => {
  localStorage.clear();
  vi.useFakeTimers();
  vi.spyOn(api, "startup").mockResolvedValue({ ...ready, legacy_available: true });
  await act(async () => { render(<StartupGate>工作台</StartupGate>); });
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const notice = screen.getByRole("status");
  fireEvent.mouseEnter(notice);
  await advance(9000);
  fireEvent.focus(screen.getByText("知道了"));
  fireEvent.mouseLeave(notice);
  await advance(9000);
  fireEvent.blur(screen.getByText("知道了"));
  await advance(7999);
  expect(screen.getByText("查看旧数据")).toBeTruthy();
  await advance(1);
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.getByText("工作台")).toBeTruthy();
  localStorage.clear();
});
