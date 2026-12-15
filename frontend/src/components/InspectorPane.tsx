import { formatProbability, styleOf } from "../lib/confidence";
import { PRIORITY_LABEL, STATUS_LABEL } from "../lib/labels";
import type { PlacedResult } from "../types/factcheck";
import { safeHref } from "../lib/safeUrl";

interface Props {
  results: PlacedResult[];
  /** Warning when LLM verification is unconfigured or failing (otherwise hidden when showAll=false) */
  llmNotice?: string | null;
  activeId: string | null;
  /** true: also list claims judged likely (not highlighted in the editor) */
  showAll: boolean;
  onShowAllChange(showAll: boolean): void;
  onSelect(result: PlacedResult): void;
  onApply(result: PlacedResult): void;
  onApprove(result: PlacedResult): void;
}

export function InspectorPane(props: Props) {
  const { results, llmNotice, activeId, showAll, onShowAllChange, onSelect, onApply, onApprove } =
    props;
  return (
    <div className="space-y-3 p-3">
      {llmNotice && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-2.5 text-xs text-amber-900">
          ⚠ {llmNotice}
        </div>
      )}
      <label className="flex items-center gap-1 text-xs text-slate-600">
        <input type="checkbox" checked={showAll} onChange={(e) => onShowAllChange(e.target.checked)} />
        確からしい文も表示する（通常は「不確か」「疑わしい」と手動検証の文だけ）
      </label>
      {results.length === 0 ? (
        <p className="text-sm text-slate-500">要確認の文はありません。</p>
      ) : (
        <ResultList
          results={results}
          activeId={activeId}
          onSelect={onSelect}
          onApply={onApply}
          onApprove={onApprove}
        />
      )}
    </div>
  );
}

function ResultList({
  results,
  activeId,
  onSelect,
  onApply,
  onApprove,
}: Pick<Props, "results" | "activeId" | "onSelect" | "onApply" | "onApprove">) {
  return (
    <ul className="space-y-3">
      {results.map((r) => {
        const status = STATUS_LABEL[r.status];
        return (
          <li
            key={r.claim.id}
            onClick={() => onSelect(r)}
            className={`cursor-pointer rounded-lg border bg-white p-3 text-sm shadow-sm ${
              r.claim.id === activeId ? "border-blue-400" : "border-slate-200"
            }`}
          >
            <div className="mb-2 flex items-center gap-2">
              <span className={`rounded px-2 py-0.5 text-xs font-medium ${status.className}`}>
                {status.label}
              </span>
              <span className={`rounded px-2 py-0.5 text-xs ${styleOf(r.probability).badgeClass}`}>
                {styleOf(r.probability).label}
                {r.probability !== null && ` ${formatProbability(r.probability)}`}
              </span>
              {r.manual && (
                <span className="rounded bg-indigo-50 px-2 py-0.5 text-xs text-indigo-700">手動</span>
              )}
              <span className="ml-auto text-xs text-slate-500">
                書き直し: {PRIORITY_LABEL[r.rewrite_priority] ?? r.rewrite_priority}
              </span>
              <button
                type="button"
                title="この文を確認済みにして、文が変わるまで検証しない"
                onClick={(e) => {
                  e.stopPropagation();
                  onApprove(r);
                }}
                className="rounded border border-slate-300 px-2 py-0.5 text-xs text-slate-600 hover:bg-slate-100"
              >
                OK
              </button>
            </div>
            <p className="mb-2 text-slate-800">{r.claim.text}</p>
            <p className="mb-2 text-xs text-slate-600">{r.rationale}</p>

            {r.suggestion && (
              <div className="mb-2 rounded border border-slate-200 text-xs">
                <p className="bg-red-50 px-2 py-1 text-red-800 line-through">{r.claim.text}</p>
                <p className="bg-green-50 px-2 py-1 text-green-800">{r.suggestion}</p>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onApply(r);
                  }}
                  className="m-1 rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700"
                >
                  修正案を適用
                </button>
              </div>
            )}

            {r.evidence.length > 0 && (
              <details className="text-xs">
                <summary className="cursor-pointer text-slate-500">
                  根拠 {r.evidence.length} 件
                </summary>
                <ul className="mt-1 space-y-2">
                  {r.evidence.map((ev, i) => {
                    // pdf_url is a path our own API builds; ev.url comes from outside
                    const webUrl = safeHref(ev.url);
                    const primaryUrl = ev.pdf_url ?? webUrl;
                    return (
                      <li key={i} className="border-l-2 border-slate-200 pl-2">
                        <div className="font-medium">
                          {ev.source === "local" ? "📄 " : "🌐 "}
                          {primaryUrl ? (
                            <a
                              href={primaryUrl}
                              target="_blank"
                              rel="noreferrer"
                              className="underline"
                            >
                              {ev.title}
                            </a>
                          ) : (
                            ev.title
                          )}
                          {ev.citation_key && (
                            <span className="ml-1 text-slate-400">@{ev.citation_key}</span>
                          )}
                          {ev.pdf_url && webUrl && (
                            <a
                              href={webUrl}
                              target="_blank"
                              rel="noreferrer"
                              className="ml-1.5 font-normal text-blue-600 underline"
                            >
                              DOI/Web↗
                            </a>
                          )}
                        </div>
                        <p className="text-slate-600">{ev.snippet}</p>
                      </li>
                    );
                  })}
                </ul>
              </details>
            )}
          </li>
        );
      })}
    </ul>
  );
}
