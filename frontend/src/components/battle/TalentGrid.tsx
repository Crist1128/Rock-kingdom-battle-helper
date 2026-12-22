import { ChevronDown } from "lucide-react";
import { Select } from "@/components/ui/select";
import { cn, statName } from "@/lib/utils";
import type { IndividualTalentInput } from "@/types/api";

export const EMPTY_TALENTS: IndividualTalentInput = {
  hp: 0,
  physical_attack: 0,
  physical_defense: 0,
  magic_attack: 0,
  magic_defense: 0,
  speed: 0,
};

export const STAT_KEYS = [
  "hp",
  "physical_attack",
  "physical_defense",
  "magic_attack",
  "magic_defense",
  "speed",
] as const;

const TALENT_OPTIONS = [0, 7, 8, 9, 10] as const;

export function TalentGrid({ values, onChange }: {
  values: IndividualTalentInput;
  onChange: (stat: keyof IndividualTalentInput, value: number) => void;
}) {
  return (
    <div role="group" aria-label="资质加点" className="-mx-1.5 grid grid-cols-3 gap-1">
      {STAT_KEYS.map((stat) => {
        const name = statName(stat);
        const value = values[stat];
        const next = value === 10 ? 0 : 10;
        return (
          <div
            key={stat}
            className={cn(
              "flex min-w-0 overflow-hidden rounded-lg border text-xs transition-colors focus-within:ring-2 focus-within:ring-ring/60",
              value > 0 ? "border-primary/40 bg-primary/10" : "bg-card/80",
            )}
          >
            <button
              type="button"
              aria-label={`${name}资质快捷切换`}
              aria-pressed={value === 10}
              title={`${name}资质设为 ${next}`}
              className="flex h-9 min-w-0 flex-1 items-center justify-center gap-0.5 whitespace-nowrap hover:bg-primary/10 focus-visible:bg-primary/15 focus-visible:outline-none"
              onClick={() => onChange(stat, next)}
            >
              {name}
              <span className={cn("font-num font-bold", value > 0 ? "text-primary" : "text-muted-foreground")}>
                {value}
              </span>
            </button>
            <span className="relative grid w-5 shrink-0 place-items-center border-l border-border/70 hover:bg-primary/15 focus-within:bg-primary/15">
              <ChevronDown className="pointer-events-none h-3.5 w-3.5" aria-hidden="true" />
              <Select
                aria-label={`${name}资质数值`}
                className="absolute inset-0 h-full min-w-0 cursor-pointer border-0 p-0 opacity-0 disabled:opacity-0"
                value={value}
                onChange={(event) => onChange(stat, Number(event.target.value))}
              >
                {value > 0 && value < 7 && <option value={value}>{value}</option>}
                {TALENT_OPTIONS.map((option) => (
                  <option key={option} value={option}>{option}</option>
                ))}
              </Select>
            </span>
          </div>
        );
      })}
    </div>
  );
}
