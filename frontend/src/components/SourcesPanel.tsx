import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  addUrlSource,
  deleteSource,
  getPaperpileStatus,
  listSources,
  setSourceKey,
  syncPaperpile,
  uploadPdfSource,
} from "../lib/api";
import type { PaperpileStatus, SourceInfo } from "../types/factcheck";
import { safeHref } from "../lib/safeUrl";
import { CitationHelp } from "./CitationHelp";
import { PaperpileLibraryBox } from "./PaperpileLibraryBox";
import { SourceKey } from "./SourceKey";

interface Props {
  /** For the papers cited in it */
  doc?: string;
  /** Called after sources change, so the document can be re-checked with them. */
  onChanged(): void;
  /** The first-run guide has its own Paperpile part */
  hidePaperpile?: boolean;
}

export function SourcesPanel({ doc = "", onChanged, hidePaperpile = false }: Props) {
  const [sources, setSources] = useState<SourceInfo[]>([]);
  const [paperpile, setPaperpile] = useState<PaperpileStatus | null>(null);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const [srcList, ppStatus] = await Promise.all([listSources(), getPaperpileStatus()]);
      setSources(srcList);
      setPaperpile(ppStatus);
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

  const onFiles = async (files: File[]) => {
    if (!files.length) return;
    await run(`PDFを読み込み中…（${files.length} 件）`, async () => {
      for (const f of files) await uploadPdfSource(f);
    });
  };

  const onDelete = (s: SourceInfo) => {
    if (!confirm(`「${s.title}」を資料から削除しますか？`)) return;
    void run("削除中…", () => deleteSource(s.id));
  };

  const onSyncPaperpile = async () => {
    setBusy("Paperpileを同期中…");
    setError(null);
    try {
      const next = await syncPaperpile();
      setPaperpile(next);
      const st = next.last_sync;
      if (st && st.indexed + st.relinked + st.bib_indexed + st.removed > 0) {
        onChanged();
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4 p-3 text-sm">
      {paperpile && !hidePaperpile && (
        <section className="rounded-lg border border-slate-200 bg-white p-3 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-medium text-slate-800">
              <span>📚 Paperpile ライブラリ</span>
              {paperpile.auto_sync && (
                <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                  自動同期ON
                </span>
              )}
            </div>
            {paperpile.configured && !paperpile.uses_api && (
              <button
                type="button"
                onClick={() => void onSyncPaperpile()}
                disabled={busy !== null}
                className="rounded border border-slate-300 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
              >
                今すぐ同期
              </button>
            )}
          </div>

          {paperpile.uses_api ? (
            <PaperpileLibraryBox doc={doc} onChanged={onChanged} />
          ) : (
            <div className="text-xs text-slate-600 space-y-0.5">
              <div>
                登録論文: <span className="font-medium text-slate-800">{paperpile.total_papers}</span>{" "}
                本（PDF {paperpile.pdf_papers}
                {paperpile.bib_only_papers > 0 && ` / Abstractのみ ${paperpile.bib_only_papers}`}）
                ・ 引用キー対応 <span className="font-medium">{paperpile.linked_papers}</span> 本 ・{" "}
                {paperpile.total_chunks} 区画
              </div>
              {paperpile.unmatched_pdfs > 0 && (
                <div className="text-amber-700">
                  BibTeX未対応のPDF: {paperpile.unmatched_pdfs} 本
                </div>
              )}
              {!paperpile.configured && (
                <div className="text-slate-400">
                  「設定」タブで Paperpile の APIキーか PDF フォルダを指定すると、ここから同期できます。
                </div>
              )}
              {paperpile.last_synced_at && paperpile.last_sync && (
                <div className="text-slate-400">
                  最終同期: {new Date(paperpile.last_synced_at * 1000).toLocaleTimeString("ja-JP")}（新規{" "}
                  {paperpile.last_sync.indexed} / 書誌更新 {paperpile.last_sync.relinked}
                  {paperpile.last_sync.bib_indexed > 0 &&
                    ` / Abstract ${paperpile.last_sync.bib_indexed}`}
                  {paperpile.last_sync.removed > 0 && ` / 削除 ${paperpile.last_sync.removed}`} / 未変更{" "}
                  {paperpile.last_sync.unchanged}）
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {!hidePaperpile && <CitationHelp />}

      <p className="text-xs text-slate-500">
        追加したWebページやPDFには引用キーが付き、Paperpileの論文と同じように引用できます。引用のない文では、ほかの資料と一緒に検索します。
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
            const selected = Array.from(e.target.files ?? []);
            e.target.value = "";
            void onFiles(selected);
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
                <SourceKey
                  citationKey={s.citation_key}
                  disabled={busy !== null}
                  onRename={(key) => run("引用キーを変更中…", () => setSourceKey(s.id, key))}
                />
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
