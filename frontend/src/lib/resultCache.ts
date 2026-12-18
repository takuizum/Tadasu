import type { PlacedResult, VerificationResult } from "../types/factcheck";
import type { DocSegment } from "./segments";

/**
 * Results keyed by segment hash. A hash is "complete" only after its job's `done` event,
 * so segments whose job was cancelled mid-stream get re-requested on the next check.
 */
export class ResultCache {
  private results = new Map<string, VerificationResult[]>();
  private complete = new Set<string>();

  /** Hashes that still need checking (not complete), deduplicated, in document order. */
  pending(segments: DocSegment[]): DocSegment[] {
    const seen = new Set<string>();
    return segments.filter((s) => {
      if (this.complete.has(s.hash) || seen.has(s.hash)) return false;
      seen.add(s.hash);
      return true;
    });
  }

  /** Forget partial results so a re-check starts clean. */
  reset(hashes: Iterable<string>): void {
    for (const h of hashes) {
      if (!this.complete.has(h)) this.results.delete(h);
    }
  }

  add(result: VerificationResult): void {
    const h = result.claim.segment_hash;
    const list = (this.results.get(h) ?? []).filter((r) => r.claim.id !== result.claim.id);
    list.push(result);
    this.results.set(h, list);
  }

  /** Forget these segments entirely so they are checked again. */
  forget(hashes: Iterable<string>): void {
    for (const h of hashes) {
      this.results.delete(h);
      this.complete.delete(h);
    }
  }

  /** Forget everything, e.g. after the evidence sources changed. */
  clear(): void {
    this.results.clear();
    this.complete.clear();
  }

  markComplete(hashes: Iterable<string>): void {
    for (const h of hashes) {
      // Segments with any transient LLM/connection error stay pending so the next check retries them
      if ((this.results.get(h) ?? []).some((r) => r.error !== null)) continue;
      this.complete.add(h);
    }
  }

  /** Place cached results at absolute positions in the current document. */
  place(segments: DocSegment[]): PlacedResult[] {
    const placed: PlacedResult[] = [];
    for (const seg of segments) {
      for (const r of this.results.get(seg.hash) ?? []) {
        const from = seg.from + r.claim.start;
        placed.push({
          ...r,
          key: `${r.claim.id}@${from}`,
          from,
          to: seg.from + r.claim.end,
          manual: seg.forced === true,
        });
      }
    }
    return placed.sort((a, b) => a.from - b.from);
  }
}
