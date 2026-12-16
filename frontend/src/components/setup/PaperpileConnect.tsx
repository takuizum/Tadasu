import { type FormEvent, useState } from "react";
import { syncPaperpile, testConnection, updateSettings } from "../../lib/api";
import type { SettingsInfo } from "../../types/factcheck";
import { PaperpileKeyHint } from "../PaperpileApi";
import { PaperpileLibraryBox } from "../PaperpileLibraryBox";
import { INPUT, SECONDARY } from "./parts";

interface Props {
  doc: string;
  info: SettingsInfo;
  onSaved(info: SettingsInfo): void;
  onChanged(): void;
}

/** Connect to the Paperpile API, then choose papers from the list */
export function PaperpileConnect({ doc, info, onSaved, onChanged }: Props) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [connections, setConnections] = useState(0);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const changes = { paperpile_api_key: key.trim() };
      const test = await testConnection("paperpile", changes);
      if (!test.ok) throw new Error(test.message);
      const saved = await updateSettings({ ...changes, paperpile_auto_sync: true });
      await syncPaperpile();
      onSaved(saved);
      setKey("");
      setConnections((n) => n + 1);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-2 space-y-3">
      <form onSubmit={onSubmit} className="space-y-2">
        <label className="block space-y-0.5">
          <span className="text-xs font-medium text-slate-700">Paperpile の APIキー</span>
          <input
            type="password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder={
              info.secrets_set.paperpile_api_key
                ? "設定済み（変更するときだけ入力）"
                : "貼り付けてください"
            }
            disabled={busy}
            autoComplete="off"
            className={INPUT}
          />
        </label>
        <p className="text-xs text-slate-500">
          <PaperpileKeyHint />
        </p>
        <button type="submit" disabled={busy || !key.trim()} className={SECONDARY}>
          {busy ? "接続しています…" : "接続して一覧を取得"}
        </button>
        {error && (
          <p role="alert" className="text-xs text-red-600">
            ⚠ {error}
          </p>
        )}
      </form>
      {info.secrets_set.paperpile_api_key && (
        <PaperpileLibraryBox key={connections} doc={doc} onChanged={onChanged} />
      )}
    </div>
  );
}
