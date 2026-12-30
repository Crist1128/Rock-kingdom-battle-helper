import { useEffect, useId, useMemo, useRef, useState } from "react";
import { skipToken, useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { api } from "@/lib/api";
import { buildEffectLayerSummary } from "@/lib/effectLayerSummary";
import type { EffectDefinitionOut, ElfDefinitionOut, PlayerElfBuildOut, SkillDefinitionOut } from "@/types/api";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AvatarImage } from "@/components/ui/avatar";
import { ElementTypeChip } from "@/components/ElementTypeChip";
import { SkillIcon } from "@/components/SkillIcon";
import { effectIconUrl } from "@/lib/effectIcon";
import {
  canonicalElementType, cn, compactId, effectCategoryName, elementTypeName, elementTypeNames,
  elfElementTypes, filterDevElves, ownerScopeName, parseElementTypes, skillCategoryName,
} from "@/lib/utils";

const ELEMENT_FILTERS = [
  "normal", "grass", "fire", "water", "light", "earth", "ice", "dragon", "electric",
  "poison", "bug", "fighting", "wing", "cute", "ghost", "dark", "mechanical", "illusion",
];

interface BaseProps<T> {
  label: string;
  value?: string | null;
  onChange: (id: string, item: T) => void;
  placeholder?: string;
  resultsMode?: "always" | "focus";
}

interface SkillSearchSelectProps extends BaseProps<SkillDefinitionOut> {
  elfId?: string | null;
}

export function ElfSearchSelect(props: BaseProps<ElfDefinitionOut>) {
  return (
    <SearchSelect
      {...props}
      placeholder={props.placeholder ?? "搜索精灵名称"}
      listKey={["elves"]}
      detailKey="elf"
      getDetail={api.elves.get}
      search={async (q) => {
        const data: ElfDefinitionOut[] = [];
        const limit = 500;
        for (let offset = 0; ; offset += limit) {
          const page = await api.elves.list({ q, limit, offset });
          data.push(...page);
          if (page.length < limit) break;
        }
        const filtered = filterDevElves(data);
        return filtered.length ? filtered : data;
      }}
      filterOptions={[{ value: "all", label: "全部系别" }, ...ELEMENT_FILTERS.map((type) => ({
        value: type,
        label: elementTypeName(type),
      }))]}
      filterItems={(elves, selectedType) => selectedType === "all"
        ? elves
        : elves.filter((elf) => elfElementTypes(elf).some((type) => canonicalElementType(type) === selectedType))}
      getId={(elf) => elf.elf_id}
      getName={(elf) => elf.elf_name}
      emptyText="没有匹配精灵"
      renderItem={(elf) => (
        <>
          <AvatarImage src={elf.avatar} alt="" fallback={elf.elf_name} className="h-9 w-9" />
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">{elf.elf_name}</span>
            <span className="block truncate text-xs text-muted-foreground">
              {elementTypeNames(elfElementTypes(elf))} · 速度种族 {elf.base_speed_talent}
            </span>
          </span>
          {elf.data_version === "dev" && <Badge variant="warning">开发数据</Badge>}
        </>
      )}
      renderSelected={(elf) => (
        <span className="inline-flex min-w-0 items-center gap-1.5 truncate">
          <AvatarImage src={elf.avatar} alt="" fallback={elf.elf_name} className="h-5 w-5 rounded-md" />
          <span className="truncate">{elf.elf_name}</span>
        </span>
      )}
    />
  );
}

export function BuildSearchSelect({ builds, ...props }: BaseProps<PlayerElfBuildOut> & {
  builds: PlayerElfBuildOut[];
}) {
  return (
    <SearchSelect<PlayerElfBuildOut>
      {...props}
      placeholder="搜索精灵、配置名或血脉"
      listKey={["player-builds"]}
      detailKey="player-build"
      getDetail={api.playerBuilds.get}
      localItems={builds}
      filterItems={(items, _, query) => !query ? items : items.filter((build) =>
        [build.elf_name, build.build_name, build.bloodline, build.elf_id]
          .some((text) => text?.toLowerCase().includes(query.toLowerCase())))}
      getId={(build) => build.build_id}
      getName={(build) => build.build_name || build.elf_name || compactId(build.elf_id)}
      emptyText={builds.length ? "没有匹配配置" : "请先在己方配置页新建配置"}
      renderItem={(build) => {
        const name = build.elf_name || compactId(build.elf_id);
        return <>
          <AvatarImage src={build.avatar} alt="" fallback={name} className="h-10 w-10 shrink-0" />
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">{name} {build.build_name && `· ${build.build_name}`}</span>
            <span className="block truncate text-xs text-muted-foreground">
              {elementTypeNames(parseElementTypes(build.element_types_json))} · {build.bloodline}血脉 · {build.level ?? 60} 级
            </span>
          </span>
          {build.is_default && <Badge variant="outline">默认</Badge>}
        </>;
      }}
    />
  );
}

type SkillOption = SkillDefinitionOut & { outsidePool?: boolean };

async function matchingSkills(q: string, elfId?: string | null) {
  const matches: SkillDefinitionOut[] = [];
  const limit = 500;
  while (true) {
    const params = { q, limit, offset: matches.length };
    const page = await (elfId ? api.elves.skills(elfId, params) : api.skills.list(params));
    matches.push(...page);
    if (page.length < limit) return matches;
  }
}

async function skillOptions(q: string, elfId?: string | null): Promise<SkillOption[]> {
  if (!elfId) return q ? matchingSkills(q) : api.skills.list({ q, limit: 100 });
  if (!q) return matchingSkills(q, elfId);
  const [learnable, all] = await Promise.all([matchingSkills(q, elfId), matchingSkills(q)]);
  const known = new Set(learnable.map((skill) => skill.skill_id));
  const extra = all.filter((skill) => !known.has(skill.skill_id));
  return [...learnable, ...extra.map((skill) => ({ ...skill, outsidePool: true }))];
}

export function SkillSearchSelect({ elfId, ...props }: SkillSearchSelectProps) {
  return (
    <SearchSelect<SkillOption>
      {...props}
      placeholder={props.placeholder ?? (elfId ? "可学优先，输入名称搜全部技能" : "搜索全部技能")}
      listKey={["skills", elfId || null]}
      detailKey="skill"
      getDetail={api.skills.get}
      search={(q) => skillOptions(q, elfId)}
      getId={(skill) => skill.skill_id}
      getName={(skill) => skill.skill_name}
      emptyText="没有匹配技能"
      renderItem={(skill) => (
        <span className="grid min-w-0 flex-1 grid-cols-[2rem_minmax(0,1fr)_auto] items-center gap-2">
          <SkillIcon src={skill.skill_icon} name={skill.skill_name} alt="" className="h-8 w-8" />
          <span className="min-w-0">
            <span className="flex min-w-0 items-center gap-1 text-sm font-semibold">
              <span className="truncate">{skill.skill_name}</span>
              {skill.outsidePool && <span className="shrink-0 rounded bg-warning/10 px-1 text-[10px] font-medium text-warning">池外技能</span>}
            </span>
            <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <ElementTypeChip type={skill.element_type} className="text-[11px]" />
              <span className="border-l pl-1.5">{skillCategoryName(skill.skill_category)}</span>
            </span>
          </span>
          <span className="flex shrink-0 divide-x rounded-md bg-card/80 py-1 text-[11px] text-muted-foreground tabular-nums">
            {skill.base_power != null && <span className="px-2">威力 <b className="text-foreground">{skill.base_power}</b></span>}
            <span className="px-2">能耗 <b className="text-primary">{skill.base_energy_cost}</b></span>
          </span>
        </span>
      )}
      renderSelected={(skill) => (
        <span className="inline-flex min-w-0 items-center gap-1.5 truncate">
          <SkillIcon src={skill.skill_icon} name={skill.skill_name} alt="" className="h-5 w-5 rounded" />
          <span className="truncate">{skill.skill_name}</span>
        </span>
      )}
    />
  );
}

export function EffectSearchSelect(props: BaseProps<EffectDefinitionOut>) {
  return (
    <SearchSelect
      {...props}
      placeholder={props.placeholder ?? "搜索状态"}
      listKey={["effects"]}
      detailKey="effect"
      getDetail={api.effects.get}
      search={(q) => api.effects.list({ q, limit: 50 })}
      getId={(effect) => effect.effect_id}
      getName={(effect) => buildEffectLayerSummary(effect, effect.default_layers).displayName ?? effect.effect_name}
      emptyText="没有匹配状态"
      renderItem={(effect) => {
        const summary = buildEffectLayerSummary(effect, effect.default_layers);
        const icon = effectIconUrl(effect.effect_id, effect.effect_name);
        return (
          <span className="flex min-w-0 items-center gap-2">
            {icon && <img src={icon} alt="" className="h-5 w-5 shrink-0 object-contain" />}
            <span className="min-w-0">
              <span className="block truncate">{summary.displayName ?? effect.effect_name}</span>
              <span className="block truncate text-xs text-muted-foreground">
                {effectCategoryName(effect.category)} · {ownerScopeName(effect.owner_scope)}
                {summary.finalTexts.length > 0 ? ` · ${summary.layerText} · ${summary.finalTexts.join("；")}` : ""}
              </span>
            </span>
          </span>
        );
      }}
    />
  );
}

interface SearchProps<T> extends BaseProps<T> {
  listKey: (string | null)[];
  detailKey: string;
  search?: (query: string) => Promise<T[]>;
  localItems?: T[];
  getDetail: (id: string) => Promise<T>;
  getId: (item: T) => string;
  getName: (item: T) => string;
  emptyText: string;
  renderItem: (item: T) => React.ReactNode;
  renderSelected?: (item: T) => React.ReactNode;
  filterOptions?: { value: string; label: string }[];
  filterItems?: (items: T[], selectedFilter: string, query: string) => T[];
}

function SearchSelect<T>({
  label, value, onChange, placeholder, resultsMode = "always",
  listKey, detailKey, search, getDetail, getId, getName, emptyText, renderItem, renderSelected,
  localItems,
  filterOptions,
  filterItems,
}: SearchProps<T>) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [composing, setComposing] = useState(false);
  const [highlight, setHighlight] = useState<string | null>(null);
  const [selectedFilter, setSelectedFilter] = useState("all");
  const visible = open || resultsMode === "always";
  const waiting = composing || text.trim() !== query;

  useEffect(() => {
    if (composing || text.trim() === query) return;
    const timer = window.setTimeout(() => setQuery(text.trim()), 160);
    return () => window.clearTimeout(timer);
  }, [text, query, composing]);

  const results = useQuery({
    queryKey: [...listKey, "search", query],
    queryFn: search ? () => search(query) : skipToken,
    enabled: Boolean(search) && visible && !waiting,
    retry: false,
  });
  const items = waiting || results.isError ? [] : localItems ?? results.data ?? [];
  const visibleItems = useMemo(
    () => !visible ? [] : filterItems ? filterItems(items, selectedFilter, query) : items,
    [visible, filterItems, items, selectedFilter, query],
  );
  const match = items.find((item) => getId(item) === value);
  const detail = useQuery({
    queryKey: [detailKey, value],
    queryFn: () => getDetail(value!),
    enabled: Boolean(value) && !match,
    retry: false,
  });
  const selected = match ?? detail.data;
  const activeIndex = visibleItems.findIndex((item) => getId(item) === highlight);
  const activeId = visible && activeIndex >= 0 ? `${id}-option-${activeIndex}` : undefined;
  useEffect(() => {
    if (!activeId) return;
    const activeOption = document.getElementById(activeId);
    if (activeOption && typeof activeOption.scrollIntoView === "function") {
      activeOption.scrollIntoView({ block: "nearest", behavior: "instant" });
    }
  }, [activeId]);

  const close = () => {
    setOpen(false);
    setHighlight(null);
  };
  const choose = (item: T) => {
    onChange(getId(item), item);
    if (resultsMode === "focus") {
      close();
      setSelectedFilter("all");
      setText("");
      setQuery("");
    }
  };

  return (
    <div className="space-y-2" onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) close();
    }}>
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={id} className="shrink-0 text-sm font-medium">{label}</label>
        <span className={cn("truncate text-xs text-muted-foreground", value && "rounded-full bg-primary/10 px-2 py-1 font-semibold text-primary")}>
          {selected ? renderSelected?.(selected) ?? getName(selected) : value ? (detail.isError ? "已选项读取失败" : "读取中…") : "未选择"}
        </span>
      </div>
      <div className="relative">
        <Input
          id={id}
          ref={input}
          role="combobox"
          autoComplete="off"
          aria-expanded={visible}
          aria-controls={visible ? `${id}-list` : undefined}
          aria-activedescendant={activeId}
          className="pr-9"
          value={text}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          onChange={(event) => {
            setText(event.target.value);
            setHighlight(null);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onClick={() => setOpen(true)}
          onKeyDown={(event) => {
            if (composing || event.nativeEvent.isComposing || event.keyCode === 229) return;
            if (event.key === "Enter") {
              event.preventDefault();
              if (visible && activeIndex >= 0) choose(visibleItems[activeIndex]);
              else if (visible && visibleItems.length === 1) choose(visibleItems[0]);
              else setOpen(true);
            } else if (event.key === "Escape" && visible && (resultsMode === "focus" || text || selectedFilter !== "all")) {
              event.preventDefault();
              event.stopPropagation();
              if (resultsMode === "always") {
                setText("");
                setQuery("");
                setSelectedFilter("all");
              }
              close();
            } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              setOpen(true);
              if (!visibleItems.length) return;
              const next = event.key === "ArrowDown" ? activeIndex + 1 : activeIndex < 0 ? visibleItems.length - 1 : activeIndex - 1;
              setHighlight(getId(visibleItems[(next + visibleItems.length) % visibleItems.length]));
            }
          }}
          placeholder={placeholder}
        />
        {text && (
          <button
            type="button"
            className="absolute right-1 top-1 rounded-md p-2 text-muted-foreground hover:bg-muted"
            aria-label={`清空${label}搜索`}
            onClick={() => {
              setText("");
              setQuery("");
              setHighlight(null);
              input.current?.focus();
              setOpen(true);
            }}
          ><X className="h-4 w-4" /></button>
        )}
      </div>
      {visible && (
        <div className="rounded-xl border bg-raised/60 p-1 motion-safe:animate-fade-in-up">
          {filterOptions && filterItems ? (
            <div className="mb-1 flex max-h-28 flex-wrap gap-1 overflow-y-auto overscroll-contain border-b p-1 pb-2" aria-label="按系别筛选">
              {filterOptions.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={selectedFilter === option.value}
                  className={cn(
                    "rounded-md border px-2 py-1 text-[11px] font-medium transition-colors hover:bg-muted",
                    selectedFilter === option.value
                      ? "border-primary/40 bg-primary/10 text-primary"
                      : "border-transparent text-muted-foreground",
                  )}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    setSelectedFilter(selectedFilter === option.value ? "all" : option.value);
                    setHighlight(null);
                  }}
                >
                  {option.label}
                </button>
              ))}
            </div>
          ) : null}
          <div key={selectedFilter} role="listbox" id={`${id}-list`} aria-label={label}
            className={cn("overflow-y-auto overscroll-contain", filterOptions ? "max-h-48" : "max-h-64",
              detailKey === "skill" ? "divide-y" : "space-y-1")}>
            {visibleItems.map((item, index) => (
              <div
                key={getId(item)}
                role="option"
                id={`${id}-option-${index}`}
                aria-selected={getId(item) === value}
                className={cn(
                  "flex cursor-pointer items-center justify-between gap-3 rounded-xl px-3 py-2 text-left hover:bg-muted",
                  detailKey === "skill" && "gap-1 rounded-none px-2",
                  getId(item) === value && "bg-primary/10",
                  index === activeIndex && "bg-muted ring-2 ring-inset ring-primary",
                )}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(item)}
              >
                {renderItem(item)}
                {getId(item) === value && <Badge>已选</Badge>}
              </div>
            ))}
          </div>
          {!visibleItems.length && (
            <div role="status" className="px-3 py-2 text-sm text-muted-foreground">
              {waiting || results.isLoading ? "搜索中…" : results.isError ? (
                <>读取失败 <Button type="button" size="sm" variant="outline" onClick={() => results.refetch()}>重试</Button></>
              ) : selectedFilter !== "all" ? (
                <>{emptyText} <Button type="button" size="sm" variant="outline"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => { setSelectedFilter("all"); setHighlight(null); input.current?.focus(); }}>
                  清除系别筛选
                </Button></>
              ) : emptyText}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
