import { describe, expect, it } from "vitest";
import { segmentDocument, splitParagraphs } from "./segments";

describe("splitParagraphs", () => {
  it("splits on blank lines and keeps absolute offsets", () => {
    const doc = "first line\nstill first\n\n  \nsecond\n\nthird";
    const paras = splitParagraphs(doc);
    expect(paras.map((p) => p.text)).toEqual(["first line\nstill first", "second", "third"]);
    for (const p of paras) expect(doc.slice(p.from, p.from + p.text.length)).toBe(p.text);
  });
});

describe("segmentDocument", () => {
  it("gives identical paragraphs identical hashes", async () => {
    const [a, b, c] = await segmentDocument("同じ段落。\n\n違う段落。\n\n同じ段落。");
    expect(a.hash).toBe(c.hash);
    expect(a.hash).not.toBe(b.hash);
    expect(a.hash).toMatch(/^[0-9a-f]{64}$/);
  });
});
