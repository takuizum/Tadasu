export interface ShortcutItem {
  category: "ファイル" | "検証・編集" | "表示・ヘルプ";
  mac: string;
  other: string;
  label: string;
}

export const SHORTCUTS: readonly ShortcutItem[] = [
  { category: "ファイル", mac: "⌘S", other: "Ctrl+S", label: "保存" },
  { category: "ファイル", mac: "⌘⇧S", other: "Ctrl+Shift+S", label: "名前を付けて保存" },
  { category: "ファイル", mac: "⌘O", other: "Ctrl+O", label: "ファイルを開く" },
  { category: "検証・編集", mac: "⌥↓", other: "Alt+↓", label: "次の要確認箇所へジャンプ" },
  { category: "検証・編集", mac: "⌥↑", other: "Alt+↑", label: "前の要確認箇所へジャンプ" },
  { category: "検証・編集", mac: "⌥R", other: "Alt+R", label: "カーソル位置の文（段落）を再検証" },
  { category: "検証・編集", mac: "⌘⇧R / ⌥⇧R", other: "Ctrl+Shift+R", label: "全文を再検証" },
  { category: "検証・編集", mac: "⌘⇧K", other: "Ctrl+Shift+K", label: "カーソル位置・選択中の文を OK にする" },
  { category: "検証・編集", mac: "⌘⇧X", other: "Ctrl+Shift+X", label: "カーソル行のチェック除外を切替（行番号クリック可）" },
  { category: "検証・編集", mac: "⌘⇧Enter", other: "Ctrl+Shift+Enter", label: "選択範囲を手動検証に追加" },
  { category: "表示・ヘルプ", mac: "⌥1 〜 ⌥4", other: "Alt+1 〜 Alt+4", label: "右ペインのタブ切替" },
  { category: "表示・ヘルプ", mac: "⌘/", other: "Ctrl+/", label: "ショートカット一覧を表示" },
];

export const isMacPlatform = () =>
  typeof navigator !== "undefined" && /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent);

export type ShortcutAction =
  | "save"
  | "saveAs"
  | "open"
  | "nextFlagged"
  | "prevFlagged"
  | "recheckCursor"
  | "recheckAll"
  | "approveCursor"
  | "toggleExclude"
  | "tab1"
  | "tab2"
  | "tab3"
  | "tab4"
  | "help";

/**
 * Resolve a DOM KeyboardEvent to an app-level ShortcutAction, or null.
 * Uses `e.code` for Alt-modified keys so macOS Option+letter/digit (e.g. Option+R -> "®") works reliably.
 */
export function matchShortcut(e: Pick<KeyboardEvent, "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey">): ShortcutAction | null {
  const mod = e.metaKey || e.ctrlKey;
  const key = e.key.toLowerCase();

  if (mod && !e.altKey) {
    if (key === "s") return e.shiftKey ? "saveAs" : "save";
    if (key === "o" && !e.shiftKey) return "open";
    if (key === "r" && e.shiftKey) return "recheckAll";
    if (key === "k" && e.shiftKey) return "approveCursor";
    if (key === "x" && e.shiftKey) return "toggleExclude";
    if ((key === "/" || e.code === "Slash") && !e.shiftKey) return "help";
    return null;
  }

  if (e.altKey && !mod) {
    if (e.code === "ArrowDown" && !e.shiftKey) return "nextFlagged";
    if (e.code === "ArrowUp" && !e.shiftKey) return "prevFlagged";
    if (e.code === "KeyR") return e.shiftKey ? "recheckAll" : "recheckCursor";
    if (!e.shiftKey) {
      if (e.code === "Digit1") return "tab1";
      if (e.code === "Digit2") return "tab2";
      if (e.code === "Digit3") return "tab3";
      if (e.code === "Digit4") return "tab4";
    }
  }

  return null;
}
