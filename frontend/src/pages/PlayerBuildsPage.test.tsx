import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmProvider } from "@/components/ui/confirm";
import { api } from "@/lib/api";
import { PlayerBuildsPage } from "./PlayerBuildsPage";

vi.mock("@/lib/api", async (importOriginal) => ({
  ApiError: (await importOriginal<typeof import("@/lib/api")>()).ApiError,
  api: {
    elves: { get: async (id: string) => ({
      elf_id: id, elf_name: id, element_types_json: id === "甲" ? '["未知","earth","wing"]' : '["幽系"]',
    }) },
    playerBuilds: { list: async () => [], create: vi.fn() },
    natures: { list: async () => [
      { nature_id: "strong", nature_name: "固执", positive_stat: "physical_attack", negative_stat: "magic_attack" },
      { nature_id: "fast", nature_name: "开朗", positive_stat: "speed", negative_stat: "magic_attack" },
    ].map(nature => ({ ...nature, positive_multiplier: 1.2, negative_multiplier: 0.9 })) },
    teamPresets: { list: async () => [] },
  },
}));

type SearchProps = { label: string; onChange: (id: string) => void };
vi.mock("@/components/EntitySearchSelect", () => ({
  ElfSearchSelect: ({ onChange }: SearchProps) => (
    <select aria-label="精灵" onChange={(e) => onChange(e.target.value)}>
      <option /><option>甲</option><option>乙</option>
    </select>
  ),
  SkillSearchSelect: ({ label, onChange }: SearchProps) => (
    <button type="button" onClick={() => onChange(label)}>{label}</button>
  ),
}));

afterEach(cleanup);

it("单只配置选宠即显示本系，换宠清除上次选择，恢复本系后仍能改选并保存", async () => {
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><ConfirmProvider><PlayerBuildsPage /></ConfirmProvider></QueryClientProvider>);
  const choose = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  expect(screen.queryByLabelText("血脉")).toBeNull();
  choose("精灵", "甲");
  expect((await screen.findByLabelText("血脉") as HTMLSelectElement).value).toBe("地");
  choose("血脉", "污染");
  choose("精灵", "乙");
  await screen.findByText("已选择：乙");
  choose("血脉", "火");
  choose("血脉", "");
  expect((screen.getByLabelText("血脉") as HTMLSelectElement).value).toBe("幽灵");
  choose("血脉", "首领");
  fireEvent.click(screen.getByRole("button", { name: "速度 ↑" }));
  expect(screen.queryByText("固执")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "开朗，加速度减魔攻" }));
  expect(screen.getByText("速度 +20%")).toBeTruthy();
  expect(screen.getByText("魔攻 -10%")).toBeTruthy();
  const hp = screen.getByLabelText("生命资质快捷切换");
  const speed = screen.getByLabelText("速度资质数值") as HTMLSelectElement;
  expect(Array.from(speed.options, (option) => option.value)).toEqual(["0", "7", "8", "9", "10"]);
  fireEvent.click(hp);
  expect(hp.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(hp);
  expect(hp.getAttribute("aria-pressed")).toBe("false");
  choose("物攻资质数值", "7");
  fireEvent.click(screen.getByLabelText("物攻资质快捷切换"));
  choose("速度资质数值", "9");
  expect(api.playerBuilds.create).not.toHaveBeenCalled();
  for (let i = 1; i <= 4; i++) fireEvent.click(screen.getByText(`技能槽 ${i}`));
  vi.mocked(api.playerBuilds.create).mockRejectedValueOnce(new Error("[SQLITE_READONLY] 请检查读写权限"));
  fireEvent.click(screen.getByText("保存配置"));
  expect((await screen.findByRole("alert")).textContent).toContain("SQLITE_READONLY");
  expect(speed.value).toBe("9");
  fireEvent.click(screen.getByText("保存配置"));
  await waitFor(() => expect(api.playerBuilds.create).toHaveBeenCalledWith(
    expect.objectContaining({
      elf_id: "乙", bloodline: "首领", nature_id: "fast",
      individual_talent_distribution: {
        hp: 0, physical_attack: 10, physical_defense: 0, magic_attack: 0, magic_defense: 0, speed: 9,
      },
    }),
  ));
  await waitFor(() => expect(speed.value).toBe("0"));
  expect(screen.queryByRole("alert")).toBeNull();
});
