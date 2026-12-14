import type { PlacedResult, VerificationStatus } from "../types/factcheck";

const STATUS_LABEL: Record<VerificationStatus, { label: string; className: string }> = {
  supported: { label: "裏付けあり", className: "bg-green-100 text-green-800" },
  partially_supported: { label: "一部裏付け", className: "bg-yellow-100 text-yellow-800" },
  contradicted: { label: "矛盾", className: "bg-red-100 text-red-800" },
  unverified: { label: "未確認", className: "bg-slate-100 text-slate-700" },
};

const PRIORITY_LABEL = ["修正不要", "軽微", "推奨", "強く推奨"];

interface Props {
  results: PlacedResult[];
  activeId: string | null;
  onSelect(result: PlacedResult): void;
  onApply(result: PlacedResult): void;
}

export function InspectorPane({ results, activeId, onSelect, onApply }: Props) {
  if (results.length === 0) {
    return <p className="p-4 text-sm text-slate-500">表示する検証結果はありません。</p>;
  }
  return (
    <ul className="space-y-3 p-3">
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
              <span className="text-xs text-slate-500">
                書き直し: {PRIORITY_LABEL[r.rewrite_priority] ?? r.rewrite_priority}
              </span>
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
                    const primaryUrl = ev.pdf_url ?? ev.url;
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
                          {ev.pdf_url && ev.url && (
                            <a
                              href={ev.url}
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
