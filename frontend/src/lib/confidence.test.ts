import { describe, expect, it } from "vitest";
import type { VerificationResult } from "../types/factcheck";
import { formatProbability, isFlagged, isListed, kindOf, levelOf, styleOf } from "./confidence";

describe("levelOf", () => {
  it("maps probabilities to four levels at 0.8 / 0.6 / 0.4", () => {
    expect([0.99, 0.8, 0.79, 0.6, 0.59, 0.4, 0.39, 0].map(levelOf)).toEqual([1, 1, 2, 2, 3, 3, 4, 4]);
  });

  it("keeps 'not judged' separate from any level", () => {
    expect(levelOf(null)).toBeNull();
    const label = (unverified_reason: VerificationResult["unverified_reason"]) =>
      styleOf({ probability: null, unverified_reason }).label;
    // The LLM did judge the first one
    expect(label("inconclusive")).toBe("判断できない");
    expect(label("no_evidence")).toBe("資料なし");
    expect(label("citation_missing")).toBe("引用先が未読み込み");
    expect([label("no_llm"), label("error"), label(null)]).toEqual(["未判定", "未判定", "未判定"]);
    expect(kindOf({ probability: 0.9, unverified_reason: null })).toBe(1);
    expect(formatProbability(null)).toBe("—");
    expect(formatProbability(0.826)).toBe("83%");
  });

  it("flags only 不確か and 疑わしい", () => {
    expect([0.9, 0.6, 0.59, 0.1, null].map(isFlagged)).toEqual([false, false, true, true, false]);
  });
});

describe("isListed", () => {
  it("lists a doubted claim although it is not highlighted", () => {
    const ok = { manual: false, probability: 0.95, needs_review: false };
    expect(isListed(ok)).toBe(false);
    expect(isListed({ ...ok, needs_review: true })).toBe(true);
    expect(isListed({ ...ok, manual: true })).toBe(true);
    expect(isListed({ ...ok, probability: 0.3 })).toBe(true);
  });
});
