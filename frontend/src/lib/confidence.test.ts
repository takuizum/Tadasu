import { describe, expect, it } from "vitest";
import { formatProbability, levelOf, styleOf } from "./confidence";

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
});
