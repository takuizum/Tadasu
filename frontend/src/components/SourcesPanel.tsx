import { type FormEvent, useCallback, useEffect, useState } from "react";
import { addUrlSource, deleteSource, listSources, uploadPdfSource } from "../lib/api";
import type { SourceInfo } from "../types/factcheck";
import { safeHref } from "../lib/safeUrl";

interface Props {
  /** Called after sources change, so the document can be re-checked with them. */
  onChanged(): void;
}

export function SourcesPanel({ onChanged }: Props) {
  const [sources, setSources] = useState<SourceInfo[]>([]);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setSources(await listSources());
    } catch (e) {
      setError(`一覧を取得できませんでした: ${(e as Error).message}`);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const run = async (label: string, action: () => Promise<unknown>) => {
    setBusy(label);
    setError(null);
    try {
      await action();
      await reload();
      onChanged();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(null);
    }
  };

  const onAddUrl = async (e: FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    if (await run("ページを取得中…", () => addUrlSource(url.trim()))) setUrl("");
  };

  const onFiles = async (files: FileList | null) => {
    if (!files?.length) return;
    await run(`PDFを読み込み中…（${files.length} 件）`, async () => {
      for (const f of Array.from(files)) await uploadPdfSource(f);
    });
  };

  const onDelete = (s: SourceInfo) => {
    if (!confirm(`「${s.title}」を資料から削除しますか？`)) return;
    void run("削除中…", () => deleteSource(s.id));
  };

  return (
    <div className="space-y-4 p-3 text-sm">
      <p className="text-xs text-slate-500">
        追加したWebページやPDFは、Paperpileの論文と同じように根拠として検索されます。
      </p>

      <form onSubmit={onAddUrl} className="flex gap-2">
        <input
          type="url"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://… （WebページまたはPDFのURL）"
          className="min-w-0 flex-1 rounded border border-slate-300 px-2 py-1"
          disabled={busy !== null}
        />
        <button
          type="submit"
          disabled={busy !== null || !url.trim()}
          className="rounded bg-blue-600 px-3 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
        >
          追加
        </button>
      </form>

      <label className="block cursor-pointer rounded border border-dashed border-slate-300 p-3 text-center text-slate-600 hover:bg-white">
        PDFファイルを選択して追加
        <input
          type="file"
          accept="application/pdf,.pdf"
          multiple
          className="hidden"
          disabled={busy !== null}
          onChange={(e) => {
            void onFiles(e.target.files);
            e.target.value = "";
          }}
        />
      </label>

      {busy && <p className="text-xs text-slate-500">⏳ {busy}</p>}
      {error && <p className="text-xs text-red-600">⚠ {error}</p>}

      {sources.length === 0 ? (
        <p className="text-xs text-slate-500">追加した資料はまだありません。</p>
      ) : (
        <ul className="space-y-2">
          {sources.map((s) => (
            <li
              key={s.id}
              className="flex items-start gap-2 rounded-lg border border-slate-200 bg-white p-2"
            >
              <span>{s.kind === "web" ? "🌐" : "📄"}</span>
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium" title={s.title}>
                  {safeHref(s.url) ? (
                    <a href={safeHref(s.url)} target="_blank" rel="noreferrer" className="underline">
                      {s.title}
                    </a>
                  ) : (
                    s.title
                  )}
                </div>
                <div className="text-xs text-slate-500">
                  {new Date(s.added_at * 1000).toLocaleString("ja-JP")} ・ {s.chunks} 区画
                </div>
              </div>
              <button
                type="button"
                onClick={() => onDelete(s)}
                disabled={busy !== null}
                className="text-xs text-slate-400 hover:text-red-600"
                aria-label={`${s.title} を削除`}
              >
                削除
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
