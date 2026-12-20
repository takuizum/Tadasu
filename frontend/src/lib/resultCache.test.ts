import { describe, expect, it } from "vitest";
import type { VerificationResult } from "../types/factcheck";
import { ResultCache } from "./resultCache";

const result = (hash: string, start: number, end: number): VerificationResult => ({
  claim: { id: `${hash}:${start}`, segment_hash: hash, start, end, text: "x", citation_keys: [], section_citation: false },
  status: "unverified",
  rewrite_priority: 0,
  rationale: "",
  probability: null, unverified_reason: "no_evidence", missing_citations: [], context: null,
  evidence: [],
  used_evidence: 0, needs_review: false, error: null,
});

describe("ResultCache", () => {
  it("re-places results when a segment moves", () => {
    const cache = new ResultCache();
    cache.add(result("a", 2, 5));
    cache.markComplete(["a"]);
    const placed = cache.place([{ hash: "a", text: "", from: 100 }]);
    expect(placed.map((r) => [r.from, r.to])).toEqual([[102, 105]]);
  });

  it("re-requests segments whose job never completed", () => {
    const cache = new ResultCache();
    const segs = [
      { hash: "a", text: "", from: 0 },
      { hash: "b", text: "", from: 10 },
      { hash: "a", text: "", from: 20 },
    ];
    expect(cache.pending(segs).map((s) => s.hash)).toEqual(["a", "b"]);
    cache.add(result("b", 0, 1));
    cache.markComplete(["a"]);
    cache.reset(["b"]); // job cancelled before `done`
    expect(cache.pending(segs).map((s) => s.hash)).toEqual(["b"]);
    expect(cache.place(segs)).toEqual([]);
  });

  it("forget() makes a complete segment pending again", () => {
    const cache = new ResultCache();
    const seg = { hash: "a", text: "abc", from: 0 };
    cache.add(result("a", 0, 3));
    cache.markComplete(["a"]);
    expect(cache.pending([seg])).toEqual([]);
    cache.forget(["a"]);
    expect(cache.pending([seg])).toEqual([seg]);
    expect(cache.place([seg])).toEqual([]);
  });

  it("marks results of manual ranges", () => {
    const cache = new ResultCache();
    cache.add(result("m", 0, 3));
    const [placed] = cache.place([{ hash: "m", text: "abc", from: 10, forced: true }]);
    expect([placed.from, placed.to, placed.manual]).toEqual([10, 13, true]);
  });

  it("keeps errored segments pending after markComplete so transient failures retry", () => {
    const cache = new ResultCache();
    const okSeg = { hash: "ok", text: "good", from: 0 };
    const errSeg = { hash: "err", text: "bad", from: 10 };
    cache.add(result("ok", 0, 4));
    cache.add({ ...result("err", 0, 3), error: "429 rate limit" });
    cache.markComplete(["ok", "err"]);
    expect(cache.pending([okSeg, errSeg])).toEqual([errSeg]);
  });

  it("gives duplicate identical segments distinct placement keys", () => {
    const cache = new ResultCache();
    cache.add(result("dup", 0, 3));
    const placed = cache.place([
      { hash: "dup", text: "abc", from: 0 },
      { hash: "dup", text: "abc", from: 40 },
    ]);
    expect(placed.map((r) => r.key)).toEqual(["dup:0@0", "dup:0@40"]);
  });
});
