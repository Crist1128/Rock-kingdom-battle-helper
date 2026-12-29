import { useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import type { RuleDraft, RuleParameter, RuleSkillCatalog, RuleVersion } from "@/types/api";
import { ErrorBox, getApiErrorText } from "./shared";

const fieldKey = (id: string, p: Pick<RuleParameter, "branch" | "field">) =>
  [id, p.branch, p.field].join("/");
const validKey = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/;
const invalidValue = (p: RuleParameter, value: string) =>
  !/^-?\d+$/.test(value) || Number(value) < p.minimum || Number(value) > p.maximum;

export default function RuleTuningPanel({ adminToken }: { adminToken: string }) {
  const [selected, setSelected] = useState("");
  const [message, setMessage] = useState("");
  const [dirty, setDirty] = useState(false);
  const confirm = useConfirm();
  const versions = useQuery({
    queryKey: ["rule-tuning", "versions", Boolean(adminToken)],
    queryFn: () => api.ruleTuning.versions(adminToken),
    retry: false, refetchOnWindowFocus: false, gcTime: 0,
  });
  const base = versions.data?.find(v => v.fingerprint === selected) ?? versions.data?.[0];
  const catalog = useQuery({
    queryKey: ["rule-tuning", "skills", base?.fingerprint],
    queryFn: () => api.ruleTuning.skills(base!, adminToken),
    enabled: !!base, retry: false, refetchOnWindowFocus: false, gcTime: 0,
  });
  const error = getApiErrorText(versions.error ?? catalog.error);

  return (
    <section className="min-w-0 space-y-3 rounded-xl border bg-background/60 p-4 text-sm">
      <h3 className="font-semibold">赛季技能调参</h3>
      <p className="text-muted-foreground">保存为独立候选，供新引擎预演。当前工作台和历史对局仍沿用原规则。</p>
      {message && <p role="status" className="break-all text-primary">{message}</p>}
      {error && <ErrorBox text={error} />}
      {versions.isLoading && <p>正在读取候选版本…</p>}
      {versions.data?.length === 0 && <p>本机没有含技能面板的候选版本，请先用规则工具生成并封存候选。</p>}
      {base && (
        <label className="block space-y-1">
          <span>基线版本</span>
          <select className="h-10 w-full rounded-lg border bg-raised px-2" value={base.fingerprint}
            onChange={async e => {
              const target = e.target.value;
              if (dirty && !await confirm({
                title: "切换基线版本？", description: "尚未保存的调整将被清空。",
                confirmText: "清空并切换", danger: true,
              })) return;
              setDirty(false);
              setSelected(target);
              setMessage("");
            }}>
            {versions.data?.map(v => (
              <option key={v.fingerprint} value={v.fingerprint}>
                {v.season} / {v.version} · {v.skill_count} 个技能 {v.note && "· " + v.note}
              </option>
            ))}
          </select>
        </label>
      )}
      {catalog.isLoading && <p>正在读取技能…</p>}
      {base && catalog.data && (
        <Editor key={base.fingerprint} base={base} catalog={catalog.data} token={adminToken} onDirty={setDirty}
          onSaved={async (draft, fingerprint) => {
            setMessage(`候选 ${draft.season} / ${draft.version} 已保存，可继续调整。`);
            await versions.refetch();
            setDirty(false);
            setSelected(fingerprint);
          }} />
      )}
      {error && <Button variant="outline" onClick={() => versions.error ? versions.refetch() : catalog.refetch()}>重试</Button>}
    </section>
  );
}

interface EditorProps {
  base: RuleVersion;
  catalog: RuleSkillCatalog;
  token: string;
  onDirty: (dirty: boolean) => void;
  onSaved: (draft: RuleDraft, fingerprint: string) => Promise<void>;
}

function Editor({ base, catalog, token, onSaved, onDirty }: EditorProps) {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState("");
  const [season, setSeason] = useState(base.season);
  const [version, setVersion] = useState("");
  const [note, setNote] = useState("");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const filtered = catalog.skills.filter(s => s.name.includes(search.trim()) || s.skill_id.includes(search.trim()));
  const skill = filtered.find(s => s.skill_id === selected) ?? filtered[0];
  const edited = catalog.skills.flatMap(s => s.parameters.flatMap(p => {
    const key = fieldKey(s.skill_id, p);
    const value = edits[key];
    return value === undefined ? [] : [{ key, value, p, s }];
  }));
  const changed = new Set(edited.map(x => x.s.skill_id));
  const invalid = edited.some(({ p, value }) => invalidValue(p, value));
  const byId = useMemo(() => new Map(catalog.skills.map(s => [s.skill_id, s])), [catalog]);
  const draft: RuleDraft = {
    base_season: base.season, base_version: base.version, base_fingerprint: base.fingerprint,
    season: season.trim(), version: version.trim(), note: note.trim(),
    changes: edited.map(({ s, p, value }) => ({
      skill_id: s.skill_id, branch: p.branch, field: p.field, before: p.value, after: Number(value),
    })),
  };
  const preview = useMutation({ mutationFn: () => api.ruleTuning.preview(draft, token) });
  const save = useMutation({
    mutationFn: (proof: string) => api.ruleTuning.save(draft, proof, token),
    onSuccess: result => onSaved(draft, result.fingerprint),
    onError: () => preview.reset(),
  });
  const busy = preview.isPending || save.isPending;
  const error = getApiErrorText(preview.error ?? save.error);
  const ready = !invalid && edited.length > 0 && draft.note && validKey.test(draft.season)
    && validKey.test(draft.version) && (draft.season !== base.season || draft.version !== base.version);

  function invalidate() {
    preview.reset();
    save.reset();
  }

  function edit(id: string, p: RuleParameter, value: string) {
    invalidate();
    const next = { ...edits };
    const key = fieldKey(id, p);
    if (value !== "" && Number(value) === p.value) delete next[key];
    else next[key] = value;
    setEdits(next);
    onDirty(Object.keys(next).length > 0);
  }

  return (
    <fieldset disabled={busy} className="min-w-0 space-y-3">
      {catalog.tuning && <details className="rounded-lg border p-2 text-sm">
        <summary className="cursor-pointer break-words">
          从 {catalog.tuning.base_season} / {catalog.tuning.base_version} 调整了 {catalog.tuning.changes.length} 项 · {catalog.tuning.note}
        </summary>
        <div className="mt-2 max-h-44 divide-y overflow-auto">
          {catalog.tuning.changes.map(change => {
            const entry = byId.get(change.skill_id);
            const name = entry?.parameters.find(p => p.field === change.field && p.branch === change.branch)?.label;
            return <button key={fieldKey(change.skill_id, change)}
              className="flex w-full flex-wrap justify-between gap-2 p-1 text-left hover:text-primary"
              onClick={() => { setSearch(entry?.name ?? change.skill_id); setSelected(change.skill_id); }}>
              <span>{entry?.name ?? change.skill_id} · {name ?? change.field}</span>
              <span className="tabular-nums">{change.before} → {change.after}</span>
            </button>;
          })}
        </div>
      </details>}
      <div className="grid min-w-0 gap-3 sm:grid-cols-[minmax(9rem,1fr)_2fr]">
        <div className="min-w-0 space-y-2">
          <Input aria-label="搜索技能" placeholder="搜索技能名称或 ID" value={search}
            onChange={e => { setSearch(e.target.value); setSelected(""); }} />
          <div key={search} className="max-h-36 overflow-y-auto rounded-lg border p-1 sm:max-h-56">
            {filtered.map(s => (
              <button key={s.skill_id}
                className="flex min-h-8 w-full items-center justify-between rounded-lg px-2 text-left text-muted-foreground hover:bg-raised aria-pressed:bg-raised aria-pressed:text-foreground"
                aria-pressed={s === skill} onClick={() => setSelected(s.skill_id)}>
                {s.name}{changed.has(s.skill_id) && <span className="text-primary">已改</span>}
              </button>
            ))}
            {!skill && <p className="p-2 text-muted-foreground">没有匹配的技能</p>}
          </div>
        </div>
        {skill && <div className="min-w-0 space-y-3 rounded-xl bg-muted/40 p-3">
          <strong>{skill.name}</strong>
          <p className="text-xs leading-relaxed text-muted-foreground">采集原文 · {skill.description}</p>
          <div className="grid gap-3 md:grid-cols-2">
            {skill.parameters.map(p => {
              const key = fieldKey(skill.skill_id, p);
              const value = edits[key];
              const outOfRange = value !== undefined && invalidValue(p, value);
              return <div key={key} className="space-y-1">
                <label className="block" htmlFor={key}>{p.label}</label>
                <div className="relative">
                  <Input id={key} type="number" min={p.minimum} max={p.maximum} step={1}
                    aria-invalid={outOfRange}
                    className={`pr-20 ${outOfRange ? "border-destructive" : value !== undefined ? "border-primary" : ""}`}
                    value={value ?? p.value} onChange={e => edit(skill.skill_id, p, e.target.value)} />
                  <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
                    {p.minimum}–{p.maximum}
                  </span>
                </div>
                {value !== undefined && <button className="text-xs text-primary" onClick={() => edit(skill.skill_id, p, String(p.value))}>
                  恢复为 {p.value}
                </button>}
              </div>;
            })}
          </div>
          {!skill.parameters.length && <p>该技能暂无可调整的数值。</p>}
          {!!skill.pending.length && <p className="text-xs leading-relaxed text-amber-600 dark:text-amber-400">
            待建模 · {skill.pending.join(" / ")}
          </p>}
        </div>}
      </div>
      <div className="grid gap-2 sm:grid-cols-[1fr_1.5fr_2fr]">
        <label>目标赛季<Input value={season} maxLength={128} onChange={e => { invalidate(); setSeason(e.target.value); }} /></label>
        <label>新版本号<Input value={version} placeholder="如 balance.1" maxLength={128} onChange={e => { invalidate(); setVersion(e.target.value); }} /></label>
        <label>调整依据<Input value={note} placeholder="如赛季平衡公告" maxLength={256} onChange={e => { invalidate(); setNote(e.target.value); }} /></label>
      </div>
      {version && (!validKey.test(draft.version) || !validKey.test(draft.season)) && <p>赛季与版本号用字母、数字或下划线开头，可含点和短横线。</p>}
      {version && draft.season === base.season && draft.version === base.version && <p>请使用新版本号。</p>}
      {invalid && <p className="text-destructive">请检查调整项的整数范围。点击下方条目可返回对应技能。</p>}
      {!!edited.length && <div className="max-h-52 divide-y overflow-y-auto rounded-lg border px-3">
        {edited.map(({ key, s, p, value }, i) => {
          const diff = preview.data?.differences[i];
          return <div className="flex flex-wrap items-center gap-2 py-1" key={key}>
            <button className="flex-1 text-left hover:text-primary" onClick={() => { setSearch(""); setSelected(s.skill_id); }}>
              {s.name} · {p.label}
            </button>
            <span className="tabular-nums">{p.value} → <b className="text-primary">{diff?.after ?? (value || "待填")}</b></span>
            <Button size="sm" variant="ghost" onClick={() => edit(s.skill_id, p, String(p.value))}>撤销</Button>
          </div>;
        })}
      </div>}
      {error && <ErrorBox text={error} />}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-muted-foreground">{changed.size} 个技能 · {edited.length} 项调整</span>
        {preview.data?.preview_token
          ? <Button onClick={() => save.mutate(preview.data!.preview_token!)}>
              {save.isPending ? "保存中…" : preview.data.already_staged ? "打开已存在的候选" : "预览通过，保存新候选"}
            </Button>
          : <Button disabled={!ready} onClick={() => preview.mutate()}>{preview.isPending ? "校验中…" : "预览调整"}</Button>}
      </div>
    </fieldset>
  );
}
