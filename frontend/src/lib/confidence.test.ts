import { describe, expect, it } from "vitest";
import { formatProbability, isFlagged, isListed, levelOf, styleOf } from "./confidence";

describe("levelOf", () => {
  it("maps probabilities to four levels at 0.8 / 0.6 / 0.4", () => {
    expect([0.99, 0.8, 0.79, 0.6, 0.59, 0.4, 0.39, 0].map(levelOf)).toEqual([1, 1, 2, 2, 3, 3, 4, 4]);
  });

  it("keeps 'not judged' separate from any level", () => {
    expect(levelOf(null)).toBeNull();
    expect(styleOf(null).label).toBe("未評価");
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
