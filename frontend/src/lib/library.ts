import type { LibraryItem } from "../types/factcheck";

const PANDOC_RE = /@([^\s[\]{};,()@]+)/g;
/** Paperpile keys are ASCII: "@Test7は" cites Test7 */
const ASCII_KEY_RE = /^\w(?:[\w:.#$%&\-+?<>~/]*\w)?/;
const LATEX_RE = /\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\])*\{([^}]*)\}/g;

/** Library items cited in the text as `@key` or `\cite{key}` */
export function citedItems(doc: string, items: LibraryItem[]): LibraryItem[] {
  const keys = new Set<string>();
  for (const m of doc.matchAll(PANDOC_RE)) {
    keys.add(m[1]);
    const ascii = ASCII_KEY_RE.exec(m[1]); // "@key." and "@key。次の文"
    if (ascii) keys.add(ascii[0]);
  }
  for (const m of doc.matchAll(LATEX_RE)) for (const k of m[1].split(",")) keys.add(k.trim());
  return items.filter((i) => keys.has(i.citation_key));
}

export interface LibraryFilter {
  /** Words that must all appear in the title, authors, year or citation key */
  query: string;
  /** Folder id, "" for all. Folders inside it are included. */
  folder: string;
}

const searchText = (i: LibraryItem) =>
  `${i.title ?? ""} ${i.authors ?? ""} ${i.year ?? ""} ${i.citation_key}`
    .normalize("NFKC")
    .toLowerCase();

export function filterItems(
  items: LibraryItem[],
  { query, folder }: LibraryFilter,
  folders: Record<string, string>,
): LibraryItem[] {
  const words = query.normalize("NFKC").toLowerCase().split(/\s+/).filter(Boolean);
  const name = folders[folder];
  const inside = new Set(
    Object.keys(folders).filter((id) => id === folder || folders[id].startsWith(`${name} / `)),
  );
  return items.filter((i) => {
    if (folder && !i.folders.some((f) => inside.has(f))) return false;
    if (!words.length) return true;
    const text = searchText(i);
    return words.every((w) => text.includes(w));
  });
}
