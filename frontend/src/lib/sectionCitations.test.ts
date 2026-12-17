import { describe, expect, it } from "vitest";
import {
  declaredCitations,
  headingLevel,
  isCitationLine,
  scopeAt,
  sectionScopes,
} from "./sectionCitations";

describe("isCitationLine", () => {
  it.each([
    ["[@Chalmers2026-hl]", true],
    ["[@a2020; @b2021]", true],
    ["\\cite{a2020,b2021}", true],
    ["@smith2020", true],
    ["[@a2020] [@b2021]、\\citep{c}", true],
    ["本文 [@a2020]。", false],
    ["@property", false],
    ["", false],
  ])("%s", (line, expected) => {
    expect(isCitationLine(line)).toBe(expected);
  });
});

describe("declaredCitations", () => {
  it.each([
    ["[@A2020]", "[@A2020]"],
    ["[@A2020] この方法は有効である。", "[@A2020]"],
    ["[@A2020; @B2021] \\cite{C2022} この方法は有効である。", "[@A2020; @B2021] \\cite{C2022}"],
    ["この方法は有効である [@A2020]。", null],
    ["この方法は有効である。", null],
  ])("%s", (line, expected) => {
    expect(declaredCitations(line)).toBe(expected);
  });
});

it("takes the citations a section starts its first sentence with", () => {
  const doc = "## 方法\n[@A2020] 最初の文。次の文。\n\n次の段落。\n## 結果\n結果の文。";
  const scopes = sectionScopes(doc);
  expect(scopeAt(scopes, doc.indexOf("次の段落"))).toBe("[@A2020]");
  expect(scopeAt(scopes, doc.indexOf("結果の文"))).toBeNull();
});

it("knows Markdown and LaTeX headings", () => {
  expect(headingLevel("## 序論")).toBe(2);
  expect(headingLevel("\\subsection*{方法}")).toBe(3);
  expect(headingLevel("#タグ")).toBeNull();
  expect(headingLevel("本文")).toBeNull();
});

describe("sectionScopes", () => {
  const doc = [
    "前書き。", // 0
    "# 第1章",
    "[@A2020]",
    "",
    "第1章の文。",
    "## 1.1 節",
    "1.1 節の文は親の指定を受け継ぐ。",
    "## 1.2 節",
    "\\cite{B2021}",
    "1.2 節の文。",
    "```",
    "# コードの中は見出しではない",
    "```",
    "# 第2章",
    "第2章には指定がない。",
  ].join("\n");
  const scopes = sectionScopes(doc);
  const at = (text: string) => scopeAt(scopes, doc.indexOf(text));

  it("applies the citations until the next heading of the same or a higher level", () => {
    expect(at("前書き")).toBeNull();
    expect(at("第1章の文")).toBe("[@A2020]");
    expect(at("1.1 節の文")).toBe("[@A2020]");
    expect(at("1.2 節の文")).toBe("\\cite{B2021}");
    expect(at("コードの中")).toBe("\\cite{B2021}");
    expect(at("第2章には")).toBeNull();
  });

  it("starts at the heading, so that its paragraph is covered", () => {
    expect(at("# 第1章")).toBe("[@A2020]");
  });
});
