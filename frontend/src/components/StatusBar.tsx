import type { CheckStatus } from "../hooks/useFactCheck";
import { LEVELS, levelOf, UNRATED } from "../lib/confidence";

export type Scope = "cursor" | "all";

interface Props {
  status: CheckStatus;
  error: string | null;
  /** Probabilities of all current results (null = not judged) */
  probabilities: (number | null)[];
  /** Number of sentences marked OK */
  approved: number;
  scope: Scope;
  onScopeChange(scope: Scope): void;
}

export function StatusBar({ status, error, probabilities, approved, scope, onScopeChange }: Props) {
  const counts = new Map<number | null, number>();
  for (const p of probabilities) {
    const level = levelOf(p);
    counts.set(level, (counts.get(level) ?? 0) + 1);
  }
  // Doubles as the color legend for the editor highlights
  const chips = [
    ...([1, 2, 3, 4] as const).map((l) => ({ key: l, ...LEVELS[l] })),
    { key: null, ...UNRATED },
  ];
  return (
    <footer className="flex items-center gap-4 border-t border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-600">
      <span>
        {status === "checking" && "⏳ 検証中…"}
        {status === "idle" && "✓ 待機中"}
        {status === "error" && <span className="text-red-600">⚠ {error}</span>}
      </span>
      <span className="flex items-center gap-1">
        {chips.map((c) => (
          <span key={String(c.key)} className={`rounded px-1.5 py-0.5 ${c.badgeClass}`}>
            {c.label} {counts.get(c.key) ?? 0}
          </span>
        ))}
        <span className="rounded bg-slate-200 px-1.5 py-0.5">確認済み {approved}</span>
      </span>
      <label className="ml-auto flex items-center gap-1">
        <input
          type="checkbox"
          checked={scope === "cursor"}
          onChange={(e) => onScopeChange(e.target.checked ? "cursor" : "all")}
        />
        カーソル位置の結果のみ表示
      </label>
    </footer>
  );
}
