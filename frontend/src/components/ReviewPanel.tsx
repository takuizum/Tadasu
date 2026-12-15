import type { ManualRange } from "../lib/segments";

interface Props {
  doc: string;
  manual: ManualRange[];
  approved: string[];
  canAdd: boolean;
  onAdd(): void;
  onToggle(id: string, enabled: boolean): void;
  onRemove(id: string): void;
  onReveal(pos: number): void;
  onRevoke(text: string): void;
}

const snippet = (text: string) => (text.length > 60 ? `${text.slice(0, 60)}…` : text);

/** Manual check ranges (checkbox = check it) and the sentences marked OK. */
export function ReviewPanel({ doc, manual, approved, canAdd, ...on }: Props) {
  return (
    <div className="space-y-4 p-3 text-sm">
      <section className="space-y-2">
        <div className="flex items-center gap-2">
          <h2 className="font-medium text-slate-700">手動検証</h2>
          <button
            type="button"
            disabled={!canAdd}
            onClick={on.onAdd}
            className="ml-auto rounded bg-indigo-600 px-2 py-1 text-xs text-white hover:bg-indigo-700 disabled:opacity-40"
          >
            選択範囲を追加（⌘⇧Enter）
          </button>
        </div>
        <p className="text-xs text-slate-500">
          エディタで範囲を選んで追加すると、自動判定の対象外の文でも必ず検証します。チェックを外すと検証も表示もしません。
        </p>
        {manual.length === 0 ? (
          <p className="text-xs text-slate-400">まだありません。</p>
        ) : (
          <ul className="space-y-1">
            {manual.map((r) => (
              <li key={r.id} className="flex items-start gap-2 rounded border border-slate-200 bg-white p-2">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={r.enabled}
                  onChange={(e) => on.onToggle(r.id, e.target.checked)}
                />
                <button
                  type="button"
                  onClick={() => on.onReveal(r.from)}
                  className="flex-1 text-left text-xs text-slate-700 hover:underline"
                >
                  {snippet(doc.slice(r.from, r.to))}
                </button>
                <button
                  type="button"
                  title="削除"
                  onClick={() => on.onRemove(r.id)}
                  className="text-xs text-slate-400 hover:text-red-600"
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-2">
        <h2 className="font-medium text-slate-700">確認済み（OK）</h2>
        <p className="text-xs text-slate-500">
          OK にした文は、文が書き換わるまで検証しません。「戻す」で再び検証します。
        </p>
        {approved.length === 0 ? (
          <p className="text-xs text-slate-400">まだありません。</p>
        ) : (
          <ul className="space-y-1">
            {approved.map((text) => (
              <li key={text} className="flex items-start gap-2 rounded border border-slate-200 bg-white p-2">
                <span className={`flex-1 text-xs ${doc.includes(text) ? "text-slate-700" : "text-slate-400 line-through"}`}>
                  {snippet(text)}
                </span>
                <button
                  type="button"
                  onClick={() => on.onRevoke(text)}
                  className="text-xs text-slate-500 hover:text-blue-700"
                >
                  戻す
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
