import { useState } from "react";
import { suggest } from "../lib/api";
import { suggestRequest } from "../lib/suggestion";
import type { PlacedResult } from "../types/factcheck";

/** "修正案を作る" button, then the rewrite to apply. Give it a `key` that changes with the
 * verdict, so that a rewrite made for an older verdict is never shown. */
export function SuggestionBox({
  result,
  onApply,
}: {
  result: PlacedResult;
  onApply(suggestion: string): void;
}) {
  const [busy, setBusy] = useState(false);
  const [suggestion, setSuggestion] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const ask = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const r = await suggest(suggestRequest(result));
      setSuggestion(r.suggestion);
      setMessage(r.message);
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (suggestion) {
    return (
      <div className="mb-2 rounded border border-slate-200 text-xs">
        <p className="bg-red-50 px-2 py-1 text-red-800 line-through">{result.claim.text}</p>
        <p className="bg-green-50 px-2 py-1 text-green-800">{suggestion}</p>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onApply(suggestion);
          }}
          className="m-1 rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700"
        >
          修正案を適用
        </button>
      </div>
    );
  }
  return (
    <div className="mb-2 text-xs">
      <button
        type="button"
        disabled={busy}
        onClick={(e) => {
          e.stopPropagation();
          void ask();
        }}
        className="rounded border border-blue-300 px-2 py-1 text-blue-700 hover:bg-blue-50 disabled:opacity-50"
      >
        {busy ? "作成中…" : "修正案を作る"}
      </button>
      {message && <p className="mt-1 text-slate-600">{message}</p>}
    </div>
  );
}
