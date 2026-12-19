import type { ManualRange } from "./segments";

/** What is kept in the browser between reloads: the text, manual ranges and file name. */
export interface SavedDocument {
  doc: string;
  manual: ManualRange[];
  /** 1-based line numbers excluded from fact-checking */
  excludedLines: number[];
  /** Name of the file it was opened from / saved to, if any */
  fileName: string | null;
  /** Text as of the last open/save to that file (to tell whether there are unsaved edits) */
  savedDoc: string | null;
}

const KEY = "tadasu.document";

function isRange(r: unknown): r is ManualRange {
  const x = r as ManualRange;
  return (
    typeof x === "object" &&
    x !== null &&
    typeof x.id === "string" &&
    Number.isInteger(x.from) &&
    Number.isInteger(x.to) &&
    typeof x.enabled === "boolean"
  );
}

/** Read the autosaved document; anything malformed falls back to `fallbackDoc`. */
export function loadDocument(fallbackDoc: string, storage: Storage = localStorage): SavedDocument {
  const empty: SavedDocument = {
    doc: fallbackDoc,
    manual: [],
    excludedLines: [],
    fileName: null,
    savedDoc: null,
  };
  try {
    const raw = storage.getItem(KEY);
    if (!raw) return empty;
    const v = JSON.parse(raw);
    if (typeof v?.doc !== "string") return empty;
    const manual = Array.isArray(v.manual)
      ? v.manual.filter((r: unknown) => isRange(r) && r.from < r.to && r.to <= v.doc.length)
      : [];
    const lineCount = v.doc.split("\n").length;
    const excludedLines = Array.isArray(v.excludedLines)
      ? [
          ...new Set<number>(
            v.excludedLines.filter(
              (n: unknown): n is number => Number.isInteger(n) && (n as number) >= 1 && (n as number) <= lineCount,
            ),
          ),
        ].sort((a, b) => a - b)
      : [];
    return {
      doc: v.doc,
      manual,
      excludedLines,
      fileName: typeof v.fileName === "string" ? v.fileName : null,
      savedDoc: typeof v.savedDoc === "string" ? v.savedDoc : null,
    };
  } catch {
    return empty;
  }
}

export function saveDocument(value: SavedDocument, storage: Storage = localStorage): void {
  try {
    storage.setItem(KEY, JSON.stringify(value));
  } catch {
    // Quota exceeded etc.: autosave is best effort
  }
}
