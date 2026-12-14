import { describe, expect, it } from "vitest";
import type { VerificationResult } from "../types/factcheck";
import { ResultCache } from "./resultCache";

const result = (hash: string, start: number, end: number): VerificationResult => ({
  claim: { id: `${hash}:${start}`, segment_hash: hash, start, end, text: "x", citation_keys: [] },
  status: "unverified",
  rewrite_priority: 0,
  rationale: "",
  probability: null,
  evidence: [],
  suggestion: null,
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
});
