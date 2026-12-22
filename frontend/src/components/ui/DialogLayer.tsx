import { useLayoutEffect, useRef, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/** 由浏览器限制焦点范围并在关闭后恢复到入口，避免抽屉受页面动画的定位影响。 */
export function DialogLayer({ title, onDismiss, children, alert = false }: {
  title: string;
  onDismiss: () => void;
  children: ReactNode;
  alert?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    dialog.querySelector<HTMLElement>("[data-initial-focus]")?.focus({ preventScroll: true });
    return () => dialog.close();
  }, []);

  return (
    <dialog ref={ref} aria-label={title} role={alert ? "alertdialog" : "dialog"} aria-modal="true"
      className={cn("fixed inset-0 m-0 h-full max-h-none w-full max-w-none overflow-hidden bg-transparent p-0 text-foreground backdrop:bg-transparent open:flex",
        alert ? "items-center justify-center p-4" : "justify-end")}
      onCancel={(event) => {
        event.preventDefault();
        onDismiss();
      }}>
      {children}
    </dialog>
  );
}
