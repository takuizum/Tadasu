import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { getPaperpileLibrary, selectPapers } from "../lib/api";
import { citedItems, filterItems } from "../lib/library";
import type { LibraryItem, PaperpileLibrary, PaperpileStatus } from "../types/factcheck";

/** More rows than this are slow to draw and nobody scrolls through them */
const MAX_ROWS = 200;

type View = "all" | "cited" | "selected";

interface Props {
  doc: string;
  onSaved(status: PaperpileStatus): void;
  onClose(): void;
}

/** Choose which references of the Paperpile library are read and used as evidence */
export function PaperpilePicker({ doc, onSaved, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [library, setLibrary] = useState<PaperpileLibrary | null>(null);
  // Only what the user changed
  const [changes, setChanges] = useState<ReadonlyMap<string, boolean>>(new Map());
  const [view, setView] = useState<View>("all");
  const [query, setQuery] = useState("");
  const [folder, setFolder] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialog.current?.showModal();
    getPaperpileLibrary()
      .then(setLibrary)
      .catch((e: Error) => setError(e.message));
  }, []);

  const items = useMemo(() => library?.items ?? [], [library]);
  const folders = useMemo(() => library?.folders ?? {}, [library]);
  const cited = useMemo(() => citedItems(doc, items), [doc, items]);
  const isSelected = (i: LibraryItem) => changes.get(i.id) ?? i.selected;
  const selected = items.filter(isSelected);

  const base = { all: items, cited, selected }[view];
  const shown = filterItems(base, { query, folder }, folders);
  const allShownSelected = shown.length > 0 && shown.every(isSelected);

  const set = (targets: LibraryItem[], value: boolean) =>
    setChanges((prev) => {
      const next = new Map(prev);
      for (const i of targets) {
        if (i.selected === value) next.delete(i.id);
        else next.set(i.id, value);
      }
      return next;
    });

  const ids = (value: boolean) => [...changes].filter(([, v]) => v === value).map(([id]) => id);
  const newPdfs = items.filter((i) => changes.get(i.id) && i.has_pdf).length;

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      onSaved(await selectPapers({ add: ids(true), remove: ids(false) }));
      dialog.current?.close();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  const tab = (name: View, label: string, count: number) => (
    <button
      type="button"
      aria-pressed={view === name}
      onClick={() => setView(name)}
      className={`rounded-full border px-2.5 py-0.5 text-xs ${
        view === name
          ? "border-blue-600 bg-blue-50 font-medium text-blue-700"
          : "border-slate-300 text-slate-600 hover:bg-slate-50"
      }`}
    >
      {label} {count}
    </button>
  );

  return createPortal(
    <dialog
      ref={dialog}
      onClose={onClose}
      aria-labelledby="picker-title"
      className="m-auto flex h-[85vh] w-[min(48rem,94vw)] flex-col rounded-xl bg-white p-0 text-sm shadow-xl backdrop:bg-slate-900/40"
    >
      <header className="space-y-2 border-b border-slate-200 px-5 py-3">
        <h2 id="picker-title" className="text-base font-semibold text-slate-900">
          根拠に使う文献を選ぶ
        </h2>
        <p className="text-xs text-slate-500">
          選んだ文献だけ、PDF を Paperpile から読み込みます。PDF がない文献は Abstract を使います。
        </p>
        <div className="flex flex-wrap gap-1.5">
          {tab("all", "すべて", items.length)}
          {tab("cited", "本文で引用", cited.length)}
          {tab("selected", "選択中", selected.length)}
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="タイトル・著者・年・引用キー"
            aria-label="文献を検索"
            autoFocus
            className="min-w-48 flex-1 rounded border border-slate-300 px-2 py-1"
          />
          {Object.keys(folders).length > 0 && (
            <select
              value={folder}
              onChange={(e) => setFolder(e.target.value)}
              aria-label="フォルダ"
              className="max-w-60 rounded border border-slate-300 bg-white px-2 py-1"
            >
              <option value="">すべてのフォルダ</option>
              {Object.entries(folders)
                .sort(([, a], [, b]) => a.localeCompare(b, "ja"))
                .map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
            </select>
          )}
        </div>
        {shown.length > 0 && (
          <label className="flex items-center gap-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={allShownSelected}
              onChange={() => set(shown, !allShownSelected)}
            />
            この {shown.length} 件をすべて選ぶ
          </label>
        )}
      </header>
      <div className="min-h-0 flex-1 overflow-auto px-5">
        {!library ? (
          !error && <p className="py-4 text-slate-500">読み込み中…</p>
        ) : shown.length === 0 ? (
          <p className="py-4 text-slate-500">
            {view === "cited" && !query && !folder
              ? "本文で引用している文献はありません。[@引用キー] か \\cite{引用キー} で引用すると、ここに出ます。"
              : "当てはまる文献はありません。"}
          </p>
        ) : (
          <ul className="divide-y divide-slate-100">
            {shown.slice(0, MAX_ROWS).map((i) => (
              <li key={i.id}>
                <label className="flex cursor-pointer items-start gap-2 py-2 hover:bg-slate-50">
                  <input
                    type="checkbox"
                    checked={isSelected(i)}
                    onChange={(e) => set([i], e.target.checked)}
                    className="mt-1"
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block text-slate-800">{i.title ?? i.citation_key}</span>
                    <span className="block truncate text-xs text-slate-500">
                      {[i.authors, i.year].filter(Boolean).join("・")}
                      <span className="ml-1 text-slate-400">@{i.citation_key}</span>
                    </span>
                  </span>
                  <span className="mt-0.5 shrink-0 text-xs text-slate-500">
                    {i.content === "pdf"
                      ? "読み込み済み"
                      : i.content === "abstract" && i.has_pdf
                        ? "Abstract だけ"
                        : i.has_pdf
                          ? "PDF"
                          : "PDF なし"}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        )}
        {shown.length > MAX_ROWS && (
          <p className="py-3 text-xs text-slate-500">
            先頭の {MAX_ROWS} 件を表示しています。検索かフォルダで絞り込んでください。
          </p>
        )}
      </div>
      <footer className="flex flex-wrap items-center gap-2 border-t border-slate-200 px-5 py-3">
        <p className="mr-auto text-xs text-slate-600">
          選択中 {selected.length} 件{newPdfs > 0 && `（新しく読み込む PDF ${newPdfs} 件）`}
          {error && (
            <span role="alert" className="block text-red-600">
              ⚠ {error}
            </span>
          )}
        </p>
        <button
          type="button"
          onClick={() => dialog.current?.close()}
          className="rounded border border-slate-300 bg-white px-3 py-1.5 hover:bg-slate-50"
        >
          やめる
        </button>
        <button
          type="button"
          onClick={() => void save()}
          disabled={busy || changes.size === 0}
          className="rounded bg-blue-600 px-3 py-1.5 text-white hover:bg-blue-700 disabled:opacity-50"
        >
          {newPdfs > 0 ? "保存して読み込む" : "保存"}
        </button>
      </footer>
    </dialog>,
    document.body,
  );
}
