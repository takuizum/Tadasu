import type { Notice } from "../lib/notices";

interface Props {
  notices: Notice[];
  onRetry(): void;
  onOpenSettings(): void;
}

/** Problems that keep claims from being checked, e.g. no LLM or Ollama not running. */
export function NoticeBanner({ notices, onRetry, onOpenSettings }: Props) {
  if (notices.length === 0) return null;
  return (
    <div className="space-y-1.5" role="status">
      {notices.map((n) => (
        <p
          key={n.key}
          className={`rounded-lg border p-2.5 text-xs ${
            n.level === "error"
              ? "border-red-300 bg-red-50 text-red-900"
              : "border-amber-300 bg-amber-50 text-amber-900"
          }`}
        >
          ⚠ {n.message}
        </p>
      ))}
      <div className="flex gap-3 text-xs">
        <button type="button" onClick={onOpenSettings} className="text-blue-700 underline">
          設定を開く
        </button>
        <button type="button" onClick={onRetry} className="text-blue-700 underline">
          再検証
        </button>
      </div>
    </div>
  );
}
