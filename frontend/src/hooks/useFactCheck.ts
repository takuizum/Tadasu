import { useCallback, useEffect, useRef, useState } from "react";
import { ResultCache } from "../lib/resultCache";
import { segmentDocument } from "../lib/segments";
import type { CheckJob, CheckRequest, PlacedResult, VerificationResult } from "../types/factcheck";

export type CheckStatus = "idle" | "checking" | "error";

export interface FactCheckState {
  results: PlacedResult[];
  /** The exact document text `results` positions refer to. */
  sourceDoc: string;
  status: CheckStatus;
  error: string | null;
}

const IDLE_DELAY_MS = 2500;
const SENTENCE_END_DELAY_MS = 600;

/**
 * Debounces edits, sends only paragraphs whose hash has no complete result, and streams
 * results over SSE. Starting a new check closes the previous stream; its unfinished
 * paragraphs are re-requested.
 */
export function useFactCheck(
  doc: string,
  sentenceEnded: boolean,
): FactCheckState & { recheckAll(): void } {
  const cache = useRef(new ResultCache()).current;
  const esRef = useRef<EventSource | null>(null);
  const inflightRef = useRef<string[]>([]);
  const runIdRef = useRef(0);
  const [state, setState] = useState<FactCheckState>({
    results: [],
    sourceDoc: "",
    status: "idle",
    error: null,
  });

  const cancelStream = useCallback(() => {
    esRef.current?.close();
    esRef.current = null;
    cache.reset(inflightRef.current);
    inflightRef.current = [];
  }, [cache]);

  const run = useCallback(
    async (text: string) => {
      const runId = ++runIdRef.current;
      const segments = await segmentDocument(text);
      if (runId !== runIdRef.current) return;
      cancelStream();

      const publish = (patch: Partial<FactCheckState> = {}) =>
        setState((s) => ({ ...s, ...patch, results: cache.place(segments), sourceDoc: text }));

      const todo = cache.pending(segments);
      if (todo.length === 0) return publish({ status: "idle", error: null });
      publish({ status: "checking", error: null });

      const hashes = todo.map((s) => s.hash);
      inflightRef.current = hashes;
      const fail = (message: string) => {
        if (runId !== runIdRef.current) return;
        cancelStream();
        publish({ status: "error", error: message });
      };

      let job: CheckJob;
      try {
        const body: CheckRequest = { segments: todo.map(({ hash, text }) => ({ hash, text })) };
        const res = await fetch("/api/check", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        job = await res.json();
      } catch (e) {
        return fail(`検証リクエストに失敗しました: ${(e as Error).message}`);
      }
      if (runId !== runIdRef.current) return;

      const es = new EventSource(`/api/check/${job.job_id}/stream`);
      esRef.current = es;
      es.addEventListener("result", (e) => {
        cache.add(JSON.parse((e as MessageEvent).data) as VerificationResult);
        publish();
      });
      es.addEventListener("done", () => {
        cache.markComplete(hashes);
        inflightRef.current = [];
        es.close();
        esRef.current = null;
        publish({ status: "idle" });
      });
      // Fires for both server-sent `event: error` (has data) and connection failures.
      // Never let EventSource auto-reconnect: the job is consumed on first GET.
      es.addEventListener("error", (e) => {
        const data = (e as MessageEvent).data;
        fail(data ? JSON.parse(data).message : "サーバーとの接続が切れました");
      });
    },
    [cache, cancelStream],
  );

  useEffect(() => {
    const t = setTimeout(() => run(doc), sentenceEnded ? SENTENCE_END_DELAY_MS : IDLE_DELAY_MS);
    return () => clearTimeout(t);
  }, [doc, sentenceEnded, run]);

  useEffect(() => cancelStream, [cancelStream]);

  // Re-check the whole document now, e.g. after evidence sources were added or removed
  const docRef = useRef(doc);
  docRef.current = doc;
  const recheckAll = useCallback(() => {
    cancelStream();
    cache.clear();
    void run(docRef.current);
  }, [cache, cancelStream, run]);

  return { ...state, recheckAll };
}
