import { describe, expect, it } from "vitest";
import { loadDocument, saveDocument } from "./documentStore";

function memoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    getItem: (k) => data.get(k) ?? null,
    setItem: (k, v) => void data.set(k, v),
    removeItem: (k) => void data.delete(k),
    clear: () => data.clear(),
    key: (i) => [...data.keys()][i] ?? null,
    get length() {
      return data.size;
    },
  };
}

describe("documentStore", () => {
  it("round-trips the document, manual ranges and file name", () => {
    const storage = memoryStorage();
    const value = {
      doc: "本文です。\n2行目。",
      manual: [{ id: "m1", from: 0, to: 2, enabled: false }],
      excludedLines: [2],
      fileName: "draft.md",
      savedDoc: "本文",
    };
    saveDocument(value, storage);
    expect(loadDocument("fallback", storage)).toEqual(value);
  });

  it("falls back on missing or broken data and drops ranges outside the text", () => {
    const storage = memoryStorage();
    expect(loadDocument("fallback", storage).doc).toBe("fallback");
    storage.setItem("tadasu.document", "{not json");
    expect(loadDocument("fallback", storage).doc).toBe("fallback");
    storage.setItem(
      "tadasu.document",
      JSON.stringify({
        doc: "abc",
        manual: [
          { id: "ok", from: 0, to: 3, enabled: true },
          { id: "past-end", from: 1, to: 9, enabled: true },
          { id: "bad" },
        ],
      }),
    );
    const loaded = loadDocument("fallback", storage);
    expect(loaded.manual.map((r) => r.id)).toEqual(["ok"]);
    expect(loaded.excludedLines).toEqual([]);
    expect(loaded.fileName).toBeNull();
  });
});
