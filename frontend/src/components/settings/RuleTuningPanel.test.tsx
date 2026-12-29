import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmProvider } from "@/components/ui/confirm";
import { api } from "@/lib/api";
import RuleTuningPanel from "./RuleTuningPanel";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("跨技能保留调整，修改后须重新预览，保存后读取新候选", async () => {
  const user = userEvent.setup();
  const base = { season: "S5", version: "old", fingerprint: "a", skill_count: 2, note: null };
  const next = { ...base, version: "new", fingerprint: "b" };
  vi.spyOn(api.ruleTuning, "versions").mockResolvedValueOnce([base]).mockResolvedValue([next, base]);
  vi.spyOn(api.ruleTuning, "skills").mockImplementation(async v => ({
    tuning: v.version === "new" ? {
      base_season: "S5", base_version: "old", base_fingerprint: "a", note: "平衡调整",
      changes: [
        { skill_id: "fire", branch: null, field: "power", before: 50, after: 60 },
        { skill_id: "ice", branch: "freeze", field: "layers", before: 8, after: 7 },
        { skill_id: "ice", branch: "burst_energy", field: "delta", before: -2, after: -1 },
      ],
    } : null, skills: [
      { skill_id: "fire", name: "吹火", description: "造成物伤", pending: [], parameters: [
        { field: "power", label: "基础威力", branch: null, value: v.version === "new" ? 60 : 50, minimum: 1, maximum: 9999 },
      ] },
      { skill_id: "ice", name: "严霜", description: "冻结", pending: [], parameters: [
        { field: "layers", label: "敌方冻结层数", branch: "freeze", value: v.version === "new" ? 7 : 8, minimum: 1, maximum: 99 },
        { field: "delta", label: "迸发 · 能耗修正", branch: "burst_energy", value: v.version === "new" ? -1 : -2, minimum: -99, maximum: -1 },
      ] },
    ],
  }));
  const result = { fingerprint: "b", differences: [], created: false, already_staged: false };
  vi.spyOn(api.ruleTuning, "preview").mockResolvedValue({ ...result, preview_token: "proof" });
  const save = vi.spyOn(api.ruleTuning, "save").mockResolvedValue({ ...result, created: true, preview_token: null });
  render(<QueryClientProvider client={new QueryClient()}>
    <ConfirmProvider><RuleTuningPanel adminToken="local" /></ConfirmProvider>
  </QueryClientProvider>);
  const power = await screen.findByLabelText("基础威力");
  await user.clear(power);
  await user.type(power, "60");
  await user.type(screen.getByLabelText("搜索技能"), "严霜");
  const layers = screen.getByLabelText("敌方冻结层数");
  await user.clear(layers);
  await user.type(layers, "7");
  const discount = screen.getByLabelText("迸发 · 能耗修正");
  await user.clear(discount);
  await user.type(discount, "-1");
  await user.type(screen.getByLabelText("新版本号"), "new");
  await user.type(screen.getByLabelText("调整依据"), "平衡");
  await user.click(screen.getByText("预览调整"));
  await screen.findByText("预览通过，保存新候选");
  await user.type(screen.getByLabelText("调整依据"), "调整");
  expect(screen.queryByText("预览通过，保存新候选")).toBeNull();
  await user.click(screen.getByText("预览调整"));
  await user.click(await screen.findByText("预览通过，保存新候选"));
  expect(save).toHaveBeenCalledWith(expect.objectContaining({
    base_fingerprint: "a", note: "平衡调整", changes: [
      { skill_id: "fire", branch: null, field: "power", before: 50, after: 60 },
      { skill_id: "ice", branch: "freeze", field: "layers", before: 8, after: 7 },
      { skill_id: "ice", branch: "burst_energy", field: "delta", before: -2, after: -1 },
    ],
  }), "proof", "local");
  await screen.findByDisplayValue("60");
  await screen.findByText("0 个技能 · 0 项调整");
  await user.click(await screen.findByText(/调整了 3 项/));
  await user.click(screen.getByText("严霜 · 敌方冻结层数"));
  await screen.findByDisplayValue("7");
});
