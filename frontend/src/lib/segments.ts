/** Split a document into paragraphs (blank-line separated) and hash each one. */

import { scopeAt, sectionScopes } from "./sectionCitations";

export interface DocSegment {
  hash: string;
  text: string;
  /** Absolute offset of `text` in the document */
  from: number;
  /** A span the user selected for checking (see Segment.forced) */
  forced?: boolean;
  context?: string;
  /** Citations under the heading this segment is in (see Segment.scope) */
  scope?: string | null;
}

/** The hash covers the section's citations too: changing them checks the text again */
const hashInput = (text: string, scope: string | null) =>
  scope ? `${text}\u0000scope\u0000${scope}` : text;

/** A user-selected range to check regardless of the automatic filter. */
export interface ManualRange {
  id: string;
  from: number;
  to: number;
  /** Unchecked ranges stay in the list but are not checked or shown */
  enabled: boolean;
}

/**
 * Turn manual ranges into segments. The hash is prefixed so a span never shares a cache
 * entry with a paragraph of the same text; editing the span changes the hash (= re-check).
 */
export async function manualSegments(doc: string, ranges: ManualRange[]): Promise<DocSegment[]> {
  const paras = splitParagraphs(doc);
  const scopes = sectionScopes(doc);
  const live = ranges.filter((r) => r.enabled && r.to > r.from && r.to <= doc.length);
  return Promise.all(
    live.map(async (r) => {
      const text = doc.slice(r.from, r.to);
      const para = paras.find((p) => p.from <= r.from && r.from < p.from + p.text.length);
      const context = para
        ? r.to <= para.from + para.text.length
          ? para.text
          : doc.slice(para.from, r.from) || undefined
        : undefined;
      const scope = scopeAt(scopes, r.from);
      return {
        hash: await sha256Hex(hashInput(`manual\u0000${text}`, scope)),
        text,
        from: r.from,
        forced: true,
        context,
        scope,
      };
    }),
  );
}

export function splitParagraphs(
  doc: string,
  excludedLines?: ReadonlySet<number>,
): { text: string; from: number }[] {
  const out: { text: string; from: number }[] = [];
  if (!excludedLines || excludedLines.size === 0) {
    // A paragraph starts at a non-blank line and runs until a blank (or whitespace-only) line
    const re = /[^\n]*\S[^\n]*(?:\n(?![ \t]*(?:\n|$))[^\n]*)*/g;
    for (const m of doc.matchAll(re)) {
      if (m[0].trim()) out.push({ text: m[0], from: m.index });
    }
    return out;
  }
  let start = -1;
  let end = -1;
  let offset = 0;
  const lines = doc.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!excludedLines.has(i + 1) && line.trim()) {
      if (start === -1) start = offset;
      end = offset + line.length;
    } else if (start !== -1) {
      out.push({ text: doc.slice(start, end), from: start });
      start = -1;
    }
    offset += line.length + 1;
  }
  if (start !== -1) out.push({ text: doc.slice(start, end), from: start });
  return out;
}

export async function sha256Hex(text: string): Promise<string> {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function segmentDocument(
  doc: string,
  excludedLines?: ReadonlySet<number>,
): Promise<DocSegment[]> {
  const scopes = sectionScopes(doc);
  const paras = splitParagraphs(doc, excludedLines).map((p) => ({ ...p, scope: scopeAt(scopes, p.from) }));
  const hashes = await Promise.all(paras.map((p) => sha256Hex(hashInput(p.text, p.scope))));
  return paras.map((p, i) => ({ ...p, hash: hashes[i] }));
}
