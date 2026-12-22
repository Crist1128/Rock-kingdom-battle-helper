import { useState } from "react";
import { elementTypeColor } from "@/lib/elementTypeColors";
import { assetUrl, cn, elementTypeName, canonicalElementType } from "@/lib/utils";
import { Bug, Circle, Cog, Droplets, Flame, Ghost, Heart, Leaf, Moon, Mountain, Snowflake, Sparkles, Sun, Swords, Wind, Zap } from "lucide-react";
import type { LucideIcon } from "lucide-react";

const ELEMENT_ICONS: Record<string, LucideIcon> = {
  normal: Circle,
  fire: Flame,
  water: Droplets,
  grass: Leaf,
  electric: Zap,
  ice: Snowflake,
  wing: Wind,
  mechanical: Cog,
  earth: Mountain,
  ghost: Ghost,
  dragon: Sparkles,
  dark: Moon,
  fighting: Swords,
  poison: Bug,
  light: Sun,
  cute: Heart,
  illusion: Sparkles,
  bug: Bug,
};

const LOCAL_ELEMENT_ASSETS: Record<string, string> = {
  normal: "raw/images/attributes/普通_9b9f1a0553.png",
  fire: "raw/images/attributes/火_6764bb886d.png",
  water: "raw/images/attributes/水_512050df7b.png",
  grass: "raw/images/attributes/草_ead085c78b.png",
  electric: "raw/images/attributes/电_ca4288eff6.png",
  ice: "raw/images/attributes/冰_23aa13b9e2.png",
  wing: "raw/images/attributes/翼_f1ab26c221.png",
  mechanical: "raw/images/attributes/机械_eb76cf0110.png",
  earth: "raw/images/attributes/地_3e446df449.png",
  ghost: "raw/images/attributes/幽_ef7f2d81ac.png",
  dragon: "raw/images/attributes/龙_03a392b091.png",
  dark: "raw/images/attributes/恶_81d9a166d2.png",
  fighting: "raw/images/attributes/武_3c9cb73ec2.png",
  poison: "raw/images/attributes/毒_4c56bd5ccb.png",
  light: "raw/images/attributes/光_80714f147d.png",
  cute: "raw/images/attributes/萌_c2204182cd.png",
  illusion: "raw/images/attributes/幻_9f34d1fd9a.png",
  bug: "raw/images/attributes/虫_53694b0a22.png",
};

/**
 * 系别 chip：优先使用 BWiki 本地图标，图片缺失时回退为系别图标和颜色。
 */
export function ElementTypeChip({
  type,
  className,
  showName = true,
}: {
  type?: string | null;
  className?: string;
  showName?: boolean;
}) {
  const color = elementTypeColor(type);
  const canonical = canonicalElementType(type) ?? "";
  const Icon = ELEMENT_ICONS[canonical] ?? Circle;
  const [imageFailed, setImageFailed] = useState(false);
  const iconUrl = assetUrl(LOCAL_ELEMENT_ASSETS[canonical]);
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-xs text-muted-foreground", className)}>
      <span
        className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-md"
        style={{ color, backgroundColor: `color-mix(in srgb, ${color} 16%, transparent)` }}
        title={elementTypeName(type)}
      >
        {iconUrl && !imageFailed ? (
          <img src={iconUrl} alt="" className="h-full w-full rounded object-contain" onError={() => setImageFailed(true)} />
        ) : <Icon className="h-3 w-3" aria-hidden="true" />}
      </span>
      {showName ? <span style={{ color }}>{elementTypeName(type)}</span> : null}
    </span>
  );
}
