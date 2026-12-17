import { describe, expect, it } from "vitest";
import type { CitationSearchRequest, CitationSearchResponse } from "../types/factcheck";
import { canFindCitations, CitationSearch, isLatex, withCitation } from "./citationSearch";

describe("withCitation", () => {
  it.each([
    ["水は100度で沸騰する。", false, "水は100度で沸騰する [@a1]。"],
    ["Water boils at 100 degrees.", false, "Water boils at 100 degrees [@a1]."],
    ["水は100度で沸騰する", false, "水は100度で沸騰する [@a1]"],
    ["水は100度で沸騰する。", true, "水は100度で沸騰する\\cite{a1}。"],
    ["Water boils at 100 degrees.", true, "Water boils at 100 degrees~\\cite{a1}."],
  ])("%s", (text, latex, expected) => {
    expect(withCitation(text, "a1", latex)).toBe(expected);
  });
});

it("recognizes LaTeX", () => {
  expect(isLatex("\\section{序論}\n本文。")).toBe(true);
  expect(isLatex("文 \\citep{a}。")).toBe(true);
  expect(isLatex("# 序論\n$\\alpha$ を使う [@a1]。")).toBe(false);
});

it("is offered only for sentences without a citation", () => {
  const claim = (citation_keys: string[]) => ({
    claim: { id: "c", segment_hash: "h", start: 0, end: 1, text: "x", citation_keys, section_citation: false },
    unverified_reason: null,
  });
  expect(canFindCitations(claim([]))).toBe(true);
  expect(canFindCitations(claim(["a1"]))).toBe(false);
});

describe("CitationSearch", () => {
  const answer = (message: string | null = null): CitationSearchResponse => ({
    candidates: [],
    checked: 3,
    message,
  });
  const q = (text: string): CitationSearchRequest => ({ text, context: null });
  const settle = () => new Promise((r) => setTimeout(r, 0));

  it("sends a few at a time, skips abandoned ones and goes on after a failure", async () => {
    const sent: { text: string; done: (ok: boolean) => void }[] = [];
    const search = new CitationSearch(
      ({ text }) =>
        new Promise((resolve, reject) =>
          sent.push({ text, done: (ok) => (ok ? resolve(answer()) : reject(new Error("x"))) }),
        ),
      1,
    );
    const left = new AbortController();
    const a = search.find(q("a")).catch(() => "failed");
    const b = search.find(q("b"), left.signal);
    const c = search.find(q("c"));
    await settle();
    expect(sent.map((s) => s.text)).toEqual(["a"]);
    left.abort();
    sent[0].done(false);
    expect(await a).toBe("failed");
    expect(await b).toBeNull();
    await settle();
    expect(sent.map((s) => s.text)).toEqual(["a", "c"]);
    sent[1].done(true);
    expect(await c).toEqual(answer());
  });

  it("keeps answers until cleared, but not failures", async () => {
    let calls = 0;
    const search = new CitationSearch(async ({ text }) => {
      calls++;
      return answer(text === "bad" ? "失敗" : null);
    });
    await search.find(q("a"));
    await search.find(q("a"));
    expect(calls).toBe(1);
    await search.find(q("bad"));
    expect(search.known(q("bad"))).toBeNull();
    search.clear();
    expect(search.known(q("a"))).toBeNull();
  });
});
