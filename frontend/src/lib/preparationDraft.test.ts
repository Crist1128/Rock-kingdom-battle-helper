import { beforeEach, describe, expect, it, vi } from "vitest";

import { emptyDraft, readDraft, saveDraft } from "@/lib/preparationDraft";

const storage = new Map<string, string>();
const fakeStorage = {
  getItem: (key: string) => storage.get(key) ?? null,
  setItem: (key: string, value: string) => storage.set(key, value),
  removeItem: (key: string) => storage.delete(key),
};

beforeEach(() => {
  storage.clear();
  vi.stubGlobal("sessionStorage", fakeStorage);
});

describe("preparation drafts", () => {
  it("按对局隔离并恢复双方槽位和首发", () => {
    const draft = emptyDraft();
    draft.selfSlots[1] = { build_id: "build-2", elf_id: "elf-2", active: true };
    draft.enemySlots[5] = { elf_id: "elf-5", active: true };

    expect(saveDraft("battle-a", draft)).toBe(true);
    expect(readDraft("battle-a")).toEqual(draft);
    expect(readDraft("battle-b")).toEqual(emptyDraft());
  });

  it("忽略损坏草稿和不完整槽位，清空时删除记录", () => {
    saveDraft("battle-a", emptyDraft());
    expect(storage.size).toBe(0);

    const key = "rock-pvp-helper.preparation.v1.battle-a";
    storage.set(key, "{broken");
    expect(readDraft("battle-a")).toEqual(emptyDraft());

    const draft = emptyDraft();
    draft.enemySlots[0] = { elf_id: "elf-1", active: true };
    saveDraft("battle-a", draft);
    saveDraft("battle-a", null);
    expect(storage.has(key)).toBe(false);
  });

  it("浏览器禁用 sessionStorage 时不阻断阵容录入", () => {
    vi.stubGlobal("sessionStorage", {
      getItem: () => { throw new Error("blocked"); },
      setItem: () => { throw new Error("blocked"); },
      removeItem: () => { throw new Error("blocked"); },
    });
    expect(saveDraft("battle-a", emptyDraft())).toBe(false);
    expect(readDraft("battle-a")).toEqual(emptyDraft());
  });
});
