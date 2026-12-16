import type { PlacedResult } from "../types/factcheck";

/**
 * Four display levels for "how likely is this claim true".
 * Thresholds match backend verifier.PROBABILITY_RANGE (supported ≥ 0.6, contradicted ≤ 0.39).
 * null probability (no evidence / could not judge) is its own state, never a level:
 * showing it as ~50% would read as "coin flip" rather than "unknown".
 *
 * Only doubtful claims (levels 3-4) are highlighted in the editor so the text stays calm;
 * the others are still in the editor (hover shows them) and in the results list.
 */

export type Level = 1 | 2 | 3 | 4;

export interface LevelStyle {
  label: string;
  /** Lower bound of the probability range (inclusive) */
  min: number;
  /** Editor highlight class (index.css); empty = not highlighted */
  editorClass: string;
  /** Tailwind classes for badges/chips */
  badgeClass: string;
  /** Tailwind class for the probability bar (written out in full so Tailwind generates it) */
  barClass: string;
}

export const LEVELS: Record<Level, LevelStyle> = {
  1: { label: "確からしい", min: 0.8, editorClass: "", badgeClass: "bg-emerald-100 text-emerald-800", barClass: "bg-emerald-400" },
  2: { label: "おおむね確か", min: 0.6, editorClass: "", badgeClass: "bg-lime-100 text-lime-800", barClass: "bg-lime-400" },
  3: { label: "不確か", min: 0.4, editorClass: "fc-level-3", badgeClass: "bg-amber-100 text-amber-800", barClass: "bg-amber-400" },
  4: { label: "疑わしい", min: 0, editorClass: "fc-level-4", badgeClass: "bg-red-100 text-red-800", barClass: "bg-red-400" },
};

export const UNRATED = {
  label: "未評価",
  editorClass: "",
  badgeClass: "bg-slate-100 text-slate-600",
  barClass: "bg-slate-300",
};

export function levelOf(probability: number | null): Level | null {
  if (probability === null || Number.isNaN(probability)) return null;
  for (const level of [1, 2, 3, 4] as const) {
    if (probability >= LEVELS[level].min) return level;
  }
  return 4;
}

export function styleOf(probability: number | null): Omit<LevelStyle, "min"> {
  const level = levelOf(probability);
  return level === null ? UNRATED : LEVELS[level];
}

export function formatProbability(probability: number | null): string {
  return probability === null ? "—" : `${Math.round(probability * 100)}%`;
}

/** Highlighted in the editor: 不確か / 疑わしい */
export function isFlagged(probability: number | null): boolean {
  const level = levelOf(probability);
  return level === 3 || level === 4;
}

/**
 * In the results list by default: highlighted claims, ranges the user selected, and claims
 * the second opinion doubts (listed but not highlighted: it also doubts some correct ones).
 */
export function isListed(
  r: Pick<PlacedResult, "manual" | "probability" | "needs_review">,
): boolean {
  return r.manual || r.needs_review || isFlagged(r.probability);
}
