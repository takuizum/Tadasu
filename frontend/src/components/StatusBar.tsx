import type { CheckStatus } from "../hooks/useFactCheck";
import { kindOf, LEVELS, type Level, UNRATED, type UnratedKind } from "../lib/confidence";
import type { CheckProgress, PlacedResult } from "../types/factcheck";

export type Scope = "cursor" | "all";

interface Props {
  status: CheckStatus;
  progress: CheckProgress | null;
  error: string | null;
  /** All current results */
  results: PlacedResult[];
  /** Number of sentences marked OK */
  approved: number;
  /** Model in use, or null when no LLM is configured (undefined while unknown) */
  llmLabel: string | null | undefined;
  /** Number of problems listed above the results */
  problems: number;
  onShowProblems(): void;
  scope: Scope;
  onScopeChange(scope: Scope): void;
}

export function StatusBar({
  status,
  progress,
  error,
  results,
  approved,
  llmLabel,
  problems,
  onShowProblems,
  scope,
  onScopeChange,
}: Props) {
  const counts = new Map<Level | UnratedKind, number>();
  for (const r of results) {
    const kind = kindOf(r);
    counts.set(kind, (counts.get(kind) ?? 0) + 1);
  }
  // Doubles as the color legend for the editor highlights
  const chips = [
    ...([1, 2, 3, 4] as const).map((l) => ({ key: l, ...LEVELS[l] })),
    { key: "inconclusive" as const, ...UNRATED.inconclusive },
    // These need something from the user, so they show only when there are any
    ...(["citation_missing", "no_evidence", "not_judged"] as const)
      .filter((k) => counts.has(k))
      .map((k) => ({ key: k, ...UNRATED[k] })),
  ];
  return (
    <footer className="flex items-center gap-4 border-t border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-600">
      <span className={status === "error" ? undefined : "shrink-0 whitespace-nowrap"}>
        {status === "checking" &&
          (progress ? `⏳ 検証中… ${progress.done} / ${progress.total} 文` : "⏳ 検証中…")}
        {status === "idle" && "✓ 待機中"}
        {status === "error" && <span className="text-red-600">⚠ {error}</span>}
      </span>
      <span className="flex shrink-0 items-center gap-1 whitespace-nowrap">
        {chips.map((c) => (
          <span key={c.key} className={`rounded px-1.5 py-0.5 ${c.badgeClass}`}>
            {c.label} {counts.get(c.key) ?? 0}
          </span>
        ))}
        <span className="rounded bg-slate-200 px-1.5 py-0.5">確認済み {approved}</span>
      </span>
      {problems > 0 && (
        <button type="button" onClick={onShowProblems} className="shrink-0 whitespace-nowrap text-amber-700 underline">
          ⚠ 要対応 {problems}
        </button>
      )}
      {llmLabel !== undefined && (
        <span className="min-w-0 truncate" title={llmLabel ?? undefined}>
          LLM: {llmLabel ?? "未設定"}
        </span>
      )}
      <label className="ml-auto flex shrink-0 items-center gap-1">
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
