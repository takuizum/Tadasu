import { describe, expect, it } from "vitest";
import { segmentDocument, splitParagraphs } from "./segments";

describe("splitParagraphs", () => {
  it("splits on blank lines and keeps absolute offsets", () => {
    const doc = "first line\nstill first\n\n  \nsecond\n\nthird";
    const paras = splitParagraphs(doc);
    expect(paras.map((p) => p.text)).toEqual(["first line\nstill first", "second", "third"]);
    for (const p of paras) expect(doc.slice(p.from, p.from + p.text.length)).toBe(p.text);
  });

  it("omits excluded lines while preserving exact offsets of surrounding lines", () => {
    const doc = "1行目。\n2行目は除外。\n3行目。\n\n5行目は除外。";
    const paras = splitParagraphs(doc, new Set([2, 5]));
    expect(paras.map((p) => p.text)).toEqual(["1行目。", "3行目。"]);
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

describe("section citations", () => {
  it("are sent with each paragraph and change its hash", async () => {
    const [, plain] = await segmentDocument("## 方法\n\n本文。");
    const [, cited] = await segmentDocument("## 方法\n[@a1]\n\n本文。");
    const [, other] = await segmentDocument("## 方法\n[@b2]\n\n本文。");
    expect([plain.scope, cited.scope]).toEqual([null, "[@a1]"]);
    expect(new Set([plain.hash, cited.hash, other.hash]).size).toBe(3);
  });
});
