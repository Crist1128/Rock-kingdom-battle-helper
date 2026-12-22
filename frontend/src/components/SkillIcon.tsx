import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { assetUrl, cn } from "@/lib/utils";

/** 技能图标，缺失图片时使用统一的技能占位图标。 */
export function SkillIcon({
  src,
  name,
  alt = "",
  className,
}: {
  src?: string | null;
  name?: string | null;
  alt?: string;
  className?: string;
}) {
  const localUrl = name
    ? assetUrl(`raw/images/skills/${name}`)
    : undefined;
  const remoteUrl = assetUrl(src);
  const [useRemote, setUseRemote] = useState(!localUrl);
  const url = useRemote ? remoteUrl : localUrl;
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setUseRemote(!localUrl);
    setFailed(false);
  }, [localUrl, remoteUrl]);
  return url && !failed ? (
    <img
      src={url}
      alt={alt}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      className={cn("h-7 w-7 shrink-0 rounded-md border border-border/60 bg-raised object-cover", className)}
      onError={() => {
        if (!useRemote && remoteUrl) {
          setUseRemote(true);
          return;
        }
        setFailed(true);
      }}
    />
  ) : (
    <span className={cn("inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-border/60 bg-raised text-muted-foreground", className)}>
      <Sparkles className="h-4 w-4" />
    </span>
  );
}
