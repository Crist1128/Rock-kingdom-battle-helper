import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { ElfSearchSelect, SkillSearchSelect } from "@/components/EntitySearchSelect";
import type { ElfDefinitionOut, SkillDefinitionOut } from "@/types/api";

vi.mock("@/lib/api", () => ({
  api: {
    elves: { list: vi.fn(), skills: vi.fn(), get: vi.fn() },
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

const elf = (id: string, name: string, elements: string[]): ElfDefinitionOut => ({
  elf_id: id,
  elf_name: name,
  avatar: "",
  element_types_json: JSON.stringify(elements),
  base_hp_talent: 0,
  base_physical_attack_talent: 0,
  base_physical_defense_talent: 0,
  base_magic_attack_talent: 0,
  base_magic_defense_talent: 0,
  base_speed_talent: 0,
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

describe("ElfSearchSelect", () => {
  it("默认保留图鉴顺序，并可用系别标签筛选双系精灵", async () => {
    const orderedElves = [
      elf("001", "晨星", ["fire"]),
      elf("002", "夜影", ["dark"]),
      elf("003", "暮光", ["dark", "ghost"]),
      elf("004", "溪流", ["water"]),
    ];
    vi.mocked(api.elves.list).mockResolvedValue(orderedElves);
    const onChange = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={client}>
        <ElfSearchSelect label="精灵" onChange={onChange} />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("combobox", { name: "精灵" }));
    const options = await screen.findAllByRole("option");
    expect(options.map((option) => option.textContent)).toEqual([
      expect.stringContaining("晨星"),
      expect.stringContaining("夜影"),
      expect.stringContaining("暮光"),
      expect.stringContaining("溪流"),
    ]);
    expect(screen.getByRole("button", { name: "幽系" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "恶系" })).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "恶系" }));
    const darkOptions = screen.getAllByRole("option");
    expect(darkOptions.map((option) => option.textContent)).toEqual([
      expect.stringContaining("夜影"),
      expect.stringContaining("暮光"),
    ]);
    await user.click(screen.getByRole("button", { name: "恶系" }));
    expect(screen.getAllByRole("option")).toHaveLength(4);
    await user.click(screen.getByRole("button", { name: "幽系" }));
    expect(screen.getByRole("option").textContent).toContain("暮光");
    await user.keyboard("{Escape}");
    expect(screen.getAllByRole("option")).toHaveLength(4);
  });

  it("系别下没有匹配时可直接恢复全系搜索，选完后不残留筛选", async () => {
    vi.mocked(api.elves.list).mockResolvedValue([elf("001", "晨星", ["fire"]), elf("002", "夜影", ["dark"])]);
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ElfSearchSelect label="精灵" resultsMode="focus" onChange={vi.fn()} />
      </QueryClientProvider>,
    );
    const input = screen.getByRole("combobox");
    await user.click(input);
    await screen.findByRole("option", { name: /晨星/ });
    await user.click(screen.getByRole("button", { name: "幽系" }));
    await user.click(screen.getByRole("button", { name: "清除系别筛选" }));
    expect(screen.getAllByRole("option")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "恶系" }));
    await user.click(screen.getByRole("option"));
    await user.click(input);
    expect(screen.getAllByRole("option")).toHaveLength(2);
  });
});
