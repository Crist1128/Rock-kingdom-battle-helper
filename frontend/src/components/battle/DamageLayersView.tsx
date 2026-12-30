import type { ReactNode } from "react";
import { statName } from "@/lib/utils";
import type { DamageLayers, DamageStatLayer } from "@/types/api";

function fmt(value: string) {
  return Number(Number(value).toFixed(4)).toString();
}

function Layer({ title, color, value, children }: {
  title: string;
  color: string;
  value: string;
  children: ReactNode;
}) {
  return (
    <section className="min-w-0 space-y-1 px-2 py-1.5">
      <h4 className="flex flex-wrap items-baseline justify-between gap-x-1 font-semibold">
        <span className={color}>{title}</span>
        <span className="text-foreground">{value}</span>
      </h4>
      {children}
    </section>
  );
}

function StatRow({ layer, attack }: { layer: DamageStatLayer; attack?: boolean }) {
  return (
    <Layer title={attack ? "攻击层" : "防御层"} color={attack ? "text-enemy" : "text-info"}
      value={statName(layer.stat) + " " + layer.panel}>
      {layer.sources.map(({ name, value }, i) => (
        <div key={i} className="flex flex-wrap justify-between gap-x-1">
          <span>{name}</span>
          <span className="text-foreground">{Number(value) > 0 ? "+" : ""}{Number((Number(value) * 100).toFixed(2))}%</span>
        </div>
      ))}
    </Layer>
  );
}

/** 中间值只用于阅读。取整结果、段数和整次行动的总量都直接使用后端返回值。 */
export function DamageLayersView({ layers, uses = 1, total }: {
  layers: DamageLayers;
  uses?: number | null;
  total?: number | null;
}) {
  const { attack, defense, power: p, settlement: s } = layers;
  const flat = p && Number(p.flat) !== 0 ? (Number(p.flat) > 0 ? " + " : " − ") + fmt(p.flat.replace(/^-/, "")) : "";
  const stage = p?.stage_terms;
  const terms = stage ? fmt(stage[0]) + " ÷ " + fmt(stage[1]) + " ≈ " : "×";
  // 避免将 73.99999… 显示成“74 → 73”。
  const raw = Number(fmt(s.raw_single)) >= s.single + 1 ? "< " + (s.single + 1) : fmt(s.raw_single);
  const repeated = (uses ?? 1) > 1;
  return (
    <div aria-label="伤害计算明细" className="divide-y divide-border/70 rounded-lg border bg-background/60 text-xs tabular-nums leading-5 text-muted-foreground [overflow-wrap:anywhere]">
      <StatRow layer={attack} attack />
      <StatRow layer={defense} />
      <Layer title="威力层" color="text-accentv" value={"显示威力 " + fmt(s.display_power)}>
        {p ? <>
          <div>基础 {fmt(p.base)}{Number(p.response) !== 1 && " × 应对 " + fmt(p.response)}{flat && flat + "（固定）"}</div>
          <div>
            {Number(p.skill) !== 1 && "技能及状态 ×" + fmt(p.skill) + " · "}
            {Number(p.trait) !== 1 && "特性 ×" + fmt(p.trait) + " · "}
            有效威力 {fmt(p.effective)}
          </div>
          {!!p.sources?.length && <div className="border-l-2 border-accentv/30 pl-1.5 text-[11px]">
            已计入 {p.sources.map(({ name, flat, multiplier }) => [
              name, Number(flat) !== 0 && (Number(flat) > 0 ? "+" : "") + fmt(flat),
              Number(multiplier) !== 1 && "×" + fmt(multiplier),
            ].filter(Boolean).join(" ")).join("、")}
          </div>}
          <div>本系 ×{fmt(p.stab)} · 克制 ×{fmt(p.type)}{Number(p.weather) !== 1 && " · 天气 ×" + fmt(p.weather)}</div>
          {(stage || Number(p.stage) !== 1) && <>
            <div>攻防状态 {terms}{fmt(p.stage)}</div>
            {stage && <div className="text-[11px] leading-4">攻升与防降计入分子，攻降与防升计入分母</div>}
          </>}
        </> : <div>采用指定显示威力，已包含攻防和系别修正</div>}
      </Layer>
      <Layer title="结算层" color="text-success" value={(repeated ? total ?? "—" : s.total) + " HP"}>
        <div>攻防比 {attack.panel} ÷ {defense.panel}</div>
        <div>× 等级系数 {s.level_factor}（攻击方 {s.attacker_level ?? 60} 级 · 防御方 {s.defender_level ?? 60} 级）</div>
        {Number(s.level_vulnerability ?? 1) > 1 && (
          <div className="font-medium text-amber-600 dark:text-amber-400">× 等级特性承伤 {s.level_vulnerability}（低于 80 级）</div>
        )}
        <div>× 显示威力 {fmt(s.display_power)}</div>
        {Number(s.extra) !== 1 && <div>额外伤害 ×{fmt(s.extra)}</div>}
        {s.reductions.length > 0 && <div>减伤 {s.reductions.map(r => Number((Number(r) * 100).toFixed(2)) + "%").join("、")} · 剩余 ×{fmt(s.reduction_product)}</div>}
        <div>单段 {raw} → 向下取整 {s.single}</div>
        {s.hits > 1 && <div>{s.single} × {s.hits} 段 = {s.total} HP</div>}
        {repeated && <div>{s.total} × {uses} 次 = {total ?? "—"} HP</div>}
      </Layer>
    </div>
  );
}
