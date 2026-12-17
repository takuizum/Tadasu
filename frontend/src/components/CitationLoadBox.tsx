import { useState } from "react";
import { LOADED_NOTE, loadLabel, unloadedKeys, type CitationLoader } from "../lib/loadCitations";
import type { VerificationResult } from "../types/factcheck";

/** "Load the cited papers" on a result card. claimTooltip.ts has the same without React. */
export function CitationLoadBox({ result, loader }: { result: VerificationResult; loader: CitationLoader }) {
  const keys = unloadedKeys(result);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  if (!keys.length) return null;

  const load = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const m = await loader.load(keys);
      setMessage(m);
      setDone(m === null);
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mb-2 space-y-1 text-xs">
      {done ? (
        <p className="text-slate-500">{LOADED_NOTE}</p>
      ) : (
        <button
          type="button"
          onClick={() => void load()}
          disabled={busy}
          className="rounded border border-blue-300 px-2 py-0.5 text-blue-700 hover:bg-blue-50 disabled:opacity-50"
        >
          {busy ? "読み込み中…" : loadLabel(keys)}
        </button>
      )}
      {message && (
        <p className="text-slate-600">
          {message}{" "}
          <button type="button" onClick={loader.openSources} className="text-blue-600 underline">
            「資料」タブを開く
          </button>
        </p>
      )}
    </div>
  );
}
