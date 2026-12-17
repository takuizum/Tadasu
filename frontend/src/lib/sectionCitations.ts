/**
 * Citations written right under a heading: every sentence until the next heading of the same or
 * a higher level is checked against them, unless it cites something itself.
 *
 *     ## 射影 IRT モデル
 *     [@Chalmers2026-hl]
 *
 *     このモデルは…（引用がなくても @Chalmers2026-hl で照合する）
 *
 * The first sentence under the heading may also start with them: "[@Chalmers2026-hl] このモデルは…".
 *
 * Only the citations are worked out here (the text is sent as `Segment.scope`); the backend
 * reads the keys with the same rules as for sentences (claim_extractor.extract_citation_keys).
 */

const MD_HEADING_RE = /^ {0,3}(#{1,6})\s/;
const LATEX_LEVEL: Record<string, number> = {
  part: 0,
  chapter: 1,
  section: 2,
  subsection: 3,
  subsubsection: 4,
  paragraph: 5,
  subparagraph: 6,
};
const LATEX_HEADING_RE = /^\s*\\(part|chapter|section|subsection|subsubsection|paragraph|subparagraph)\*?[[{]/;
const FENCE_RE = /^\s*(?:```|~~~)/;
// The same forms as claim_extractor: [@a; @b], \cite{a,b}, and @key with a digit
const CITATION_RE =
  /\[[^\]]*?@[^\]]*\]|\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\])*\{[^}]+\}|(?<![\w.@/\\])@(?=[\w:.#$%&\-+?~]*\d)\w(?:[\w:.#$%&\-+?~]*\w)?/g;

export function headingLevel(line: string): number | null {
  const md = MD_HEADING_RE.exec(line);
  if (md) return md[1].length;
  const latex = LATEX_HEADING_RE.exec(line);
  return latex ? LATEX_LEVEL[latex[1]] : null;
}

/** A line with citations and nothing else (separators and spaces aside) */
export function isCitationLine(line: string): boolean {
  const rest = line.replace(CITATION_RE, "");
  return rest !== line && /^[\s;,、，]*$/.test(rest);
}

/** The citations a line starts with, if text follows them: "[@a] 本文" → "[@a]" */
export function leadingCitations(line: string): string | null {
  const lead = new RegExp(`^\\s*(?:(?:${CITATION_RE.source})[\\s;,、，]*)+`).exec(line);
  return lead && line.slice(lead[0].length).trim() ? lead[0].trim() : null;
}

/** What a line under a heading says about the section: its citations, or null */
export function declaredCitations(line: string): string | null {
  return isCitationLine(line) ? line.trim() : leadingCitations(line);
}

export interface SectionScope {
  /** Start of the heading line: the scope holds from here */
  from: number;
  /** The citation line, null where no citations are in force */
  citations: string | null;
}

/** Where the citations in force change, in document order (starts with { from: 0 }). */
export function sectionScopes(doc: string): SectionScope[] {
  const lines: { text: string; from: number }[] = [];
  for (const m of doc.matchAll(/[^\n]*/g)) {
    if (m.index !== undefined && (m.index === 0 || doc[m.index - 1] === "\n")) {
      lines.push({ text: m[0], from: m.index });
    }
  }
  const open: { level: number; citations: string }[] = [];
  const out: SectionScope[] = [{ from: 0, citations: null }];
  let code = false;
  lines.forEach((line, i) => {
    if (FENCE_RE.test(line.text)) code = !code;
    if (code) return;
    const level = headingLevel(line.text);
    if (level === null) return;
    while (open.length && open[open.length - 1].level >= level) open.pop();
    const next = lines.slice(i + 1).find((l) => l.text.trim());
    const declared = next ? declaredCitations(next.text) : null;
    if (declared) open.push({ level, citations: declared });
    const citations = open.length ? open[open.length - 1].citations : null;
    if (citations !== out[out.length - 1].citations) out.push({ from: line.from, citations });
  });
  return out;
}

/** The citations in force at `pos` */
export function scopeAt(scopes: SectionScope[], pos: number): string | null {
  let current: string | null = null;
  for (const s of scopes) {
    if (s.from > pos) break;
    current = s.citations;
  }
  return current;
}
