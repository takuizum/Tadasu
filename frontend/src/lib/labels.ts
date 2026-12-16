import type { VerificationStatus } from "../types/factcheck";

export const STATUS_LABEL: Record<VerificationStatus, { label: string; className: string }> = {
  supported: { label: "裏付けあり", className: "bg-green-100 text-green-800" },
  partially_supported: { label: "一部裏付け", className: "bg-yellow-100 text-yellow-800" },
  contradicted: { label: "矛盾", className: "bg-red-100 text-red-800" },
  unverified: { label: "未確認", className: "bg-slate-100 text-slate-700" },
};

/** The second opinion disagrees with "裏付けあり" (VerificationResult.needs_review) */
export const REVIEW_LABEL = "要確認";
export const REVIEW_NOTE =
  "二重チェックでは、根拠と食い違う可能性があると出ました。根拠を読んで確かめてください。";

export const PRIORITY_LABEL = ["修正不要", "軽微", "推奨", "強く推奨"];
