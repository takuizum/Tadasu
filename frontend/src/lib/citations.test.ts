import { CompletionContext } from "@codemirror/autocomplete";
import { EditorState } from "@codemirror/state";
import { describe, expect, it } from "vitest";
import type { CitationCandidate } from "../types/factcheck";
import {
  createCitationCompletionSource,
  detectCitationTrigger,
  rankCitations,
} from "./citations";

const CANDIDATES: CitationCandidate[] = [
  {
    citation_key: "Devlin2019-xy",
    title: "BERT: Pre-training of Deep Bidirectional Transformers",
    authors: "Devlin, Jacob and Chang, Ming-Wei",
    year: 2019,
  },
  {
    citation_key: "Vaswani2017-ab",
    title: "Attention is all you need",
    authors: "Vaswani, Ashish and Shazeer, Noam",
    year: 2017,
  },
  {
    citation_key: "Tanaka2021-jp",
    title: "深層学習による日本語文書分類",
    authors: "田中 太郎",
    year: 2021,
  },
];

describe("detectCitationTrigger", () => {
  it("detects Pandoc bracketed, bare @, and LaTeX cite triggers", () => {
    expect(detectCitationTrigger("これは [@vas", 10)).toEqual({
      mode: "pandoc_bracket",
      from: 15,
      query: "vas",
    });
    expect(detectCitationTrigger("参照 [see @Devlin2019-xy; @ attention 2017", 0)).toEqual({
      mode: "pandoc_bracket",
      from: 24,
      query: " attention 2017",
    });
    expect(detectCitationTrigger("深層学習 @tanaka", 0)).toEqual({
      mode: "pandoc_bare",
      from: 5,
      query: "tanaka",
    });
    expect(detectCitationTrigger(String.raw`先行研究 \citep[p.3]{Devlin2019-xy, vas`, 0)).toEqual({
      mode: "latex",
      from: 32,
      query: "vas",
    });
  });

  it("ignores email addresses and closed citations", () => {
    expect(detectCitationTrigger("連絡先 user@example", 0)).toBeNull();
    expect(detectCitationTrigger("完了 [@Vaswani2017-ab] の次", 0)).toBeNull();
    expect(detectCitationTrigger(String.raw`\cite{Vaswani2017-ab} の次`, 0)).toBeNull();
  });
});

describe("rankCitations & CompletionSource", () => {
  it("matches by key, title words, author, or year", () => {
    expect(rankCitations(CANDIDATES, "vas")[0].citation_key).toBe("Vaswani2017-ab");
    expect(rankCitations(CANDIDATES, "attention 2017")[0].citation_key).toBe("Vaswani2017-ab");
    expect(rankCitations(CANDIDATES, "日本語")[0].citation_key).toBe("Tanaka2021-jp");
  });

  it("produces bracketed apply for bare @ and plain key for LaTeX", () => {
    const source = createCitationCompletionSource(() => CANDIDATES);

    const bareDoc = "テスト @vas";
    const bareState = EditorState.create({ doc: bareDoc });
    const bareRes = source(new CompletionContext(bareState, bareDoc.length, false));
    expect(bareRes && "options" in bareRes ? bareRes.options[0].apply : null).toBe(
      "[@Vaswani2017-ab]",
    );

    const latexDoc = String.raw`\cite{bert}`;
    const latexState = EditorState.create({ doc: latexDoc.slice(0, -1) }); // cursor before '}'
    const latexRes = source(new CompletionContext(latexState, latexDoc.length - 1, false));
    expect(latexRes && "options" in latexRes ? latexRes.options[0].apply : null).toBe(
      "Devlin2019-xy",
    );
  });
});
