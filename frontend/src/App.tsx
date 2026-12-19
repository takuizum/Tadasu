import { loadCitedPapers, outcomeMessage, type CitationLoader } from "./lib/loadCitations";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EditorPane, type EditorHandle } from "./components/EditorPane";
import { InspectorPane } from "./components/InspectorPane";
import { NoticeBanner } from "./components/NoticeBanner";
import { ReviewPanel } from "./components/ReviewPanel";
import { SetupGuide } from "./components/SetupGuide";
import { SettingsPanel } from "./components/SettingsPanel";
import { ShortcutsModal } from "./components/ShortcutsModal";
import { SourcesPanel } from "./components/SourcesPanel";
import { type Scope, StatusBar } from "./components/StatusBar";
import { approvalKey, useFactCheck } from "./hooks/useFactCheck";
import { findCitations, getDiagnostics, listCitations } from "./lib/api";
import { canFindCitations, CitationSearch, isLatex, withCitation } from "./lib/citationSearch";
import { isListed } from "./lib/confidence";
import { loadDocument, saveDocument } from "./lib/documentStore";
import { type FileHandle, openTextFile, saveTextFile } from "./lib/fileAccess";
import { buildNotices } from "./lib/notices";
import type { ManualRange } from "./lib/segments";
import { rememberClosed, shouldShowGuide } from "./lib/setup";
import { matchShortcut } from "./lib/shortcuts";
import type { CitationCandidate, PlacedResult, SystemDiagnostics } from "./types/factcheck";

const APPROVED_STORAGE_KEY = "tadasu.approved";
const AUTO_CITE_STORAGE_KEY = "tadasu.autoCite";

function loadApproved(): Set<string> {
  try {
    const raw = localStorage.getItem(APPROVED_STORAGE_KEY);
    return new Set(raw ? (JSON.parse(raw) as string[]) : []);
  } catch {
    return new Set();
  }
}

const INITIAL_DOC = `# Tadasu

ここに文章を書くと、入力が止まってから数秒後に主張ごとの検証結果が右ペインに表示されます。

深層学習は2012年の ImageNet コンペティションを契機に大きく進展した [@krizhevsky2012]。
`;

const AUTOSAVE_DELAY_MS = 500;

export default function App() {
  const editorRef = useRef<EditorHandle>(null);
  // Restored once: the editor owns the text afterwards
  const [restored] = useState(() => loadDocument(INITIAL_DOC));
  const [doc, setDoc] = useState(restored.doc);
  // The file the text belongs to. The handle (write access) is not kept across reloads, so
  // after a reload ⌘S asks where to save, suggesting the same name.
  const [file, setFile] = useState<{ name: string | null; handle: FileHandle | null }>({
    name: restored.fileName,
    handle: null,
  });
  const [savedDoc, setSavedDoc] = useState<string | null>(restored.savedDoc);
  const [sentenceEnded, setSentenceEnded] = useState(false);
  const [cursor, setCursor] = useState(0);
  const [hasSelection, setHasSelection] = useState(false);
  const [scope, setScope] = useState<Scope>("all");
  const [showAll, setShowAll] = useState(false);
  const [autoCite, setAutoCite] = useState(
    () => localStorage.getItem(AUTO_CITE_STORAGE_KEY) === "on",
  );
  const [citationSearch] = useState(() => new CitationSearch(findCitations));
  const [activeId, setActiveId] = useState<string | null>(null);
  const [citations, setCitations] = useState<CitationCandidate[]>([]);
  const [tab, setTab] = useState<"results" | "review" | "sources" | "settings">("results");
  const [manual, setManual] = useState<ManualRange[]>(restored.manual);
  const [excludedLines, setExcludedLines] = useState<number[]>(restored.excludedLines);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  // Claim texts the user marked OK; kept across reloads
  const [approved, setApproved] = useState<ReadonlySet<string>>(loadApproved);
  const { results, sourceDoc, status, progress, error, recheckAll, recheckAt } = useFactCheck(
    doc,
    sentenceEnded,
    manual,
    approved,
    excludedLines,
  );

  useEffect(() => {
    localStorage.setItem(APPROVED_STORAGE_KEY, JSON.stringify([...approved]));
  }, [approved]);

  useEffect(() => {
    localStorage.setItem(AUTO_CITE_STORAGE_KEY, autoCite ? "on" : "off");
  }, [autoCite]);

  // Autosave to the browser so a reload never loses text
  useEffect(() => {
    const t = setTimeout(
      () => saveDocument({ doc, manual, excludedLines, fileName: file.name, savedDoc }),
      AUTOSAVE_DELAY_MS,
    );
    return () => clearTimeout(t);
  }, [doc, manual, excludedLines, file.name, savedDoc]);

  const dirty = file.name !== null && doc !== savedDoc;
  const docRef = useRef(doc);
  docRef.current = doc;
  const fileRef = useRef(file);
  fileRef.current = file;

  const confirmDiscard = () =>
    !(file.name !== null && docRef.current !== savedDoc) ||
    window.confirm("保存していない変更があります。破棄しますか？");

  const openFile = async () => {
    if (!confirmDiscard()) return;
    try {
      const opened = await openTextFile();
      if (!opened) return;
      editorRef.current?.load(opened.text);
      setFile({ name: opened.name, handle: opened.handle });
      setSavedDoc(opened.text);
    } catch (e) {
      alert(`ファイルを開けませんでした: ${(e as Error).message}`);
    }
  };

  const newDocument = () => {
    if (!confirmDiscard()) return;
    editorRef.current?.load("");
    setFile({ name: null, handle: null });
    setSavedDoc(null);
  };

  const save = useCallback(async (saveAs = false) => {
    const text = docRef.current;
    try {
      const saved = await saveTextFile(text, fileRef.current, saveAs);
      if (!saved) return;
      setFile(saved);
      setSavedDoc(text);
    } catch (e) {
      alert(`保存できませんでした: ${(e as Error).message}`);
    }
  }, []);
  const onSave = useCallback(() => void save(), [save]);

  const onCursor = useCallback((pos: number, selecting: boolean) => {
    setCursor(pos);
    setHasSelection(selecting);
  }, []);
  const approve = useCallback((r: PlacedResult) => {
    setApproved((prev) => new Set(prev).add(approvalKey(r.claim.text)));
  }, []);
  const revoke = useCallback((text: string) => {
    setApproved((prev) => {
      const next = new Set(prev);
      next.delete(text);
      return next;
    });
  }, []);
  const addSelection = () => {
    if (editorRef.current?.addManualFromSelection()) setTab("results");
  };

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

  const onChange = useCallback((next: string, ended: boolean) => {
    setDoc(next);
    setSentenceEnded(ended);
  }, []);

  // Asked again after every check, so a stopped Ollama shows up (and goes away) by itself
  const [diagnostics, setDiagnostics] = useState<SystemDiagnostics | null>(null);
  const [guide, setGuide] = useState(false);
  const firstLook = useRef(true);
  const reloadDiagnostics = useCallback(async () => {
    try {
      const next = await getDiagnostics();
      setDiagnostics(next);
      if (firstLook.current && shouldShowGuide(next)) setGuide(true);
      firstLook.current = false;
    } catch {
      // Server not reachable: the status bar reports that when a check fails
    }
  }, []);
  useEffect(() => {
    if (status !== "checking") void reloadDiagnostics();
  }, [status, reloadDiagnostics]);
  const notices = useMemo(() => buildNotices(diagnostics, results), [diagnostics, results]);

  const retry = useCallback(() => {
    citationSearch.clear();
    void reloadDiagnostics();
    recheckAll();
  }, [citationSearch, reloadDiagnostics, recheckAll]);

  const onSourcesChanged = useCallback(() => {
    void reloadCitations();
    retry();
  }, [reloadCitations, retry]);

  const citationLoader = useMemo<CitationLoader>(
    () => ({
      load: async (keys) => {
        const outcome = await loadCitedPapers(keys);
        if (outcome.added.length) onSourcesChanged();
        return outcomeMessage(outcome);
      },
      openSources: () => setTab("sources"),
    }),
    [onSourcesChanged],
  );

  const visible = useMemo(() => {
    // Results are only positionally accurate for sourceDoc; cursor filtering is best effort
    const listed = showAll
      ? results
      : results.filter((r) => isListed(r) || (autoCite && canFindCitations(r)));
    if (scope === "all") return listed;
    return listed.filter((r) => r.from <= cursor && cursor <= r.to);
  }, [results, scope, cursor, showAll, autoCite]);

  const onApply = (r: PlacedResult, suggestion: string) => {
    const ok = editorRef.current?.replace(r.from, r.to, r.claim.text, suggestion);
    if (!ok) alert("本文が変更されているため適用できませんでした。再検証を待ってください。");
  };

  const jumpFlagged = (dir: 1 | -1) => {
    const targets = results.filter((r) => isListed(r));
    if (targets.length === 0) return;
    const picked =
      dir === 1
        ? (targets.find((r) => r.from > cursor) ?? targets[0])
        : ([...targets].reverse().find((r) => r.from < cursor) ?? targets[targets.length - 1]);
    setTab("results");
    setActiveId(picked.key);
    editorRef.current?.reveal(picked.from);
  };

  const approveAtCursor = () => {
    const hit =
      results.find((r) => r.from <= cursor && cursor <= r.to) ??
      (activeId ? results.find((r) => r.key === activeId) : undefined);
    if (hit) approve(hit);
  };

  const shortcutActions = useRef({
    save,
    openFile,
    jumpFlagged,
    recheckAt,
    retry,
    approveAtCursor,
    cursor,
  });
  shortcutActions.current = {
    save,
    openFile,
    jumpFlagged,
    recheckAt,
    retry,
    approveAtCursor,
    cursor,
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      const action = matchShortcut(e);
      if (!action) return;
      e.preventDefault();
      const a = shortcutActions.current;
      switch (action) {
        case "save":
          void a.save(false);
          break;
        case "saveAs":
          void a.save(true);
          break;
        case "open":
          void a.openFile();
          break;
        case "nextFlagged":
          a.jumpFlagged(1);
          break;
        case "prevFlagged":
          a.jumpFlagged(-1);
          break;
        case "recheckCursor":
          a.recheckAt(a.cursor);
          break;
        case "recheckAll":
          a.retry();
          break;
        case "approveCursor":
          a.approveAtCursor();
          break;
        case "toggleExclude":
          editorRef.current?.toggleExcludedAtCursor();
          break;
        case "tab1":
          setTab("results");
          break;
        case "tab2":
          setTab("review");
          break;
        case "tab3":
          setTab("sources");
          break;
        case "tab4":
          setTab("settings");
          break;
        case "help":
          setShortcutsOpen((prev) => !prev);
          break;
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return (
    <div className="flex h-full flex-col">
      <main className="grid min-h-0 flex-1 grid-cols-[3fr_2fr]">
        <section className="flex min-h-0 flex-col border-r border-slate-200">
          <div className="flex items-center gap-1 border-b border-slate-200 bg-white px-3 py-1 text-xs">
            <img src="/logo.svg" alt="Tadasu" title="Tadasu" className="mr-1 h-5 w-5 shrink-0" />
            {(
              [
                ["新規", newDocument],
                ["開く", openFile],
                ["保存（⌘S）", () => save()],
                ["名前を付けて保存", () => save(true)],
              ] as const
            ).map(([label, action]) => (
              <button
                key={label}
                type="button"
                onClick={action}
                className="rounded px-2 py-1 text-slate-700 hover:bg-slate-100"
              >
                {label}
              </button>
            ))}
            <span className="ml-2 truncate text-slate-500" title={file.name ?? undefined}>
              {file.name ?? "（未保存の文書・ブラウザに自動保存）"}
              {dirty && <span className="ml-1 text-amber-600">● 未保存の変更</span>}
            </span>
            <button
              type="button"
              onClick={() => setShortcutsOpen(true)}
              title="キーボードショートカット一覧（⌘/）"
              className="ml-auto shrink-0 rounded px-2 py-1 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
            >
              ショートカット (⌘/)
            </button>
          </div>
          <div className="flex items-center gap-2 border-b border-slate-200 bg-slate-50 px-3 py-1 text-xs">
            <button
              type="button"
              disabled={!hasSelection}
              onClick={addSelection}
              className="rounded bg-indigo-600 px-2 py-1 text-white hover:bg-indigo-700 disabled:opacity-40"
            >
              選択範囲を検証（⌘⇧Enter）
            </button>
            <span className="text-slate-500">
              行番号クリック（⌘⇧X）でチェック除外できます。色が付くのは「不確か」「疑わしい」文だけです。
            </span>
          </div>
          <div className="min-h-0 flex-1">
          <EditorPane
            ref={editorRef}
            initialDoc={restored.doc}
            initialManual={restored.manual}
            initialExcluded={restored.excludedLines}
            results={results}
            sourceDoc={sourceDoc}
            activeId={activeId}
            citations={citations}
            onChange={onChange}
            onCursor={onCursor}
            onManualChange={setManual}
            onExcludedChange={setExcludedLines}
            onApprove={approve}
            onApply={onApply}
            onSave={onSave}
            citationLoader={citationLoader}
          />
          </div>
        </section>
        <aside className="flex min-h-0 flex-col bg-slate-50">
          <nav className="flex border-b border-slate-200 text-sm">
            {(
              [
                ["results", "検証結果"],
                ["review", `手動・確認済み (${manual.length}/${approved.size})`],
                ["sources", "資料"],
                ["settings", "設定"],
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
                banner={
                  <NoticeBanner
                    notices={notices}
                    onRetry={retry}
                    onOpenSettings={() => setTab("settings")}
                  />
                }
                activeId={activeId}
                showAll={showAll}
                onShowAllChange={setShowAll}
                autoCite={autoCite}
                onAutoCiteChange={setAutoCite}
                citationSearch={citationSearch}
                onCite={(r, key) => onApply(r, withCitation(r.claim.text, key, isLatex(doc)))}
                onSelect={(r) => setActiveId(r.key)}
                onApply={onApply}
                onApprove={approve}
                citationLoader={citationLoader}
              />
            ) : tab === "review" ? (
              <ReviewPanel
                doc={doc}
                manual={manual}
                approved={[...approved]}
                canAdd={hasSelection}
                onAdd={addSelection}
                onToggle={(id, enabled) => editorRef.current?.setManualEnabled(id, enabled)}
                onRemove={(id) => editorRef.current?.removeManual(id)}
                onReveal={(pos) => editorRef.current?.reveal(pos)}
                onRevoke={revoke}
              />
            ) : tab === "settings" ? (
              <SettingsPanel
                key={guide ? "guide" : "page"} // read again what the guide has changed
                onSaved={retry}
                onOpenGuide={() => setGuide(true)}
              />
            ) : (
              <SourcesPanel doc={doc} onChanged={onSourcesChanged} />
            )}
          </div>
        </aside>
      </main>
      {guide && (
        <SetupGuide
          doc={doc}
          onChanged={onSourcesChanged}
          onClose={() => {
            rememberClosed();
            setGuide(false);
            void reloadDiagnostics();
          }}
        />
      )}
      <ShortcutsModal open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
      <StatusBar
        status={status}
        progress={progress}
        error={error}
        results={results}
        approved={approved.size}
        llmLabel={diagnostics?.llm_label}
        problems={notices.length}
        onShowProblems={() => setTab("results")}
        scope={scope}
        onScopeChange={setScope}
      />
    </div>
  );
}
