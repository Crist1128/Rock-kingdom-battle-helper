import { useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/** 紧贴战斗顶栏，保留原有占位，收起时不会改变滚动位置或遮挡下方输入。 */
export function CalculatorToolbar({ children, className }: {
  children: (compact: boolean) => ReactNode;
  className: string;
}) {
  const marker = useRef<HTMLSpanElement>(null);
  const [compact, setCompact] = useState(false);
  useEffect(() => {
    if (!marker.current || typeof IntersectionObserver === "undefined") return;
    // 观察原位置，避免吸顶后通过自身位置判断引起反复展开。
    const observer = new IntersectionObserver(([entry]) => {
      setCompact(!entry.isIntersecting && entry.boundingClientRect.top < 48);
    }, { rootMargin: "-48px 0px 0px 0px" });
    observer.observe(marker.current);
    return () => observer.disconnect();
  }, []);

  return <>
    <span ref={marker} className="block h-px w-px" aria-hidden="true" />
    <div className={cn("pointer-events-none sticky top-12 z-30 !mt-0", className)}>
      {children(compact)}
    </div>
  </>;
}
