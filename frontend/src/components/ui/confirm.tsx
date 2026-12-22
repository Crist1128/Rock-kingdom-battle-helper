import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Button } from "@/components/ui/button";
import { DialogLayer } from "./DialogLayer";
import { cn } from "@/lib/utils";

export interface ConfirmOptions {
  title: string;
  description?: string;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
}

type ConfirmFn = (options: ConfirmOptions) => Promise<boolean>;

const ConfirmContext = createContext<ConfirmFn | null>(null);

export function useConfirm(): ConfirmFn {
  const context = useContext(ConfirmContext);
  if (!context) throw new Error("useConfirm 必须在 ConfirmProvider 内使用");
  return context;
}

interface PendingConfirm {
  options: ConfirmOptions;
  resolve: (value: boolean) => void;
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState<PendingConfirm | null>(null);
  const [isClosing, setIsClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
      }
    };
  }, []);

  const confirm = useCallback<ConfirmFn>(
    (options) =>
      new Promise<boolean>((resolve) => {
        if (closeTimerRef.current !== null) {
          window.clearTimeout(closeTimerRef.current);
          closeTimerRef.current = null;
        }
        setIsClosing(false);
        setPending({ options, resolve });
      }),
    [],
  );

  const close = useCallback(
    (value: boolean) => {
      if (!pending || isClosing) return;
      setIsClosing(true);
      closeTimerRef.current = window.setTimeout(() => {
        pending.resolve(value);
        setPending(null);
        setIsClosing(false);
        closeTimerRef.current = null;
      }, 150);
    },
    [isClosing, pending],
  );

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {pending ? (
        <DialogLayer alert title={pending.options.title} onDismiss={() => close(false)}>
          <button
            type="button"
            tabIndex={-1}
            className={cn(
              "absolute inset-0 bg-black/60 backdrop-blur-sm",
              isClosing ? "animate-overlay-out" : "animate-overlay-in",
            )}
            onClick={() => close(false)}
            aria-label="关闭确认框"
          />
          <div
            className={cn(
              "relative max-h-full w-full max-w-sm overflow-y-auto overscroll-contain rounded-xl border bg-card p-5 shadow-2xl transition-colors duration-150",
              isClosing ? "animate-modal-out" : "animate-modal-in",
              pending.options.danger && "border-destructive/30",
            )}
          >
            <h3 className="text-sm font-semibold tracking-wide">{pending.options.title}</h3>
            {pending.options.description ? (
              <p className="mt-2 whitespace-pre-line text-xs leading-5 text-muted-foreground">
                {pending.options.description}
              </p>
            ) : null}
            <div className="mt-5 flex justify-end gap-2">
              <Button variant="outline" size="sm" data-initial-focus={pending.options.danger || undefined} onClick={() => close(false)}>
                {pending.options.cancelText ?? "取消"}
              </Button>
              <Button
                variant={pending.options.danger ? "destructive" : "default"}
                size="sm"
                onClick={() => close(true)}
                data-initial-focus={!pending.options.danger || undefined}
              >
                {pending.options.confirmText ?? "确认"}
              </Button>
            </div>
          </div>
        </DialogLayer>
      ) : null}
    </ConfirmContext.Provider>
  );
}
