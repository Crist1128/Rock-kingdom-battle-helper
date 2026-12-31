import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";

interface HoverPreviewProps {
  label: ReactNode;
  children: ReactNode;
  className?: string;
  buttonClassName: string;
  panelClassName: string;
  name: string;
  busy?: boolean;
  wide?: boolean;
}

/** 悬停略作等待，点击和键盘操作立即响应。浮层与按钮共享移出缓冲。 */
export function HoverPreview({
  label, children, className, buttonClassName, panelClassName, name, busy, wide,
}: HoverPreviewProps) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const openAtPress = useRef(false);
  const timer = useRef<number>();
  const [phase, setPhase] = useState<"closed" | "open" | "closing">("closed");
  const open = phase === "open";

  function show() {
    window.clearTimeout(timer.current);
    setPhase("open");
  }
  function hide() {
    window.clearTimeout(timer.current);
    setPhase((current) => current === "closed" ? current : "closing");
  }

  useLayoutEffect(() => () => window.clearTimeout(timer.current), []);
  useLayoutEffect(() => {
    if (phase === "closing") {
      // 无过渡事件（如系统关闭动画）时也要移除节点。
      const cleanup = window.setTimeout(() => setPhase("closed"), 150);
      return () => window.clearTimeout(cleanup);
    }
    const button = trigger.current;
    const popup = panel.current;
    if (!open || !button || !popup) return;

    let anchorTop: number;
    let anchorLeft: number;
    const place = () => {
      const rect = button.getBoundingClientRect();
      anchorTop = rect.top;
      anchorLeft = rect.left;
      const width = document.documentElement.clientWidth;
      if (wide) popup.style.width = Math.min(width - 16, Math.max(352, rect.width)) + "px";
      const above = rect.top - 8;
      const below = window.innerHeight - rect.bottom - 8;
      const up = below < popup.scrollHeight + 2 && above > below;
      const left = Math.min(rect.left, width - popup.offsetWidth - 8);
      popup.dataset.side = up ? "top" : "bottom";
      Object.assign(popup.style, {
        left: Math.max(8, left) + "px",
        top: up ? "auto" : rect.bottom + "px",
        bottom: up ? window.innerHeight - rect.top + "px" : "auto",
        maxHeight: Math.max(0, up ? above : below) + "px",
      });
    };
    const dismiss = (event: Event) => {
      if (event.target instanceof Node && (popup.contains(event.target) || button.contains(event.target))) return;
      // 按钮滚动到可见区后，浏览器可能在点击之后才派发这次 scroll。
      if (event.type === "scroll") {
        const rect = button.getBoundingClientRect();
        if (rect.top === anchorTop && rect.left === anchorLeft) return;
      }
      hide();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") hide();
    };
    place();
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(place) : null;
    observer?.observe(button);
    observer?.observe(popup);
    window.addEventListener("resize", place);
    document.addEventListener("scroll", dismiss, true);
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", place);
      document.removeEventListener("scroll", dismiss, true);
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [phase, open, wide]);

  return (
    <div className={className}
      onMouseEnter={() => {
        window.clearTimeout(timer.current);
        if (phase === "closed") timer.current = window.setTimeout(show, wide ? 120 : 75);
        else show();
      }}
      onMouseLeave={() => {
        window.clearTimeout(timer.current);
        if (open) timer.current = window.setTimeout(hide, 90);
      }}
      onBlur={(event) => {
        if (!panel.current?.contains(event.relatedTarget) && !trigger.current?.contains(event.relatedTarget)) hide();
      }}>
      <button ref={trigger} type="button" className={buttonClassName}
        aria-label={wide ? undefined : name}
        aria-expanded={open} aria-controls={open ? id : undefined}
        aria-describedby={!wide && open ? id : undefined}
        onPointerDown={() => { openAtPress.current = open; }}
        onFocus={show}
        onClick={(event) => {
          // 点按会先触发 focus，按下时的开合状态决定本次操作。
          if (event.detail ? openAtPress.current : open) hide();
          else show();
        }}
        onKeyDown={(event) => {
          if (!open || !panel.current) return;
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            panel.current.scrollTop += event.key === "ArrowDown" ? 48 : -48;
          }
        }}>
        {label}
      </button>
      {phase !== "closed" && createPortal(
        <div id={id} ref={panel} role={wide ? "region" : "tooltip"} aria-label={wide ? name : undefined}
          aria-hidden={!open} aria-busy={busy} data-open={open} tabIndex={-1}
          className={cn(
            "hover-preview fixed z-50 overflow-y-auto overscroll-contain rounded-xl border bg-card shadow-xl",
            "data-[side=bottom]:rounded-t-none data-[side=bottom]:border-t-0",
            "data-[side=top]:rounded-b-none data-[side=top]:border-b-0",
            panelClassName,
          )}
          onTransitionEnd={(event) => {
            if (!open && event.target === event.currentTarget && event.propertyName === "opacity") setPhase("closed");
          }}>
          {children}
        </div>,
        document.body,
      )}
    </div>
  );
}
