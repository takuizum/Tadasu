import { useState } from "react";

interface Props {
  citationKey: string;
  disabled: boolean;
  /** Resolves to false when the key was refused */
  onRename(key: string): Promise<boolean>;
}

/** The citation key of an added source: copy it as a citation, or change it */
export function SourceKey({ citationKey, disabled, onRename }: Props) {
  const [draft, setDraft] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const save = async () => {
    if (draft === null) return;
    if (draft.trim() === citationKey || (await onRename(draft.trim()))) setDraft(null);
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(`[@${citationKey}]`);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // No clipboard access: the key is on the screen to select
    }
  };

  if (draft !== null) {
    return (
      <div className="mt-1 space-y-1 text-xs">
        <div className="flex gap-1.5">
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "Enter") {
                e.preventDefault();
                void save();
              } else if (e.key === "Escape") {
                e.preventDefault(); // would also close the guide
                setDraft(null);
              }
            }}
            aria-label="引用キー"
            autoFocus
            disabled={disabled}
            className="min-w-0 flex-1 rounded border border-slate-300 px-1.5 py-0.5 font-mono"
          />
          <button
            type="button"
            onClick={() => void save()}
            disabled={disabled || !draft.trim()}
            className="rounded bg-blue-600 px-2 py-0.5 text-white hover:bg-blue-700 disabled:opacity-50"
          >
            保存
          </button>
          <button
            type="button"
            onClick={() => setDraft(null)}
            className="rounded border border-slate-300 px-2 py-0.5 hover:bg-slate-50"
          >
            やめる
          </button>
        </div>
        <p className="text-slate-500">
          本文で引用済みなら、本文のキーも書き換えてください。
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
      <code className="break-all text-slate-600">@{citationKey}</code>
      <button type="button" onClick={() => void copy()} className="underline hover:text-slate-800">
        {copied ? "コピーしました" : "引用をコピー"}
      </button>
      <button
        type="button"
        onClick={() => setDraft(citationKey)}
        disabled={disabled}
        className="underline hover:text-slate-800"
      >
        キーを変える
      </button>
    </div>
  );
}
