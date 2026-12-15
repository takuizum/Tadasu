import type { ManualRange } from "./segments";

/** What is kept in the browser between reloads: the text, manual ranges and file name. */
export interface SavedDocument {
  doc: string;
  manual: ManualRange[];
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
  const empty = { doc: fallbackDoc, manual: [], fileName: null, savedDoc: null };
  try {
    const raw = storage.getItem(KEY);
    if (!raw) return empty;
    const v = JSON.parse(raw);
    if (typeof v?.doc !== "string") return empty;
    const manual = Array.isArray(v.manual)
      ? v.manual.filter((r: unknown) => isRange(r) && r.from < r.to && r.to <= v.doc.length)
      : [];
    return {
      doc: v.doc,
      manual,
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
