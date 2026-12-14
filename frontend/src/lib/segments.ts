/** Split a document into paragraphs (blank-line separated) and hash each one. */

export interface DocSegment {
  hash: string;
  text: string;
  /** Absolute offset of `text` in the document */
  from: number;
}

export function splitParagraphs(doc: string): { text: string; from: number }[] {
  const out: { text: string; from: number }[] = [];
  // A paragraph starts at a non-blank line and runs until a blank (or whitespace-only) line
  const re = /[^\n]*\S[^\n]*(?:\n(?![ \t]*(?:\n|$))[^\n]*)*/g;
  for (const m of doc.matchAll(re)) {
    if (m[0].trim()) out.push({ text: m[0], from: m.index });
  }
  return out;
}

export async function sha256Hex(text: string): Promise<string> {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function segmentDocument(doc: string): Promise<DocSegment[]> {
  const paras = splitParagraphs(doc);
  const hashes = await Promise.all(paras.map((p) => sha256Hex(p.text)));
  return paras.map((p, i) => ({ ...p, hash: hashes[i] }));
}
