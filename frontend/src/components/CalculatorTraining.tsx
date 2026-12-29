import { RotateCcw } from "lucide-react";
import { SelfNaturePicker } from "@/components/battle/SelfNaturePicker";
import { EMPTY_TALENTS, STAT_KEYS, TalentGrid } from "@/components/battle/TalentGrid";
import { Button } from "@/components/ui/button";
import type { DamageCalculatorTalentInput, ElfDefinitionOut, NatureDefinitionOut } from "@/types/api";

type StatKey = (typeof STAT_KEYS)[number];

export function hasAnyPositiveTalent(talents: DamageCalculatorTalentInput): boolean {
  return STAT_KEYS.some((key) => Number(talents[key] ?? 0) > 0);
}

function mainAttackStat(elf?: ElfDefinitionOut | null, negativeStat?: string | null): StatKey {
  const physical = elf?.base_physical_attack_talent ?? 0;
  const magic = elf?.base_magic_attack_talent ?? 0;
  if (negativeStat === "physical_attack") return "magic_attack";
  if (negativeStat === "magic_attack") return "physical_attack";
  return physical >= magic ? "physical_attack" : "magic_attack";
}

function strongerDefenseStat(elf?: ElfDefinitionOut | null, negativeStat?: string | null): StatKey {
  const physical = elf?.base_physical_defense_talent ?? 0;
  const magic = elf?.base_magic_defense_talent ?? 0;
  if (negativeStat === "physical_defense") return "magic_defense";
  if (negativeStat === "magic_defense") return "physical_defense";
  return physical >= magic ? "physical_defense" : "magic_defense";
}

export function defaultTalentsForNature(
  nature: { positive_stat: string; negative_stat: string },
  elf?: ElfDefinitionOut | null,
): DamageCalculatorTalentInput {
  const talents: DamageCalculatorTalentInput = { ...EMPTY_TALENTS, hp: 10 };
  const add = (key: StatKey) => {
    if (key !== nature.negative_stat) talents[key] = 10;
  };
  const mainAttack = mainAttackStat(elf, nature.negative_stat);
  const defense = strongerDefenseStat(elf, nature.negative_stat);

  if (nature.positive_stat === "hp") {
    if (nature.negative_stat === "physical_attack" || nature.negative_stat === "magic_attack") {
      add("physical_defense");
      add("magic_defense");
    } else if (nature.negative_stat === "physical_defense") {
      add("magic_defense");
      add(mainAttack);
    } else if (nature.negative_stat === "magic_defense") {
      add("physical_defense");
      add(mainAttack);
    } else {
      add(mainAttack);
      add(defense);
    }
  } else if (nature.positive_stat === "speed") {
    add("speed");
    add(mainAttack);
  } else if (nature.positive_stat === "physical_attack" || nature.positive_stat === "magic_attack") {
    add(nature.positive_stat as StatKey);
    add((elf?.base_speed_talent ?? 0) >= 110 ? "speed" : defense);
  } else if (nature.positive_stat === "physical_defense" || nature.positive_stat === "magic_defense") {
    add(nature.positive_stat as StatKey);
    add(mainAttack);
  } else {
    add(mainAttack);
    add((elf?.base_speed_talent ?? 0) >= 110 ? "speed" : defense);
  }

  return talents;
}

export function CalculatorTraining({
  natures, natureId, talents, onNatureChange, onTalentChange,
}: {
  natures: NatureDefinitionOut[];
  natureId: string;
  talents: DamageCalculatorTalentInput;
  onNatureChange: (value: string) => void;
  onTalentChange: (key: StatKey, value: number) => void;
}) {
  const selected = natures.some(n => n.nature_id === natureId);
  return (
    <div className="space-y-4 text-sm font-medium">
      {natures.length ? (
        <SelfNaturePicker key={natureId} natures={natures} value={natureId}
          onChange={(id) => { if (id !== natureId) onNatureChange(id); }} />
      ) : <p className="text-xs text-muted-foreground">暂无性格数据，请检查资料包。</p>}
      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-1">
          <span>个体资质</span>
          <Button type="button" variant="ghost" size="sm" disabled={!selected}
            className="h-7 px-1 text-xs text-primary" onClick={() => onNatureChange(natureId)}>
            <RotateCcw size={13} />按性格重置资质
          </Button>
        </div>
        <div className="px-1.5">
          <TalentGrid values={{ ...EMPTY_TALENTS, ...talents }} onChange={onTalentChange} />
        </div>
        <p className="text-xs font-normal text-muted-foreground">点击切换 0 / 10，点箭头细调。更换性格会重新分配资质。</p>
      </div>
    </div>
  );
}
