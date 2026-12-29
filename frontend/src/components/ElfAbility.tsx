import type { ElfAbilityInfo } from "@/types/api";

export function ElfAbility({ ability }: { ability?: ElfAbilityInfo | null }) {
  if (!ability?.name && !ability?.description) return null;
  return (
    <div className="my-1 break-words text-xs leading-5 text-muted-foreground">
      <span className="mr-1.5 inline-block rounded bg-primary/10 px-1.5 font-medium text-primary">
        特性{ability.name && ` · ${ability.name}`}
      </span>
      {ability.description}
    </div>
  );
}
