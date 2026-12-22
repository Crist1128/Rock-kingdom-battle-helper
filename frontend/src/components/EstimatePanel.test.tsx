import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EstimatePanel } from "@/components/EstimatePanel";
import { api } from "@/lib/api";
import type { EnemyPanelEstimateOut, NatureDefinitionOut } from "@/types/api";

vi.mock("@/lib/api", () => ({
  api: {
    estimates: {
      get: vi.fn(),
      evidence: vi.fn(),
      updateDefaultConfig: vi.fn(),
    },
    natures: { list: vi.fn() },
  },
}));

const estimate: EnemyPanelEstimateOut = {
  estimate_id: "estimate-1",
  battle_id: "battle-1",
  battle_elf_state_id: "state-1",
  elf_id: "enemy-1",
  stat_constraints: {},
  confidence: {},
  unknown_factors: [],
  confirmed_skill_ids: [],
  evidence_summary: [],
};

const nature: NatureDefinitionOut = {
  nature_id: "hp-plus-magic-minus",
  nature_name: "生命优先",
  positive_stat: "hp",
  positive_multiplier: 1.1,
  negative_stat: "magic_attack",
  negative_multiplier: 0.9,
  neutral_multiplier: 1,
};

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <EstimatePanel battleId="battle-1" elfId="enemy-1" />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("EstimatePanel", () => {
  it("六项资质的快捷切换和独立下拉互不干扰，按最终选择自动保存", async () => {
    const user = userEvent.setup();
    const talents = { hp: 10, physical_attack: 0, physical_defense: 0, magic_attack: 10, magic_defense: 0, speed: 10 };
    const initial = {
      ...estimate,
      default_config: { nature_id: nature.nature_id, individual_talent_distribution: talents },
    };
    vi.mocked(api.estimates.get).mockResolvedValue(initial);
    vi.mocked(api.natures.list).mockResolvedValue([nature]);
    vi.mocked(api.estimates.updateDefaultConfig).mockImplementation(async (_, __, payload) => {
      const saved = { ...initial, default_config: { ...payload } };
      vi.mocked(api.estimates.get).mockResolvedValue(saved);
      return saved;
    });
    mount();

    await screen.findByText(/当前：生命优先/);
    const grid = within(screen.getByRole("group", { name: "资质加点" }));
    const selects = grid.getAllByRole<HTMLSelectElement>("combobox");
    expect(selects).toHaveLength(6);
    for (const select of selects) {
      expect(Array.from(select.options, (option) => option.value)).toEqual(["0", "7", "8", "9", "10"]);
    }
    const button = grid.getByRole("button", { name: "生命资质快捷切换" });
    const dropdown = grid.getByRole<HTMLSelectElement>("combobox", { name: "生命资质数值" });
    await user.click(button);
    expect(dropdown.value).toBe("0");
    await user.click(dropdown);
    expect(dropdown.value).toBe("0");
    await user.selectOptions(dropdown, "7");
    expect(button.textContent).toBe("生命7");
    await user.click(button);
    expect(dropdown.value).toBe("10");
    await user.selectOptions(dropdown, "9");
    expect(button.textContent).toBe("生命9");
    await waitFor(() => expect(api.estimates.updateDefaultConfig).toHaveBeenCalledWith(
      "battle-1", "enemy-1", {
        preset: "custom_manual_talents",
        nature_id: nature.nature_id,
        individual_talent_distribution: { ...talents, hp: 9 },
      },
    ));
  });

  it("选择符合条件的性格后自动保存并刷新理论伤害", async () => {
    vi.mocked(api.estimates.get).mockResolvedValue(estimate);
    vi.mocked(api.estimates.evidence).mockResolvedValue([]);
    vi.mocked(api.estimates.updateDefaultConfig).mockResolvedValue({
      ...estimate,
      default_config: {
        preset: "custom_auto_talents",
        nature_id: nature.nature_id,
      },
    });
    vi.mocked(api.natures.list).mockResolvedValue([nature]);
    mount();

    await screen.findByText("生命+ 性格");
    fireEvent.click(screen.getByText("生命+ 性格"));
    fireEvent.click(screen.getByRole("button", { name: /生命优先/ }));

    await waitFor(() => expect(api.estimates.updateDefaultConfig).toHaveBeenCalledTimes(1), {
      timeout: 1800,
    });
    expect(api.estimates.updateDefaultConfig).toHaveBeenCalledWith("battle-1", "enemy-1", expect.objectContaining({
      preset: "custom_auto_talents",
      nature_id: nature.nature_id,
    }));
    expect(screen.queryByRole("button", { name: "保存默认配置" })).toBeNull();
  });
});
