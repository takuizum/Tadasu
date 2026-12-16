import { describe, expect, it } from "vitest";
import type { LibraryItem } from "../types/factcheck";
import { citedItems, filterItems } from "./library";

const item = (key: string, rest: Partial<LibraryItem> = {}): LibraryItem => ({
  id: key,
  citation_key: key,
  title: `Title ${key}`,
  authors: null,
  year: 2020,
  folders: [],
  has_pdf: true,
  selected: false,
  content: null,
  view_url: null,
  ...rest,
});
const keys = (items: LibraryItem[]) => items.map((i) => i.citation_key);

describe("citedItems", () => {
  it("finds Pandoc and LaTeX citations", () => {
    const items = ["A2020-ab", "B2021-cd", "C2022-ef", "D2023-gh", "E", "F"].map((k) => item(k));
    const doc =
      "文 [@A2020-ab; @unknown]。@B2021-cd. つぎ @C2022-efは次の文 \\citep[p. 3]{D2023-gh, E}。 F は引用ではない。";
    expect(keys(citedItems(doc, items))).toEqual(["A2020-ab", "B2021-cd", "C2022-ef", "D2023-gh", "E"]);
  });
});

describe("filterItems", () => {
  const folders = { s: "Statistics", i: "Statistics / IRT", x: "Statistics of X" };
  const items = [
    item("a", { title: "Rasch model", authors: "Andrich, David", folders: ["i"] }),
    item("b", { title: "Regression", year: 1999, folders: ["s"] }),
    item("c", { title: "Rasch trees", folders: ["x"] }),
    item("d", { title: null }),
  ];
  const run = (query: string, folder = "") => keys(filterItems(items, { query, folder }, folders));

  it("needs every word, in any field", () => {
    expect(run("rasch")).toEqual(["a", "c"]);
    expect(run("andrich RASCH")).toEqual(["a"]);
    expect(run("１９９９")).toEqual(["b"]);
    expect(run(" ")).toEqual(["a", "b", "c", "d"]);
  });

  it("includes folders inside the chosen one only", () => {
    expect(run("", "s")).toEqual(["a", "b"]);
    expect(run("", "i")).toEqual(["a"]);
  });
});
