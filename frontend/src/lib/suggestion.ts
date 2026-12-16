import type { SuggestRequest, VerificationResult } from "../types/factcheck";

/** A rewrite needs a verdict that something is wrong, and evidence that says what is right. */
export const canSuggest = (r: VerificationResult) =>
  (r.status === "contradicted" || r.status === "partially_supported") && r.evidence.length > 0;

export function suggestRequest(r: VerificationResult): SuggestRequest {
  // Only the evidence the verdict relies on: unrelated passages bring in wrong values
  const evidence = r.used_evidence > 0 ? r.evidence.slice(0, r.used_evidence) : r.evidence;
  return { text: r.claim.text, rationale: r.rationale, evidence };
}
