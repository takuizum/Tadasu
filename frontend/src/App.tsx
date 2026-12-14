import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EditorPane, type EditorHandle } from "./components/EditorPane";
import { InspectorPane } from "./components/InspectorPane";
import { SourcesPanel } from "./components/SourcesPanel";
import { type Scope, StatusBar } from "./components/StatusBar";
import { useFactCheck } from "./hooks/useFactCheck";
import { listCitations } from "./lib/api";
import type { CitationCandidate, PlacedResult } from "./types/factcheck";

const INITIAL_DOC = `# Tadasu

ここに文章を書くと、入力が止まってから数秒後に主張ごとの検証結果が右ペインに表示されます。

深層学習は2012年の ImageNet コンペティションを契機に大きく進展した [@krizhevsky2012]。
`;

export default function App() {
  const editorRef = useRef<EditorHandle>(null);
  const [doc, setDoc] = useState(INITIAL_DOC);
  const [sentenceEnded, setSentenceEnded] = useState(false);
  const [cursor, setCursor] = useState(0);
  const [scope, setScope] = useState<Scope>("all");
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tab, setTab] = useState<"results" | "sources">("results");
  const [citations, setCitations] = useState<CitationCandidate[]>([]);
  const { results, sourceDoc, status, error, recheckAll } = useFactCheck(doc, sentenceEnded);

  const reloadCitations = useCallback(async () => {
    try {
      setCitations(await listCitations());
    } catch {
      // Non-fatal: editor continues working without citation autocomplete
    }
  }, []);

  useEffect(() => {
    void reloadCitations();
  }, [reloadCitations]);

  const onSourcesChanged = useCallback(() => {
    void reloadCitations();
    recheckAll();
  }, [reloadCitations, recheckAll]);

  const onChange = useCallback((next: string, ended: boolean) => {
    setDoc(next);
    setSentenceEnded(ended);
  }, []);

  const visible = useMemo(() => {
    // Results are only positionally accurate for sourceDoc; cursor filtering is best effort
    if (scope === "all") return results;
    return results.filter((r) => r.from <= cursor && cursor <= r.to);
  }, [results, scope, cursor]);

  const onApply = (r: PlacedResult) => {
    if (!r.suggestion) return;
    const ok = editorRef.current?.replace(r.from, r.to, r.claim.text, r.suggestion);
    if (!ok) alert("本文が変更されているため適用できませんでした。再検証を待ってください。");
  };

  return (
    <div className="flex h-full flex-col">
      <main className="grid min-h-0 flex-1 grid-cols-[3fr_2fr]">
        <section className="min-h-0 border-r border-slate-200">
          <EditorPane
            ref={editorRef}
            initialDoc={INITIAL_DOC}
            results={results}
            sourceDoc={sourceDoc}
            activeId={activeId}
            citations={citations}
            onChange={onChange}
            onCursor={setCursor}
          />
        </section>
        <aside className="flex min-h-0 flex-col bg-slate-50">
          <nav className="flex border-b border-slate-200 text-sm">
            {(
              [
                ["results", "検証結果"],
                ["sources", "資料"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setTab(key)}
                className={`px-4 py-2 ${
                  tab === key
                    ? "border-b-2 border-blue-600 font-medium text-blue-700"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                {label}
              </button>
            ))}
          </nav>
          <div className="min-h-0 flex-1 overflow-auto">
            {tab === "results" ? (
              <InspectorPane
                results={visible}
                activeId={activeId}
                onSelect={(r) => setActiveId(r.claim.id)}
                onApply={onApply}
              />
            ) : (
              <SourcesPanel onChanged={onSourcesChanged} />
            )}
          </div>
        </aside>
      </main>
      <StatusBar
        status={status}
        error={error}
        total={results.length}
        flagged={results.filter((r) => r.rewrite_priority >= 2).length}
        scope={scope}
        onScopeChange={setScope}
      />
    </div>
  );
}
