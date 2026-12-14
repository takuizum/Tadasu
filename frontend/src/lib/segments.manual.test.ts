import { describe, expect, it } from "vitest";
import { manualSegments, segmentDocument } from "./segments";

describe("manualSegments", () => {
  const doc = "First paragraph here.\n\nSecond one. Short.\n";

  it("slices enabled ranges, adds the paragraph as context, never shares a paragraph hash", async () => {
    const from = doc.indexOf("Short.");
    const segs = await manualSegments(doc, [
      { id: "a", from, to: from + 6, enabled: true },
      { id: "b", from: 0, to: 5, enabled: false },
    ]);
    expect(segs).toHaveLength(1);
    expect(segs[0]).toMatchObject({ text: "Short.", from, forced: true, context: "Second one. Short." });

    const whole = await manualSegments(doc, [{ id: "c", from: 0, to: 21, enabled: true }]);
    const paras = await segmentDocument(doc);
    expect(whole[0].text).toBe(paras[0].text);
    expect(whole[0].hash).not.toBe(paras[0].hash);
  });
});
