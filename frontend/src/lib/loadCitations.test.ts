import { describe, expect, it, vi } from "vitest";
import { loadCitedPapers, outcomeMessage, unloadedKeys, type LoadApi } from "./loadCitations";
import type { LibraryItem, PaperpileStatus } from "../types/factcheck";

const item = (id: string, citation_key: string, selected = false) =>
  ({ id, citation_key, selected }) as LibraryItem;
const status = (progress: boolean, sync_error: string | null = null) =>
  ({ progress: progress ? { done: 0, total: 1 } : null, sync_error }) as unknown as PaperpileStatus;

function fakeApi(items: LibraryItem[], statuses: PaperpileStatus[]) {
  return {
    getPaperpileLibrary: vi.fn(async () => ({ items, folders: {} })),
    selectPapers: vi.fn(async () => statuses.shift()!),
    getPaperpileStatus: vi.fn(async () => statuses.shift()!),
    sleep: vi.fn(async () => undefined),
  } satisfies LoadApi;
}

it("names the keys to load", () => {
  const claim = { citation_keys: ["a", "b"] } as never;
  expect(unloadedKeys({ claim, unverified_reason: "citation_missing", missing_citations: [] })).toEqual(["a", "b"]);
  expect(unloadedKeys({ claim, unverified_reason: null, missing_citations: ["b"] })).toEqual(["b"]);
});

describe("loadCitedPapers", () => {
  it("selects the references and waits until they are read", async () => {
    const api = fakeApi([item("r1", "a"), item("r2", "b", true)], [status(true), status(true), status(false)]);
    const out = await loadCitedPapers(["a", "b", "x"], api);
    expect(api.selectPapers).toHaveBeenCalledWith({ add: ["r1"] });
    expect(api.getPaperpileStatus).toHaveBeenCalledTimes(2);
    expect(out).toEqual({ added: ["a"], unreadable: ["b"], notFound: ["x"], error: null });
    expect(outcomeMessage(out)).toMatch(/@b は選択済み.*@x は Paperpile の一覧にありません/);
  });

  it("asks nothing when nothing can be selected", async () => {
    const api = fakeApi([], []);
    expect((await loadCitedPapers(["x"], api)).notFound).toEqual(["x"]);
    expect(api.selectPapers).not.toHaveBeenCalled();
  });

  it("reports the server's error", async () => {
    const out = await loadCitedPapers(["a"], fakeApi([item("r1", "a")], [status(false, "429")]));
    expect(outcomeMessage(out)).toContain("429");
    expect(outcomeMessage({ added: ["a"], unreadable: [], notFound: [], error: null })).toBeNull();
  });
});
