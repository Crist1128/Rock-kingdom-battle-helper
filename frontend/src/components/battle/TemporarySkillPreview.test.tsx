import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { ManualEventDrawer } from "@/components/ManualEventDrawer";
import { useAppStore } from "@/store/useAppStore";
import type { BattleElfStateDict, SkillDefinitionOut } from "@/types/api";
import { SkillDamagePreview } from "./SkillDamagePreview";
import { TemporarySkillPreview } from "./TemporarySkillPreview";

const skill: SkillDefinitionOut = {
  skill_id: "fire", skill_name: "吹火", element_type: "fire", skill_category: "physical",
  base_power: 50, base_energy_cost: 1, priority_modifier: 0,
};

vi.mock("@/components/ui/DialogLayer", () => ({
  DialogLayer: ({ children }: { children: React.ReactNode }) => children,
}));

vi.mock("@/components/EntitySearchSelect", () => ({
  SkillSearchSelect: ({ onChange }: { onChange: (id: string, item: SkillDefinitionOut) => void }) =>
    <button onClick={() => onChange(skill.skill_id, skill)}>选吹火</button>,
}));

afterEach(() => { cleanup(); useAppStore.getState().closeDrawer(); vi.restoreAllMocks(); });

it.each(["skill", "damage"] as const)("怨力打击在 %s 录入单段威力，结束蓄力后不再显示", async (kind) => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["skill", "charge"], { ...skill, skill_id: "charge", skill_name: "怨力打击" });
  client.setQueryData(["effect", "effect_charge_ready"], {});
  client.setQueryData(["timeline", "b"], []);
  client.setQueryData(["rule-preview", "versions"], []);
  const page = (ready: boolean) => <QueryClientProvider client={client}>
    <ManualEventDrawer battleId="b" plannedActionBySide={{ self: { skillId: "charge" } }} state={{
      battle: { battle_id: "b", phase: "battle", turn_number: 2,
        self_active_elf_id: "a", enemy_active_elf_id: "target" },
      elves: [],
      active_effects: ready ? [{ effect_id: "effect_charge_ready", owner_side: "self",
        owner_scope: "elf", owner_elf_id: "a", source_skill_id: "charge", applied_turn: 1,
        category: "action_modifier", instance_id: "ready", battle_id: "b", layers: 1 }] : [],
    }} />
  </QueryClientProvider>;
  useAppStore.getState().openDrawer(kind, "self");
  const { rerender } = render(page(true));
  fireEvent.change(await screen.findByLabelText(/蓄力期间是否受击/), { target: { value: "true" } });
  fireEvent.change(screen.getByLabelText(/敌方单段最终威力/), { target: { value: "110" } });
  expect(screen.getByText("本次威力 110 × 3 = 330")).toBeTruthy();
  rerender(page(false));
  expect(screen.queryByLabelText(/蓄力期间是否受击/)).toBeNull();
});

it("临时虫群按奉献预填最终段数，保留手动修改，补录旧行动读取原来的段数", async () => {
  const state = {
    battle: { battle_id: "b", phase: "battle" as const, turn_number: 1,
      self_active_elf_id: "a", enemy_active_elf_id: "target" },
    elves: [],
    active_effects: [{ effect_id: "effect_dedication_hits", owner_side: "self" as const,
      owner_scope: "side", category: "special_rule", instance_id: "hits", battle_id: "b", layers: 9 }],
  };
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["skill", "swarm"], { ...skill, skill_id: "swarm", skill_name: "虫群",
    raw_description: "造成物伤，1连击，本技能会受奉献影响。" });
  client.setQueryData(["effect", "effect_dedication_hits"], {});
  client.setQueryData(["rule-preview", "versions"], []);
  vi.spyOn(api.battles, "previewSkill").mockResolvedValue({
    slot_id: "v", slot_index: 4, battle_id: "b", side: "self", elf_id: "a", skill_id: "swarm",
    dedication_bonus: { power_add: 180, hit_count_delta: 9, energy_cost_delta: 0, poison_layers: 0, lifesteal_percent: 0 },
    damage_preview: { status: "resolved", current_target: {
      side: "enemy", elf_id: "target", hit_count: 10, status: "calculated",
    }, targets: [] },
  });
  const submit = vi.spyOn(api.battles, "createSkillEvent").mockRejectedValue(new Error("停止试提交"));
  const page = () => render(<QueryClientProvider client={client}>
    <ManualEventDrawer battleId="b" state={state} plannedActionBySide={{ self: { skillId: "swarm" } }} />
  </QueryClientProvider>);
  useAppStore.getState().openDrawer("skill", "self");
  const form = page();
  fireEvent.change(await screen.findByDisplayValue("10"), { target: { value: "6" } });
  fireEvent.click(screen.getByText("提交事件"));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("b", expect.objectContaining({
    hit_count: 6, combo_count_source: "manual_input",
  })));
  form.unmount();
  client.setQueryData(["timeline", "b"], [{ turn_number: 1, events: [{ event: {
    event_id: "old", event_type: "skill_use", actor_side: "self", actor_elf_id: "a",
    skill_id: "swarm", skill_confirmed: true,
    payload_json: JSON.stringify({ skill_runtime: { effective_hit_count: 8 } }),
  } }] }]);
  useAppStore.getState().openDrawer("damage", "self");
  page();
  await screen.findByDisplayValue("8");
  expect(screen.queryByDisplayValue("10")).toBeNull();
});

it("临时技能用真实身份试算场上和场下，改威力不写槽，刷新对局后重新计算", async () => {
  const owner: BattleElfStateDict = { battle_id: "b", side: "self", elf_id: "a", effective_elf_id: "form" };
  const defender: BattleElfStateDict = { battle_id: "b", side: "enemy", elf_id: "target" };
  const bench = [{ ...defender, elf_id: "bench", elf_name: "后备" }];
  const select = vi.fn();
  const save = vi.spyOn(api.battles, "updateSkillSlotRuntime");
  const preview = vi.spyOn(api.battles, "previewSkill").mockImplementation(async (id, data) => ({
    ...skill, ...data, battle_id: id, slot_kind: "preview", slot_id: "v", slot_index: 4,
    static_base_power: 50, current_power: data.power,
    damage_preview: {
      status: "resolved",
      current_target: { ...defender, status: "calculated", total_damage: data.power === 90 ? 160 : 95, damage_percent: 30 },
      targets: [{ ...bench[0], status: "calculated", total_damage: 85, damage_percent: 25 }],
    },
  }));
  const client = new QueryClient();
  const page = (stateUpdatedAt: number) => (
    <QueryClientProvider client={client}>
      <TemporarySkillPreview owner={owner} view={{ defender, bench, onSelect: select, refreshing: false, stateUpdatedAt }}>
        {(slot, view) => <SkillDamagePreview slot={slot} view={view}>详情</SkillDamagePreview>}
      </TemporarySkillPreview>
    </QueryClientProvider>
  );
  const { rerender } = render(page(1));
  fireEvent.click(screen.getByText("预览临时技能"));
  fireEvent.click(screen.getByText("选吹火"));
  await screen.findByText("95 HP");
  expect(preview.mock.calls[0][1]).toEqual({ side: "self", elf_id: "a", skill_id: "fire", power: null });
  fireEvent.mouseEnter(screen.getByText("场下伤害"));
  await screen.findByText("85 HP");
  fireEvent.mouseLeave(screen.getByText("场下伤害"));
  fireEvent.click(screen.getByLabelText("调整技能威力"));
  fireEvent.change(screen.getByLabelText("技能威力"), { target: { value: "90" } });
  fireEvent.click(screen.getByText("试算"));
  await screen.findByText("160 HP");
  expect(save).not.toHaveBeenCalled();
  expect(select).not.toHaveBeenCalled();
  rerender(page(2));
  await screen.findByText("160 HP");
  expect(preview).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByLabelText("选为本回合行动 · 吹火"));
  expect(select).toHaveBeenCalledWith(expect.objectContaining({ skill_id: "fire" }));
});

it("过载回路补录按使用次数关联，威力有差异时未选次数暂停反推", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["skill", "strike"], { ...skill, skill_id: "strike", skill_name: "触底强击" });
  client.setQueryData(["rule-preview", "versions"], []);
  client.setQueryData(["timeline", "b"], [{ turn_number: 2, events: [{ event: {
    event_id: "attack", event_type: "skill_use", actor_side: "self", actor_elf_id: "a",
    skill_id: "strike", skill_confirmed: true,
    payload_json: JSON.stringify({ skill_runtime: { effective_hit_count: 1, live_rule: { uses: [
      { use_index: 1, current_attack: null }, { use_index: 2, current_attack: { mode: "current_add", value: 120 } },
    ] } } }),
  } }] }]);
  const submit = vi.spyOn(api.battles, "createDamageEvent").mockRejectedValue(new Error("停止试提交"));
  useAppStore.getState().openDrawer("damage", "self");
  render(<QueryClientProvider client={client}>
    <ManualEventDrawer battleId="b" plannedActionBySide={{ self: { skillId: "strike" } }} state={{
      battle: { battle_id: "b", phase: "battle", turn_number: 2,
        self_active_elf_id: "a", enemy_active_elf_id: "target" }, elves: [], active_effects: [],
    }} />
  </QueryClientProvider>);
  expect(await screen.findByText(/条件威力未确认，仅保存伤害/)).toBeTruthy();
  expect(screen.getByText("第 2 次 · 威力 +120")).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/本次伤害对应第几次使用/), { target: { value: "2" } });
  expect(screen.queryByText(/条件威力未确认，仅保存伤害/)).toBeNull();
  fireEvent.click(screen.getByText("提交事件"));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("b", expect.objectContaining({
    action_event_id: "attack", skill_use_index: 2, new_action: false,
  })));
});

it("测不准原理三层可以分别录入相同或不同结果", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["skill", "random"], { ...skill, skill_id: "random", skill_name: "测不准原理", skill_category: "status" });
  client.setQueryData(["rule-preview", "versions"], []);
  client.setQueryData(["rule-preview", "live-choices"], [{ skill_id: "random", choices: [1, 2, 3].map(i => ({
    id: "random_" + i, options: ["power", "hits", "energy"].map(id => ({ id, label: id, pending: [] })),
  })) }]);
  const submit = vi.spyOn(api.battles, "createSkillEvent").mockRejectedValue(new Error("停止试提交"));
  useAppStore.getState().openDrawer("skill", "self");
  render(<QueryClientProvider client={client}>
    <ManualEventDrawer battleId="b" plannedActionBySide={{ self: { skillId: "random", kind: "status_skill" } }} state={{
      battle: { battle_id: "b", phase: "battle", turn_number: 1,
        self_active_elf_id: "a", enemy_active_elf_id: "target" }, elves: [], active_effects: [],
    }} />
  </QueryClientProvider>);
  const button = await screen.findByText("提交事件");
  fireEvent.click(screen.getAllByLabelText("hits")[0]);
  fireEvent.click(screen.getAllByLabelText("power")[1]);
  expect(button.hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getAllByLabelText("hits")[2]);
  fireEvent.click(button);
  await waitFor(() => expect(submit).toHaveBeenCalledWith("b", expect.objectContaining({
    choices: ["hits", "power", "hits"].map((option_id, i) => ({ choice_id: "random_" + (i + 1), option_id })),
  })));
});

it("群飞按己方总层数校验，分配不足不能提交", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["skill", "fly"], { ...skill, skill_id: "fly", skill_name: "群飞", skill_category: "status" });
  client.setQueryData(["rule-preview", "live-choices"], [{ skill_id: "fly", choices: [] }]);
  client.setQueryData(["effect", "effect_dedication_hits"], {});
  const submit = vi.spyOn(api.battles, "createSkillEvent").mockRejectedValue(new Error("停止试提交"));
  useAppStore.getState().openDrawer("skill", "self");
  render(<QueryClientProvider client={client}>
    <ManualEventDrawer battleId="b" plannedActionBySide={{ self: { skillId: "fly", kind: "status_skill" } }} state={{
      battle: { battle_id: "b", phase: "battle", turn_number: 1, self_active_elf_id: "a", enemy_active_elf_id: "target" },
      elves: [], active_effects: [{ effect_id: "effect_dedication_hits", owner_side: "self",
        owner_scope: "side", category: "special_rule", instance_id: "hits", battle_id: "b", layers: 4 }],
    }} />
  </QueryClientProvider>);
  const button = await screen.findByText("提交事件");
  fireEvent.change(screen.getByLabelText("威力"), { target: { value: "3" } });
  expect(button.hasAttribute("disabled")).toBe(true);
  fireEvent.change(screen.getByLabelText("中毒"), { target: { value: "1" } });
  fireEvent.click(button);
  await waitFor(() => expect(submit).toHaveBeenCalledWith("b", expect.objectContaining({
    choices: [{ choice_id: "redistribute_power", option_id: "3" }, { choice_id: "redistribute_poison", option_id: "1" }],
  })));
});
