import { useCallback, useEffect, useRef, useState } from "react";
import {
  getPaperpileLibrary,
  getPaperpileStatus,
  selectPapers,
  syncPaperpile,
} from "../lib/api";
import { citedItems } from "../lib/library";
import { safeHref } from "../lib/safeUrl";
import type { LibraryItem, PaperpileStatus } from "../types/factcheck";
import { SyncProgress } from "./PaperpileApi";
import { PaperpilePicker } from "./PaperpilePicker";

const BUTTON =
  "rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50";

/** Longer lists start closed */
const OPEN_UP_TO = 10;

interface Props {
  doc: string;
  /** The evidence changed */
  onChanged(): void;
}

/** The library read through the Paperpile API: refresh the list, choose papers, follow progress */
export function PaperpileLibraryBox({ doc, onChanged }: Props) {
  const [status, setStatus] = useState<PaperpileStatus | null>(null);
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [picking, setPicking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reloadItems = useCallback(() => {
    getPaperpileLibrary().then(
      (library) => setItems(library.items),
      () => undefined,
    );
  }, []);

  useEffect(() => {
    getPaperpileStatus()
      .then(setStatus)
      .catch((e: Error) => setError(e.message));
    reloadItems();
  }, [reloadItems]);

  // Reading goes on at the server; follow it until it ends
  const running = status?.progress != null;
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) {
      reloadItems();
      onChanged();
    }
    wasRunning.current = running;
    if (!running) return;
    const timer = setInterval(
      () => void getPaperpileStatus().then(setStatus, () => undefined),
      1000,
    );
    return () => clearInterval(timer);
    // Only the start and the end matter here
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running]);

  const run = async (action: () => Promise<PaperpileStatus>) => {
    setError(null);
    try {
      followed(await action());
    } catch (e) {
      setError((e as Error).message);
    }
  };
  /** Small changes are done before the answer arrives, so there may be nothing to follow */
  const followed = (next: PaperpileStatus) => {
    setStatus(next);
    reloadItems();
    if (!next.progress) onChanged();
  };

  if (!status) return error ? <p className="text-xs text-red-600">⚠ {error}</p> : null;

  const missing = citedItems(doc, items).filter((i) => !i.selected);
  const selected = items.filter((i) => i.selected);
  const failed = status.last_sync?.failed ?? 0;
  const problem = error ?? (running ? null : status.sync_error);

  return (
    <div className="space-y-2 text-xs text-slate-600">
      {status.library_total > 0 && (
        <p>
          一覧 {status.library_total} 件のうち、根拠に使うのは{" "}
          <span className="font-medium text-slate-800">{status.library_selected}</span> 件
          {status.total_papers > 0 &&
            `（PDF ${status.pdf_papers} / Abstract だけ ${status.bib_only_papers}）`}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setPicking(true)}
          disabled={status.library_total === 0}
          className={BUTTON}
        >
          文献を選ぶ
        </button>
        <button
          type="button"
          onClick={() => void run(syncPaperpile)}
          disabled={running}
          className={BUTTON}
        >
          一覧を更新
        </button>
        {status.library_refreshed_at && (
          <span className="text-slate-400">
            {new Date(status.library_refreshed_at * 1000).toLocaleString("ja-JP", {
              dateStyle: "short",
              timeStyle: "short",
            })}{" "}
            に取得
          </span>
        )}
      </div>
      {status.progress && <SyncProgress progress={status.progress} />}
      {!running && missing.length > 0 && (
        <p className="rounded bg-amber-50 p-2 text-amber-800">
          本文で引用している {missing.length} 件を、まだ根拠に使っていません。{" "}
          <button
            type="button"
            onClick={() => void run(() => selectPapers({ add: missing.map((i) => i.id) }))}
            className="font-medium underline"
          >
            読み込む
          </button>
        </p>
      )}
      {!running && failed > 0 && (
        <p className="text-amber-700">
          PDF を読み込めなかった文献が {failed} 件あります（Abstract
          があれば代わりに使います）。「一覧を更新」でもう一度試します。
        </p>
      )}
      {problem && (
        <p role="alert" className="text-red-600">
          ⚠ {problem}
        </p>
      )}
      {selected.length > 0 && (
        <details open={selected.length <= OPEN_UP_TO}>
          <summary className="cursor-pointer font-medium text-slate-700">
            根拠に使っている文献（{selected.length} 件）
          </summary>
          <ul className="mt-1 max-h-80 divide-y divide-slate-100 overflow-auto">
            {selected.map((i) => (
              <SelectedPaper
                key={i.id}
                item={i}
                reading={running}
                onRemove={() => void run(() => selectPapers({ remove: [i.id] }))}
              />
            ))}
          </ul>
        </details>
      )}
      {picking && (
        <PaperpilePicker doc={doc} onSaved={followed} onClose={() => setPicking(false)} />
      )}
    </div>
  );
}

interface SelectedPaperProps {
  item: LibraryItem;
  reading: boolean;
  onRemove(): void;
}

function SelectedPaper({ item, reading, onRemove }: SelectedPaperProps) {
  const title = item.title ?? item.citation_key;
  const href = safeHref(item.view_url);
  return (
    <li className="flex items-start gap-2 py-1.5">
      <div className="min-w-0 flex-1">
        {href ? (
          <a
            href={href}
            target="_blank"
            rel="noreferrer"
            title="Paperpile で PDF を開く"
            className="text-slate-800 underline"
          >
            {title}
          </a>
        ) : (
          <span className="text-slate-800">{title}</span>
        )}
        <div className="truncate text-slate-500">
          {[item.authors, item.year].filter(Boolean).join("・")}
          <span className="ml-1 text-slate-400">@{item.citation_key}</span>
        </div>
      </div>
      <span className={`shrink-0 ${item.content ? "text-slate-500" : "text-amber-700"}`}>
        {item.content === "pdf"
          ? "PDF"
          : reading && item.has_pdf
            ? "読み込み中"
            : item.content === "abstract"
              ? "Abstract だけ"
              : "本文なし"}
      </span>
      <button
        type="button"
        onClick={onRemove}
        title="根拠に使うのをやめる（Paperpile からは消えません）"
        aria-label={`「${title}」を根拠から外す`}
        className="shrink-0 text-slate-500 underline hover:text-red-600"
      >
        外す
      </button>
    </li>
  );
}
