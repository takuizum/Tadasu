import type { ReactNode } from "react";
import { formatProbability, styleOf } from "../lib/confidence";
import { PRIORITY_LABEL, REVIEW_LABEL, REVIEW_NOTE, scopeNote, STATUS_LABEL } from "../lib/labels";
import type { PlacedResult } from "../types/factcheck";
import { canFindCitations, type CitationSearch } from "../lib/citationSearch";
import { safeHref } from "../lib/safeUrl";
import type { CitationLoader } from "../lib/loadCitations";
import { canSuggest } from "../lib/suggestion";
import { CitationBox } from "./CitationBox";
import { CitationLoadBox } from "./CitationLoadBox";
import { SuggestionBox } from "./SuggestionBox";

interface Props {
  results: PlacedResult[];
  /** Problems that keep claims from being checked (NoticeBanner) */
  banner: ReactNode;
  activeId: string | null;
  /** true: also list claims judged likely (not highlighted in the editor) */
  showAll: boolean;
  onShowAllChange(showAll: boolean): void;
  /** Look for papers to cite for every sentence without a citation, and list them all */
  autoCite: boolean;
  onAutoCiteChange(autoCite: boolean): void;
  citationSearch: CitationSearch;
  onCite(result: PlacedResult, citationKey: string): void;
  onSelect(result: PlacedResult): void;
  onApply(result: PlacedResult, suggestion: string): void;
  onApprove(result: PlacedResult): void;
  citationLoader: CitationLoader;
}

export function InspectorPane(props: Props) {
  const { results, banner, showAll, onShowAllChange, autoCite, onAutoCiteChange } = props;
  return (
    <div className="space-y-3 p-3">
      {banner}
      <label className="flex items-center gap-1 text-xs text-slate-600">
        <input type="checkbox" checked={showAll} onChange={(e) => onShowAllChange(e.target.checked)} />
        確からしい文・判断できない文も表示する（通常は「不確か」「疑わしい」「要確認」と手動検証の文だけ）
      </label>
      <label className="flex items-center gap-1 text-xs text-slate-600">
        <input
          type="checkbox"
          checked={autoCite}
          onChange={(e) => onAutoCiteChange(e.target.checked)}
        />
        引用のない文に、引用候補を自動で探す（1文につき LLM を最大3回ほど多く呼びます）
      </label>
      {results.length === 0 ? (
        <p className="text-sm text-slate-500">要確認の文はありません。</p>
      ) : (
        <ResultList {...props} />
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
  autoCite,
  citationSearch,
  onCite,
  citationLoader,
}: Props) {
  return (
    <ul className="space-y-3">
      {results.map((r) => {
        const status = r.status === "unverified" ? null : STATUS_LABEL[r.status];
        return (
          <li
            key={r.claim.id}
            onClick={() => onSelect(r)}
            className={`cursor-pointer rounded-lg border bg-white p-3 text-sm shadow-sm ${
              r.claim.id === activeId ? "border-blue-400" : "border-slate-200"
            }`}
          >
            <div className="mb-2 flex flex-wrap items-center gap-2">
              {status && (
                <span className={`rounded px-2 py-0.5 text-xs font-medium ${status.className}`}>
                  {status.label}
                </span>
              )}
              <span className={`rounded px-2 py-0.5 text-xs ${styleOf(r).badgeClass}`}>
                {styleOf(r).label}
                {r.probability !== null && ` ${formatProbability(r.probability)}`}
              </span>
              {r.needs_review && (
                <span className="shrink-0 rounded bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-900 ring-1 ring-amber-300">
                  {REVIEW_LABEL}
                </span>
              )}
              {r.manual && (
                <span className="rounded bg-indigo-50 px-2 py-0.5 text-xs text-indigo-700">手動</span>
              )}
              <span className="ml-auto text-xs text-slate-500">
                {/* Without a verdict there is nothing to say about rewriting */}
                {status && `書き直し: ${PRIORITY_LABEL[r.rewrite_priority] ?? r.rewrite_priority}`}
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
            {scopeNote(r) && <p className="mb-2 text-xs text-slate-400">{scopeNote(r)}</p>}
            <CitationLoadBox result={r} loader={citationLoader} />
            {r.needs_review && (
              <p className="mb-2 rounded bg-amber-50 px-2 py-1 text-xs text-amber-900">{REVIEW_NOTE}</p>
            )}

            {canSuggest(r) && (
              <SuggestionBox
                key={`${r.claim.text}\0${r.rationale}`}
                result={r}
                onApply={(suggestion) => onApply(r, suggestion)}
              />
            )}

            {canFindCitations(r) && (
              <CitationBox
                key={`cite\0${r.context ?? ""}\0${r.claim.text}`}
                result={r}
                search={citationSearch}
                auto={autoCite}
                onCite={(key) => onCite(r, key)}
              />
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
                          <span className="text-slate-400">[{i + 1}]</span>{" "}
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
