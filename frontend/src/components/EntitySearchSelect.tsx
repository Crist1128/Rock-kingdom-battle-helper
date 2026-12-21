import { useEffect, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { api } from "@/lib/api";
import { buildEffectLayerSummary } from "@/lib/effectLayerSummary";
import type { EffectDefinitionOut, ElfDefinitionOut, SkillDefinitionOut } from "@/types/api";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AvatarImage } from "@/components/ui/avatar";
import { ElementTypeChip } from "@/components/ElementTypeChip";
import { cn, effectCategoryName, elementTypeNames, elfElementTypes, filterDevElves, ownerScopeName, skillCategoryName } from "@/lib/utils";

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
        const data = await api.elves.list({ q, limit: 50 });
        const filtered = filterDevElves(data);
        return filtered.length ? filtered : data;
      }}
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
        <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-1">
          <span className="min-w-0">
            <span className="flex flex-wrap items-center gap-1 text-sm font-semibold">
              {skill.skill_name}
              {skill.outsidePool && <span className="rounded bg-warning/10 px-1 text-[10px] font-medium text-warning">池外技能</span>}
            </span>
            <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <ElementTypeChip type={skill.element_type} className="text-[11px]" />
              <span className="border-l pl-1.5">{skillCategoryName(skill.skill_category)}</span>
            </span>
          </span>
          <span className="flex divide-x rounded-md bg-card/80 py-1 text-[11px] text-muted-foreground tabular-nums">
            {skill.base_power != null && <span className="px-2">威力 <b className="text-foreground">{skill.base_power}</b></span>}
            <span className="px-2">能耗 <b className="text-primary">{skill.base_energy_cost}</b></span>
          </span>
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
        return (
          <>
            <span>{summary.displayName ?? effect.effect_name}</span>
            <span className="text-xs text-muted-foreground">
              {effectCategoryName(effect.category)} · {ownerScopeName(effect.owner_scope)}
              {summary.finalTexts.length > 0 ? ` · ${summary.layerText} · ${summary.finalTexts.join("；")}` : ""}
            </span>
          </>
        );
      }}
    />
  );
}

interface SearchProps<T> extends BaseProps<T> {
  listKey: (string | null)[];
  detailKey: string;
  search: (query: string) => Promise<T[]>;
  getDetail: (id: string) => Promise<T>;
  getId: (item: T) => string;
  getName: (item: T) => string;
  emptyText: string;
  renderItem: (item: T) => React.ReactNode;
}

function SearchSelect<T>({
  label, value, onChange, placeholder, resultsMode = "always",
  listKey, detailKey, search, getDetail, getId, getName, emptyText, renderItem,
}: SearchProps<T>) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [composing, setComposing] = useState(false);
  const [highlight, setHighlight] = useState<string | null>(null);
  const visible = open || resultsMode === "always";
  const waiting = composing || text.trim() !== query;

  useEffect(() => {
    if (composing || text.trim() === query) return;
    const timer = window.setTimeout(() => setQuery(text.trim()), 160);
    return () => window.clearTimeout(timer);
  }, [text, query, composing]);

  const results = useQuery({
    queryKey: [...listKey, "search", query],
    queryFn: () => search(query),
    enabled: visible && !waiting,
    retry: false,
  });
  const items = waiting || results.isError ? [] : results.data ?? [];
  const match = items.find((item) => getId(item) === value);
  const detail = useQuery({
    queryKey: [detailKey, value],
    queryFn: () => getDetail(value!),
    enabled: Boolean(value) && !match,
    retry: false,
  });
  const selected = match ?? detail.data;
  const activeIndex = items.findIndex((item) => getId(item) === highlight);
  const activeId = visible && activeIndex >= 0 ? `${id}-option-${activeIndex}` : undefined;
  useEffect(() => {
    if (!activeId) return;
    const activeOption = document.getElementById(activeId);
    if (activeOption && typeof activeOption.scrollIntoView === "function") {
      activeOption.scrollIntoView({ block: "nearest" });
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
          {selected ? getName(selected) : value ? (detail.isError ? "已选项读取失败" : "读取中…") : "未选择"}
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
              if (visible && activeIndex >= 0) choose(items[activeIndex]);
              else if (visible && items.length === 1) choose(items[0]);
              else setOpen(true);
            } else if (event.key === "Escape" && visible) {
              event.preventDefault();
              event.stopPropagation();
              close();
            } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              setOpen(true);
              if (!items.length) return;
              const next = event.key === "ArrowDown" ? activeIndex + 1 : activeIndex < 0 ? items.length - 1 : activeIndex - 1;
              setHighlight(getId(items[(next + items.length) % items.length]));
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
        <div className="max-h-64 overflow-y-auto rounded-xl border bg-raised/60 p-1">
          <div role="listbox" id={`${id}-list`} aria-label={label} className={detailKey === "skill" ? "divide-y" : "space-y-1"}>
            {items.map((item, index) => (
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
          {!items.length && (
            <div role="status" className="px-3 py-2 text-sm text-muted-foreground">
              {waiting || results.isLoading ? "搜索中…" : results.isError ? (
                <>读取失败 <Button type="button" size="sm" variant="outline" onClick={() => results.refetch()}>重试</Button></>
              ) : emptyText}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
