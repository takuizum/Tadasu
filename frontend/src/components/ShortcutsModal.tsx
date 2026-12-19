import { useEffect } from "react";
import { isMacPlatform, SHORTCUTS, type ShortcutItem } from "../lib/shortcuts";

interface Props {
  open: boolean;
  onClose(): void;
}

const CATEGORIES: readonly ShortcutItem["category"][] = ["検証・編集", "ファイル", "表示・ヘルプ"];

export function ShortcutsModal({ open, onClose }: Props) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  const mac = isMacPlatform();

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="キーボードショートカット"
    >
      <div
        className="w-full max-w-lg rounded-xl border border-slate-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900">キーボードショートカット</h2>
          <button
            type="button"
            onClick={onClose}
            className="rounded px-2 py-0.5 text-xs text-slate-500 hover:bg-slate-100 hover:text-slate-800"
          >
            閉じる (Esc)
          </button>
        </div>
        <div className="space-y-4">
          {CATEGORIES.map((cat) => (
            <section key={cat}>
              <h3 className="mb-1.5 text-xs font-semibold text-slate-500">{cat}</h3>
              <ul className="divide-y divide-slate-100 text-xs">
                {SHORTCUTS.filter((s) => s.category === cat).map((s) => (
                  <li key={s.label} className="flex items-center justify-between gap-4 py-1.5">
                    <span className="text-slate-700">{s.label}</span>
                    <kbd className="shrink-0 rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
                      {mac ? s.mac : s.other}
                    </kbd>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      </div>
    </div>
  );
}
