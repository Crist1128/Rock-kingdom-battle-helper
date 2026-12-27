import catalog from "@/lib/gameDescriptionIcons.json";

interface DescriptionIcon {
  name: string;
  category: string;
  asset_path: string;
}

const rows = catalog.icons as DescriptionIcon[];
const byName = new Map(rows.map((item) => [item.name, `/${item.asset_path}`]));
const EFFECT_ALIASES: Record<string, string> = {
  effect_poison: "中毒",
  effect_burn: "灼烧",
  effect_freeze: "冻结",
  effect_cute_regression: "萌化",
  effect_parasitic: "寄生",
  effect_poison_mark: "中毒印记",
  effect_starfall_mark: "星陨印记",
  effect_cute_mark: "萌芽印记",
  effect_wind_mark: "风起印记",
  effect_attack_mark: "攻击印记",
  effect_light_mark: "光合印记",
  effect_spike_mark: "棘刺印记",
  effect_slow_mark: "减速印记",
  effect_spirit_mark: "降灵印记",
  effect_wet_mark: "湿润印记",
  effect_dragon_mark: "龙噬印记",
  effect_charge_mark: "蓄电印记",
  effect_momentum_mark: "蓄势印记",
  effect_dark_tide_mark: "暗涌印记",
  effect_induction: "引电",
};

export function effectIconUrl(effectId: string, name: string): string | undefined {
  const canonicalName = EFFECT_ALIASES[effectId] ?? name;
  return byName.get(canonicalName);
}
