/**
 * Load the papers a claim cites but that are not read yet, from where it is shown
 * ("引用先が未読み込み"). Uses the Paperpile list (API key) like the 資料 tab does: select the
 * references, then wait for the server to read them. Anything else is added in the 資料 tab.
 */

import { getPaperpileLibrary, getPaperpileStatus, selectPapers } from "./api";
import type { PaperpileStatus, VerificationResult } from "../types/factcheck";

/** The cited keys without text: all of them when none was loaded, else the missing ones */
export function unloadedKeys(r: Pick<VerificationResult, "claim" | "unverified_reason" | "missing_citations">): string[] {
  return r.unverified_reason === "citation_missing" ? r.claim.citation_keys : r.missing_citations;
}

export interface LoadOutcome {
  /** Selected now and read (the check should run again) */
  added: string[];
  /** Selected before, yet without text: the PDF could not be read and there is no abstract */
  unreadable: string[];
  /** Not in the Paperpile list */
  notFound: string[];
  /** The server's error after reading, if any */
  error: string | null;
}

export interface LoadApi {
  getPaperpileLibrary: typeof getPaperpileLibrary;
  selectPapers: typeof selectPapers;
  getPaperpileStatus: typeof getPaperpileStatus;
  sleep(ms: number): Promise<void>;
}

const defaultApi: LoadApi = {
  getPaperpileLibrary,
  selectPapers,
  getPaperpileStatus,
  sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
};

/** Reading many PDFs can take minutes; the 資料 tab still shows how it goes after this */
const MAX_WAIT_MS = 10 * 60_000;
const POLL_MS = 1000;

export async function loadCitedPapers(keys: string[], api: LoadApi = defaultApi): Promise<LoadOutcome> {
  const { items } = await api.getPaperpileLibrary();
  const byKey = new Map(items.map((i) => [i.citation_key, i]));
  const add = keys.filter((k) => byKey.get(k) && !byKey.get(k)!.selected);
  const outcome: LoadOutcome = {
    added: add,
    unreadable: keys.filter((k) => byKey.get(k)?.selected),
    notFound: keys.filter((k) => !byKey.has(k)),
    error: null,
  };
  if (!add.length) return outcome;

  let status: PaperpileStatus = await api.selectPapers({ add: add.map((k) => byKey.get(k)!.id) });
  for (let waited = 0; status.progress && waited < MAX_WAIT_MS; waited += POLL_MS) {
    await api.sleep(POLL_MS);
    status = await api.getPaperpileStatus();
  }
  outcome.error = status.sync_error;
  return outcome;
}

const keyList = (keys: string[]) => keys.map((k) => `@${k}`).join("、");

/** What to tell the user after loading, or null when everything was loaded */
export function outcomeMessage(o: LoadOutcome): string | null {
  const parts: string[] = [];
  if (o.error) parts.push(`読み込みでエラーが出ました: ${o.error}`);
  if (o.unreadable.length) {
    parts.push(`${keyList(o.unreadable)} は選択済みですが、PDF も Abstract も読めていません。`);
  }
  if (o.notFound.length) {
    parts.push(
      `${keyList(o.notFound)} は Paperpile の一覧にありません。「資料」タブで PDF か Webページを追加し、引用キーを合わせてください（Paperpile に最近足したなら「一覧を更新」）。`,
    );
  }
  return parts.length ? parts.join(" ") : null;
}

/** What the result cards need from the app */
export interface CitationLoader {
  /** Load the keys; resolves to a message for the user, or null when all were loaded */
  load(keys: string[]): Promise<string | null>;
  openSources(): void;
}

export const loadLabel = (keys: string[]) => `引用した文献を読み込む（${keyList(keys)}）`;
export const LOADED_NOTE = "読み込みました。検証し直しています。";
