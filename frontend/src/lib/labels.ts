import type { VerificationResult, VerificationStatus } from "../types/factcheck";

/** "unverified" has no label of its own: confidence.ts tells the reasons apart */
export const STATUS_LABEL: Record<Exclude<VerificationStatus, "unverified">, { label: string; className: string }> = {
  supported: { label: "裏付けあり", className: "bg-green-100 text-green-800" },
  partially_supported: { label: "一部裏付け", className: "bg-yellow-100 text-yellow-800" },
  contradicted: { label: "矛盾", className: "bg-red-100 text-red-800" },
};

/** VerificationResult.needs_review */
export const REVIEW_LABEL = "要確認";
/** The second opinion disagrees with "裏付けあり" */
export const REVIEW_NOTE =
  "二重チェックでは、根拠と食い違う可能性があると出ました。根拠を読んで確かめてください。";
/** The cited papers were read but do not settle the claim */
export const CITED_NOT_FOUND_NOTE =
  "引用した文献に、この文を確かめられる記述が見つかりませんでした。引用先と書き方を確かめてください。";

export function reviewNote(r: Pick<VerificationResult, "needs_review" | "unverified_reason">): string | null {
  if (!r.needs_review) return null;
  return r.unverified_reason === "inconclusive" ? CITED_NOT_FOUND_NOTE : REVIEW_NOTE;
}

export const PRIORITY_LABEL = ["修正不要", "軽微", "推奨", "強く推奨"];

const keyList = (keys: string[]) => keys.map((k) => `@${k}`).join("、");

/** What the claim was checked against; null when the reason already says it */
export function scopeNote(
  r: Pick<VerificationResult, "claim" | "missing_citations" | "unverified_reason">,
): string | null {
  if (r.unverified_reason === "citation_missing") return null;
  const used = r.claim.citation_keys.filter((k) => !r.missing_citations.includes(k));
  if (used.length === 0) return "照合先: 読み込んだ資料すべて（引用なし）";
  const missing = r.missing_citations.length
    ? `。${keyList(r.missing_citations)} は読み込まれていないため使っていません`
    : "";
  const where = r.claim.section_citation ? "見出しの下で指定した" : "引用した";
  return `照合先: ${where} ${keyList(used)} だけ${missing}`;
}
