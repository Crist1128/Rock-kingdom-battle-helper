import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { BattleTimelineTurnOut } from "@/types/api";
import { EventTimeline } from "./EventTimeline";

afterEach(cleanup);

it("日志与时间线读取冻结的魔力明细，并忽略作废扣心", () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  const events = [false, true].map((is_voided) => ({
    event: {
      event_id: String(is_voided), battle_id: "match", turn_number: 1, event_type: "damage",
      skill_confirmed: true, manual_override: true, source: "manual_input", is_voided,
      payload_json: JSON.stringify({ skill_use_index: 2, hit_index: 1, damage_dealt: 67, mana_losses: [{
        side: "enemy", amount: 1, base: 1, victim_modifier: -1, attacker_modifier: 1,
        attacker_trait: "付给恶魔的赎价",
      }] }),
    },
    detail: {},
  }));
  client.setQueryData<BattleTimelineTurnOut[]>(["timeline", "match"], [{ turn_number: 1, events }]);
  const view = (compact: boolean) => <QueryClientProvider client={client}>
    <EventTimeline battleId="match" compact={compact} />
  </QueryClientProvider>;
  const { rerender } = render(view(true));
  expect(screen.getByText("敌方魔力 −1")).toBeTruthy();
  expect(screen.getByText("第 2 次使用 · 第 1 段 · 67 HP")).toBeTruthy();
  rerender(view(false));
  expect(screen.getByText("第 2 次使用 · 第 1 段 · 67 HP")).toBeTruthy();
  expect(screen.getByText("基础 1 · 诈死 −1 · 付给恶魔的赎价 +1")).toBeTruthy();
});
