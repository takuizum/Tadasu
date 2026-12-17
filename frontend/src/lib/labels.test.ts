import { describe, expect, it } from "vitest";

import { CITED_NOT_FOUND_NOTE, REVIEW_NOTE, reviewNote } from "./labels";

describe("reviewNote", () => {
  it("says why the claim needs review", () => {
    expect(reviewNote({ needs_review: false, unverified_reason: null })).toBeNull();
    // "supported", doubted by the double check
    expect(reviewNote({ needs_review: true, unverified_reason: null })).toBe(REVIEW_NOTE);
    // cites papers that do not settle it
    expect(reviewNote({ needs_review: true, unverified_reason: "inconclusive" })).toBe(CITED_NOT_FOUND_NOTE);
  });
});
