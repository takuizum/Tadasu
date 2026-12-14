import type { CheckStatus } from "../hooks/useFactCheck";

export type Scope = "cursor" | "all";

interface Props {
  status: CheckStatus;
  error: string | null;
  total: number;
  flagged: number;
  scope: Scope;
  onScopeChange(scope: Scope): void;
}

export function StatusBar({ status, error, total, flagged, scope, onScopeChange }: Props) {
  return (
    <footer className="flex items-center gap-4 border-t border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-600">
      <span>
        {status === "checking" && "⏳ 検証中…"}
        {status === "idle" && "✓ 待機中"}
        {status === "error" && <span className="text-red-600">⚠ {error}</span>}
      </span>
      <span>
        主張 {total} 件 / 要確認 {flagged} 件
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
