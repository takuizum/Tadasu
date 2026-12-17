import { useEffect, useRef, useState } from "react";
import type { CitationSearch } from "../lib/citationSearch";
import { REVIEW_LABEL, REVIEW_NOTE, STATUS_LABEL } from "../lib/labels";
import { safeHref } from "../lib/safeUrl";
import type { CitationSearchResponse, PlacedResult } from "../types/factcheck";

/** Papers to cite for a sentence without a citation. Nothing is written into the text until the
 * user presses "引用する". Give it a `key` that changes with the sentence. */
export function CitationBox({
  result,
  search,
  auto,
  onCite,
}: {
  result: PlacedResult;
  search: CitationSearch;
  /** Look without waiting for the button */
  auto: boolean;
  onCite(citationKey: string): void;
}) {
  const query = { text: result.claim.text, context: result.context };
  const [answer, setAnswer] = useState<CitationSearchResponse | null>(() => search.known(query));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const gone = useRef<AbortController>(null);

  const ask = async () => {
    const signal = gone.current?.signal;
    setBusy(true);
    setError(null);
    try {
      const found = await search.find(query, signal);
      if (!signal?.aborted) setAnswer(found);
    } catch (e) {
      if (!signal?.aborted) setError((e as Error).message);
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    gone.current = controller;
    if (auto && !answer) void ask();
    else setBusy(false);
    return () => controller.abort();
    // `key` covers a change of the sentence
  }, [auto]);

  const message = error ?? answer?.message;
  if (!answer || (answer.message && answer.candidates.length === 0)) {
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
          {busy ? "引用候補を探しています…" : message ? "引用候補をもう一度探す" : "引用候補を探す"}
        </button>
        {message && !busy && <p className="mt-1 text-slate-600">{message}</p>}
      </div>
    );
  }
  if (answer.candidates.length === 0) {
    return (
      <p className="mb-2 text-xs text-slate-500">
        引用候補なし:{" "}
        {answer.checked === 0
          ? "近い内容の文献が、読み込んだ資料にありません。"
          : `近い文献 ${answer.checked} 件を読みましたが、この文に当たる記述は見つかりませんでした。`}
      </p>
    );
  }
  return (
    <div className="mb-2 rounded border border-slate-200 text-xs">
      <p className="border-b border-slate-200 bg-slate-50 px-2 py-1 font-medium text-slate-700">
        引用候補
      </p>
      <ul className="divide-y divide-slate-200">
        {answer.candidates.map((c) => {
          const status = c.status === "unverified" ? null : STATUS_LABEL[c.status];
          const source = c.evidence[0];
          const href = source && (source.pdf_url ?? safeHref(source.url));
          return (
            <li key={c.citation_key} className="space-y-1 px-2 py-1.5">
              <div className="flex items-start gap-2">
                {status && (
                  <span className={`shrink-0 rounded px-1.5 py-0.5 ${status.className}`}>
                    {status.label}
                  </span>
                )}
                {c.needs_review && (
                  <span
                    title={REVIEW_NOTE}
                    className="shrink-0 rounded bg-amber-50 px-1.5 py-0.5 text-amber-900 ring-1 ring-amber-300"
                  >
                    {REVIEW_LABEL}
                  </span>
                )}
                <span className="min-w-0 flex-1 break-words font-medium text-slate-800">
                  {href ? (
                    <a
                      href={href}
                      target="_blank"
                      rel="noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      className="underline"
                    >
                      {c.title}
                    </a>
                  ) : (
                    c.title
                  )}{" "}
                  <span className="break-all font-normal text-slate-500">@{c.citation_key}</span>
                </span>
                {c.status === "contradicted" ? (
                  <span className="shrink-0 text-slate-500">逆の内容</span>
                ) : (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onCite(c.citation_key);
                    }}
                    className="shrink-0 rounded bg-blue-600 px-2 py-0.5 text-white hover:bg-blue-700"
                  >
                    引用する
                  </button>
                )}
              </div>
              <p className="text-slate-600">{c.rationale}</p>
              {source && (
                <details onClick={(e) => e.stopPropagation()}>
                  <summary className="cursor-pointer text-slate-500">
                    根拠 {c.evidence.length} 件
                  </summary>
                  {c.evidence.map((ev, i) => (
                    <p key={i} className="mt-1 border-l-2 border-slate-200 pl-2 text-slate-600">
                      [{i + 1}] {ev.snippet}
                    </p>
                  ))}
                </details>
              )}
            </li>
          );
        })}
      </ul>
      {message && <p className="px-2 py-1 text-slate-600">一部の文献は照合できませんでした: {message}</p>}
    </div>
  );
}
