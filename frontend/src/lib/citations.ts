import type { Completion, CompletionContext, CompletionResult, CompletionSource } from "@codemirror/autocomplete";
import type { CitationCandidate } from "../types/factcheck";

export type CitationTriggerMode = "pandoc_bracket" | "pandoc_bare" | "latex";

export interface CitationTrigger {
  mode: CitationTriggerMode;
  /** Document offset where replacement starts */
  from: number;
  /** User's search query typed after `@` or `{` / `,` */
  query: string;
}

const LATEX_OPEN_RE = /\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\])*\{([^}]*)$/;
const PANDOC_BRACKET_RE = /\[[^\]]*@([^@;\]]*)$/;
const PANDOC_BARE_RE = /(?:^|[\s(（「『、。，．])@([^\s[\]{};,()@]*)$/;
const MAX_OPTIONS = 40;

/**
 * Detect whether the cursor at the end of `lineBefore` (which starts at `lineFrom` in the doc)
 * is inside a Pandoc `[@...` / bare `@...` or LaTeX `\cite{...` citation.
 */
export function detectCitationTrigger(lineBefore: string, lineFrom: number): CitationTrigger | null {
  const pos = lineFrom + lineBefore.length;

  const latex = LATEX_OPEN_RE.exec(lineBefore);
  if (latex) {
    const inside = latex[1];
    const lastComma = inside.lastIndexOf(",");
    const segment = lastComma === -1 ? inside : inside.slice(lastComma + 1);
    const trimmed = segment.trimStart();
    return {
      mode: "latex",
      from: pos - trimmed.length,
      query: trimmed,
    };
  }

  const bracket = PANDOC_BRACKET_RE.exec(lineBefore);
  if (bracket) {
    const query = bracket[1];
    return {
      mode: "pandoc_bracket",
      from: pos - query.length - 1, // include '@'
      query,
    };
  }

  const bare = PANDOC_BARE_RE.exec(lineBefore);
  if (bare) {
    const query = bare[1];
    return {
      mode: "pandoc_bare",
      from: pos - query.length - 1, // include '@'
      query,
    };
  }

  return null;
}

/**
 * Filter and score citation candidates against a free-text query (matches key, title, author, year).
 */
export function rankCitations(
  candidates: readonly CitationCandidate[],
  query: string,
  limit = MAX_OPTIONS,
): CitationCandidate[] {
  const q = query.trim().toLowerCase();
  if (!q) return candidates.slice(0, limit);

  const terms = q.split(/\s+/).filter(Boolean);
  const scored: { item: CitationCandidate; score: number; idx: number }[] = [];

  for (let idx = 0; idx < candidates.length; idx++) {
    const c = candidates[idx];
    const key = c.citation_key.toLowerCase();
    const title = c.title.toLowerCase();
    const authors = (c.authors ?? "").toLowerCase();
    const year = c.year ? String(c.year) : "";
    const haystack = `${key} ${title} ${authors} ${year}`;

    if (!terms.every((t) => haystack.includes(t))) continue;

    let score = 0;
    if (key.startsWith(q)) score += 100;
    else if (key.includes(q)) score += 60;
    if (authors.includes(terms[0])) score += 30;
    if (year && terms.includes(year)) score += 20;
    if (title.startsWith(q)) score += 10;

    scored.push({ item: c, score, idx });
  }

  scored.sort((a, b) => b.score - a.score || a.idx - b.idx);
  return scored.slice(0, limit).map((s) => s.item);
}

function formatDetail(c: CitationCandidate): string {
  const shortTitle = c.title.length > 48 ? `${c.title.slice(0, 48)}…` : c.title;
  return c.year ? `${c.year} · ${shortTitle}` : shortTitle;
}

function formatInfo(c: CitationCandidate): string {
  const meta = [c.authors, c.year ? String(c.year) : null].filter(Boolean).join(" · ");
  return meta ? `${c.title}\n${meta}` : c.title;
}

function toCompletion(c: CitationCandidate, mode: CitationTriggerMode): Completion {
  const label = mode === "latex" ? c.citation_key : `@${c.citation_key}`;
  const apply =
    mode === "latex"
      ? c.citation_key
      : mode === "pandoc_bare"
        ? `[@${c.citation_key}]`
        : `@${c.citation_key}`;
  return {
    label,
    apply,
    type: "keyword",
    detail: formatDetail(c),
    info: formatInfo(c),
  };
}

export function createCitationCompletionSource(
  getCandidates: () => readonly CitationCandidate[],
): CompletionSource {
  return (context: CompletionContext): CompletionResult | null => {
    const candidates = getCandidates();
    if (candidates.length === 0) return null;
    const line = context.state.doc.lineAt(context.pos);
    const before = line.text.slice(0, context.pos - line.from);
    const trigger = detectCitationTrigger(before, line.from);
    if (!trigger) return null;

    const matched = rankCitations(candidates, trigger.query);
    if (matched.length === 0) return null;

    return {
      from: trigger.from,
      to: context.pos,
      filter: false,
      options: matched.map((c) => toCompletion(c, trigger.mode)),
    };
  };
}
