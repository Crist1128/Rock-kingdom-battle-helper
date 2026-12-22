import { ApiError } from "@/lib/api";

export function InfoMini({ label, value }: { label: string; value: string }) {
  return <div className="min-w-0 break-words rounded-xl bg-raised p-2"><div className="text-xs text-muted-foreground">{label}</div><div className="font-mono font-semibold">{value}</div></div>;
}

export function ErrorBox({ text }: { text: string }) {
  return <div className="rounded-2xl border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive whitespace-pre-line">{text}</div>;
}

export function toNumber(value: string, fallback: number): number {
  if (!value.trim()) return fallback;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

export function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let size = value;
  let unitIndex = 0;
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024;
    unitIndex += 1;
  }
  return `${size.toFixed(unitIndex === 0 ? 0 : 1)} ${units[unitIndex]}`;
}

export function getApiErrorText(error: unknown): string | null {
  if (!error) return null;
  if (error instanceof ApiError) {
    if (typeof error.detail === "string") return error.detail;
    if (error.detail && typeof error.detail === "object" && "detail" in error.detail) {
      const detail = (error.detail as { detail?: unknown }).detail;
      if (typeof detail === "string") return detail;
      if (detail && typeof detail === "object") {
        const data = detail as { message?: unknown; hint?: unknown; code?: unknown };
        const message = typeof data.message === "string" ? data.message : JSON.stringify(detail);
        const hint = typeof data.hint === "string" ? `\n${data.hint}` : "";
        return `${message}${hint}`;
      }
      return JSON.stringify(detail);
    }
    return error.message;
  }
  return error instanceof Error ? error.message : String(error);
}
