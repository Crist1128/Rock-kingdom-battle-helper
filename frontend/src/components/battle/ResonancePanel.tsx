import { useState } from "react";
import { Leaf, Sparkles, Zap } from "lucide-react";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { cn, sideName } from "@/lib/utils";
import { bloodlines, type Bloodline, type BattleElfStateDict, type ResonanceMagic,
  type ResonanceInput, type ResonanceState } from "@/types/api";
import { SkillDamagePreview, type SkillView } from "./SkillDamagePreview";

export const magicNames = { wish: "愿力冲击", heal: "光合治愈", leader: "进化之力" };
const magicIcons = { wish: Zap, heal: Leaf, leader: Sparkles };

export function MagicSelect({ value, label, onChange }: {
  value?: ResonanceMagic;
  label: string;
  onChange: (value?: ResonanceMagic) => void;
}) {
  return (
    <label className="flex min-w-0 flex-1 items-center gap-2 text-xs font-medium">
      <span className="shrink-0">{label}</span>
      <Select className="h-8 min-w-0 px-1 py-0 text-xs" value={value ?? ""}
        onChange={(e) => onChange((e.target.value || undefined) as ResonanceMagic | undefined)}>
        <option value="">待确认</option>
        {Object.entries(magicNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
      </Select>
    </label>
  );
}

export function BloodlineSelect({ value, onChange, label = "实际血脉", placeholder = "待确认" }: {
  value?: Bloodline | null;
  onChange: (value?: Bloodline) => void;
  label?: string;
  placeholder?: string;
}) {
  return (
    <label className="mt-1 flex min-w-0 flex-1 items-center gap-2 text-xs">
      <span className="shrink-0">{label}</span>
      <Select className="h-8 min-w-0 px-1 py-0 text-xs" value={value ?? ""}
        onChange={(e) => onChange((e.target.value || undefined) as Bloodline | undefined)}>
        <option value="">{placeholder}</option>
        {bloodlines.map((name) => <option key={name}>{name}</option>)}
      </Select>
    </label>
  );
}

export function ResonancePanel({ elf, config, turn, view, onSubmit }: {
  elf: BattleElfStateDict;
  config: ResonanceState;
  turn: number;
  view: SkillView;
  onSubmit: (data: ResonanceInput) => void;
}) {
  const [choice, setChoice] = useState<ResonanceMagic>();
  const [line, setLine] = useState<Bloodline>();
  const [selectedForm, setSelectedForm] = useState("");
  const { magic, remaining, forms = [], bloodline, ticks, wish, ability } = config;
  const form = forms.length === 1 ? forms[0].elf_id : selectedForm;
  const firstSkill = forms.find((item) => item.elf_id === form)?.first_skill;
  const side = elf.side;
  const label = sideName(side) + "共鸣";
  const Icon = magicIcons[magic ?? choice ?? "leader"];
  const submit = (selected: ResonanceMagic, extra: Partial<ResonanceInput> = {}) =>
    onSubmit({ side, elf_id: elf.elf_id, turn_number: turn, magic: selected, ...extra });
  const canAct = view.canAct && !elf.is_defeated;
  return (
    <fieldset aria-label={label} disabled={!canAct}
      className={cn("min-w-0 space-y-1 rounded-lg border px-2 py-1 text-xs",
        side === "self" ? "bg-primary/[0.035]" : "bg-enemy/[0.035]")}>
      {!magic ? (
        <div className="flex flex-wrap items-center gap-1">
          <MagicSelect label={label} value={choice} onChange={setChoice} />
          {choice && <Button type="button" size="sm" variant="outline"
            title="本局确认后不可更改" onClick={() => submit(choice)}>确认锁定</Button>}
        </div>
      ) : (
        <div className="flex min-h-8 flex-wrap items-center gap-x-2 gap-y-1">
          <Icon className={cn("h-4 w-4", magic === "heal" ? "text-success" : "text-primary")} />
          <strong>{sideName(side)} · {magicNames[magic]}</strong>
          <span className="text-muted-foreground">{remaining}/{magic === "wish" ? 2 : 1}</span>
          {magic === "heal" && (remaining
            ? <Button type="button" size="sm" className="ml-auto"
                title="立即回复 15%，本回合起每回合末再回复 15%，共 3 次。离场结束。"
                onClick={() => submit("heal", { activate: true })}>治愈 · 不占行动</Button>
            : <span className="ml-auto text-success">{ticks ? `回合末 +15% × ${ticks}` : "已使用"}</span>)}
          {ability && <span className="text-primary">首领特性 · {ability}</span>}
        </div>
      )}
      {magic === "wish" && !!remaining && (!bloodline ? (
        <div className="flex flex-wrap items-end gap-1">
          <BloodlineSelect value={line} onChange={setLine} />
          <Button type="button" size="sm" disabled={!line}
            onClick={() => submit("wish", { bloodline: line })}>确认血脉</Button>
        </div>
      ) : wish && !wish.wish_unavailable ? (
        <SkillDamagePreview slot={wish} view={view}>
          <p>按当前较高的攻击计算，同值取物攻。应对状态时威力 ×2.5，确认行动后扣次。</p>
        </SkillDamagePreview>
      ) : <p className="text-muted-foreground">{wish ? "请补全攻击面板" : `${bloodline}血脉无法使用，请换有系别血脉的精灵`}</p>)}
      {magic === "leader" && !!remaining && (
        bloodline && bloodline !== "首领" ? <p>当前精灵没有首领血脉</p>
        : elf.runtime_form_elf_id ? <p>需要处于原形态</p>
        : !forms.length ? <p className="text-muted-foreground">未找到对应首领形态</p>
        : <div className="flex flex-wrap items-center gap-1">
          {forms.length === 1 ? <span>{forms[0].name}</span>
            : <Select aria-label="首领形态" className="h-8 w-auto min-w-0 flex-1 px-1 py-0 text-xs"
                value={form} onChange={(e) => setSelectedForm(e.target.value)}>
                <option value="">选择形态</option>
                {forms.map((f) => <option key={f.elf_id} value={f.elf_id}>{f.name}</option>)}
              </Select>}
          <Button type="button" size="sm" className="ml-auto" disabled={!form}
            title="本局一次，不占行动。萌化后保留首领特性。"
            onClick={() => submit("leader", { activate: true, form_id: form, bloodline: "首领" })}>
            {bloodline ? "进化 · 不占行动" : "确认首领血脉并进化"}
          </Button>
          {firstSkill && <p className="w-full text-muted-foreground">
            进化后首槽立即变为<strong className="text-foreground">{firstSkill}</strong>，不限次数。
          </p>}
        </div>
      )}
    </fieldset>
  );
}
