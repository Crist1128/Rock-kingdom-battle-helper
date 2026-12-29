import type { Bloodline, ResonanceMagic } from "@/types/api";

export interface EnemySlot {
  bloodline?: Bloodline | null;
  elf_id: string;
  active: boolean;
}

export interface SelfSlot extends EnemySlot {
  source_preset_id?: string;
  build_id: string;
}

interface PreparationDraft {
  selfMagic?: ResonanceMagic;
  enemyMagic?: ResonanceMagic;
  selfSlots: SelfSlot[];
  enemySlots: EnemySlot[];
}

const draftPrefix = "rock-pvp-helper.preparation.v1.";
const draftKey = (battleId: string) => draftPrefix + battleId;

export function clearPreparationDrafts() {
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(draftPrefix)) sessionStorage.removeItem(key);
    }
  } catch {
    // 浏览器可能禁用会话存储。
  }
}

export function emptyDraft(): PreparationDraft {
  return {
    selfSlots: Array.from({ length: 6 }, () => ({ build_id: "", elf_id: "", active: false })),
    enemySlots: Array.from({ length: 6 }, () => ({ elf_id: "", active: false })),
  };
}

function validTeam(slots: unknown, self: boolean): boolean {
  return Array.isArray(slots) && slots.length === 6 && slots.every((slot) =>
    slot && typeof slot.elf_id === "string" && typeof slot.active === "boolean"
    && (!slot.active || slot.elf_id)
    && (slot.source_preset_id === undefined || typeof slot.source_preset_id === "string")
    && (!self || (typeof slot.build_id === "string" && Boolean(slot.build_id) === Boolean(slot.elf_id))),
  );
}

export function readDraft(battleId: string): PreparationDraft {
  try {
    const draft = JSON.parse(sessionStorage.getItem(draftKey(battleId)) ?? "null");
    if (validTeam(draft?.selfSlots, true) && validTeam(draft?.enemySlots, false)) {
      return draft;
    }
  } catch {
    // 隐私模式或损坏的草稿不应阻止用户录入。
  }
  return emptyDraft();
}

// 仅在当前标签页暂存槽位和首发。头像与配置详情从当前数据源读取。
export function saveDraft(battleId: string, draft: PreparationDraft | null): boolean {
  try {
    if (draft && (draft.selfMagic || draft.enemyMagic || [...draft.selfSlots, ...draft.enemySlots].some((slot) => slot.elf_id))) {
      sessionStorage.setItem(draftKey(battleId), JSON.stringify(draft));
    } else {
      sessionStorage.removeItem(draftKey(battleId));
    }
    return true;
  } catch {
    return false;
  }
}
