import type { ElfDefinitionOut } from "@/types/api";

export function initialLevel(elf: ElfDefinitionOut) {
  return elf.ability?.name === "恶龙的奢望" ? 99 : 60;
}

export function LevelField({ value, onChange, fixedPanel = false }: {
  value: number;
  onChange: (level: number) => void;
  fixedPanel?: boolean;
}) {
  return (
    <label className="flex flex-wrap items-center gap-2 text-xs font-medium">
      实际等级
      <select className="h-9 rounded-lg border bg-background px-2 text-sm tabular-nums" value={value}
        onChange={event => onChange(Number(event.target.value))}>
        {Array.from({ length: 99 }, (_, i) => 99 - i).map(level =>
          <option key={level} value={level}>{level} 级</option>)}
      </select>
      {fixedPanel && <span className="font-normal text-muted-foreground">面板固定，等级只影响系数与特性</span>}
    </label>
  );
}
