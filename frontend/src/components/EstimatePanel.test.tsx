import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
