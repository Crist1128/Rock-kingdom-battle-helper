import * as React from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "./button";
import { DialogLayer } from "./DialogLayer";

interface SheetProps {
  open: boolean;
  title: string;
  description?: string;
  onClose: () => void;
  children: React.ReactNode;
  widthClassName?: string;
}

export function Sheet({ open, title, description, onClose, children, widthClassName }: SheetProps) {
  const [rendered, setRendered] = React.useState(open);
  const [isClosing, setIsClosing] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setRendered(true);
      setIsClosing(false);
      return;
    }

    if (!rendered) return;

    setIsClosing(true);
    const timer = window.setTimeout(() => {
      setRendered(false);
      setIsClosing(false);
    }, 170);
    return () => window.clearTimeout(timer);
  }, [open, rendered]);

  if (!rendered) return null;

  const requestClose = () => {
    if (!isClosing) onClose();
  };

  return (
    <DialogLayer title={title} onDismiss={requestClose}>
      <button
        type="button"
        tabIndex={-1}
        className={cn(
          "absolute inset-0 bg-black/60 backdrop-blur-sm",
          isClosing ? "animate-overlay-out" : "animate-overlay-in",
        )}
        onClick={requestClose}
        aria-label="关闭抽屉背景"
      />
      <aside
        className={cn(
          "relative h-full w-[520px] max-w-full overflow-y-auto overscroll-contain border-l border-border/80 bg-card/95 shadow-2xl backdrop-blur-md transition-colors duration-150",
          isClosing ? "animate-sheet-out" : "animate-sheet-in",
          widthClassName,
        )}
      >
        <div className="sticky top-0 z-10 flex items-start justify-between border-b border-border/70 bg-card/90 p-5 backdrop-blur transition-colors duration-150">
          <div>
            <h2 className="text-base font-semibold tracking-wide">{title}</h2>
            {description ? <p className="mt-1 text-xs text-muted-foreground">{description}</p> : null}
          </div>
          <Button type="button" aria-label="关闭抽屉" data-initial-focus variant="ghost" size="sm" onClick={requestClose}>
            <X className="h-4 w-4" />
          </Button>
        </div>
        <div className="p-5">{children}</div>
      </aside>
    </DialogLayer>
  );
}
