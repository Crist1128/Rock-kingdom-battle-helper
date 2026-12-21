import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { SkillSearchSelect } from "@/components/EntitySearchSelect";
import type { SkillDefinitionOut } from "@/types/api";

vi.mock("@/lib/api", () => ({
  api: {
    elves: { skills: vi.fn(), get: vi.fn() },
    skills: { list: vi.fn(), get: vi.fn() },
  },
}));

const skill = (id: string, name: string): SkillDefinitionOut => ({
  skill_id: id,
  skill_name: name,
  element_type: "fire",
  skill_category: "physical",
  base_power: 75,
  base_energy_cost: 2,
  priority_modifier: 0,
});

function mount(elfId?: string) {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <SkillSearchSelect
        label="技能"
        elfId={elfId}
        resultsMode="focus"
        onChange={onChange}
      />
    </QueryClientProvider>,
  );
  return { onChange, user: userEvent.setup() };
}

afterEach(() => { cleanup(); vi.resetAllMocks(); });

describe("SkillSearchSelect", () => {
  it("空搜索只列可学技能，关键词搜索将可学排在前面并去重，可选池外技能", async () => {
    const known = skill("known", "火花");
    vi.mocked(api.elves.skills).mockResolvedValue([known]);
    vi.mocked(api.skills.list).mockResolvedValue([skill("extra", "借火"), known]);
    const { user, onChange } = mount("elf-fire");
    const input = screen.getByRole("combobox", { name: "技能" });
    await user.click(input);
    await screen.findByText("火花");
    expect(api.skills.list).not.toHaveBeenCalled();
    await user.type(input, "火");
    await screen.findByText("池外技能");
    const options = screen.getAllByRole("option");
    expect(options).toHaveLength(2);
    expect(options[0].textContent).toContain("火花");
    expect(options[0].textContent).not.toContain("池外技能");
    expect(options[1].textContent).toContain("借火");
    await user.click(options[1]);
    expect(onChange).toHaveBeenCalledWith("extra", expect.objectContaining({ skill_name: "借火" }));
  });

  it("没有可学匹配时，回车可选择唯一的全库结果", async () => {
    vi.mocked(api.elves.skills).mockResolvedValue([]);
    vi.mocked(api.skills.list).mockResolvedValue([skill("global", "冷凝")]);
    const { user, onChange } = mount("elf-fire");
    await user.type(screen.getByRole("combobox"), "冷凝");
    await screen.findByRole("option", { name: /冷凝.*池外技能/ });
    await user.keyboard("{Enter}");
    expect(onChange).toHaveBeenCalledWith("global", expect.objectContaining({ skill_name: "冷凝" }));
  });

  it("全库匹配超过一页时仍可选到后面的技能", async () => {
    const first = Array.from({ length: 500 }, (_, i) => skill(String(i), "火" + i));
    vi.mocked(api.elves.skills).mockResolvedValue([]);
    vi.mocked(api.skills.list).mockResolvedValueOnce(first).mockResolvedValueOnce([skill("last", "焰火")]);
    const { user, onChange } = mount("elf-fire");
    await user.type(screen.getByRole("combobox"), "火");
    await user.click(await screen.findByText("焰火", {}, { timeout: 5000 }));
    expect(api.skills.list).toHaveBeenLastCalledWith({ q: "火", limit: 500, offset: 500 });
    expect(onChange).toHaveBeenCalledWith("last", expect.objectContaining({ skill_name: "焰火" }));
  });

  it("使用方向键和回车选技能，然后收起结果面板", async () => {
    vi.mocked(api.skills.list).mockResolvedValue([]);
    vi.mocked(api.elves.skills).mockResolvedValue([skill("fire-1", "吹火")]);
    const { user, onChange } = mount("elf-fire");
    const input = screen.getByRole("combobox", { name: "技能" });
    await user.type(input, "吹火");
    await screen.findByRole("option", { name: /吹火.*威力 75/ });
    await user.keyboard("{ArrowDown}{Enter}");

    expect(onChange).toHaveBeenCalledWith("fire-1", expect.objectContaining({ skill_name: "吹火" }));
    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull());
  });

  it("没有指定精灵时保留全局技能搜索入口", async () => {
    vi.mocked(api.skills.list).mockResolvedValue([skill("global", "冷凝")]);
    const { user } = mount();
    await user.type(screen.getByRole("combobox", { name: "技能" }), "冷凝");

    expect(await screen.findByRole("option", { name: /冷凝/ })).toBeTruthy();
    expect(api.skills.list).toHaveBeenCalledWith({ q: "冷凝", limit: 500, offset: 0 });
    expect(api.elves.skills).not.toHaveBeenCalled();
  });
});
