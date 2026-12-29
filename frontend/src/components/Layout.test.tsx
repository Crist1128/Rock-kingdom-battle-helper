import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError, api } from "@/lib/api";
import { useAppStore } from "@/store/useAppStore";
import { Layout } from "./Layout";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  useAppStore.getState().setCurrentBattleId(null);
  useAppStore.getState().clearRecentBattles();
});

it.each([
  [404, "战斗不存在：旧局", null],
  [404, "Not Found", "旧局"],
  [503, "数据库正忙", "旧局"],
] as const)("只清理确认不存在的当前对局 %s %s", async (status, detail, expected) => {
  const client = new QueryClient();
  const store = useAppStore.getState();
  store.addRecentBattle({ battle_id: "其他局" });
  store.addRecentBattle({ battle_id: "旧局" });
  vi.spyOn(api.battles, "get").mockRejectedValue(new ApiError(status, { detail }));
  render(<QueryClientProvider client={client}><MemoryRouter><Layout /></MemoryRouter></QueryClientProvider>);
  await waitFor(() => {
    expect(client.getQueryState(["battle", "旧局"])?.status).toBe("error");
    expect(useAppStore.getState().currentBattleId).toBe(expected);
  });
  expect(useAppStore.getState().recentBattles.map(b => b.battle_id))
    .toEqual(expected ? ["旧局", "其他局"] : ["其他局"]);
});
