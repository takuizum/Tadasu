import { describe, expect, it } from "vitest";
import type { Evidence, VerificationResult } from "../types/factcheck";
import { canSuggest, suggestRequest } from "./suggestion";

const evidence = (title: string) => ({ source: "local", title, snippet: title }) as Evidence;
const result = (over: Partial<VerificationResult>) =>
  ({
    claim: { text: "文。" },
    status: "contradicted",
    rationale: "向きが逆。",
    evidence: [evidence("A"), evidence("B")],
    used_evidence: 1,
    ...over,
  }) as VerificationResult;

describe("suggestion", () => {
  it("is offered only for claims judged wrong, with evidence", () => {
    expect(canSuggest(result({}))).toBe(true);
    expect(canSuggest(result({ status: "partially_supported" }))).toBe(true);
    expect(canSuggest(result({ status: "supported", needs_review: true }))).toBe(false);
    expect(canSuggest(result({ status: "unverified" }))).toBe(false);
    expect(canSuggest(result({ evidence: [] }))).toBe(false);
  });

  it("sends the evidence the verdict relies on, or all when the model named none", () => {
    expect(suggestRequest(result({})).evidence.map((e) => e.title)).toEqual(["A"]);
    expect(suggestRequest(result({ used_evidence: 0 })).evidence).toHaveLength(2);
  });
});
