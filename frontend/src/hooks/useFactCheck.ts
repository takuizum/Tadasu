import { useCallback, useEffect, useRef, useState } from "react";
import { ResultCache } from "../lib/resultCache";
import { type DocSegment, type ManualRange, manualSegments, segmentDocument } from "../lib/segments";
import type {
  CheckJob,
  CheckProgress,
  CheckRequest,
  PlacedResult,
  VerificationResult,
} from "../types/factcheck";

export type CheckStatus = "idle" | "checking" | "error";

export interface FactCheckState {
  /** Results to show: claims the user marked OK are left out */
  results: PlacedResult[];
  /** The exact document text `results` positions refer to. */
  sourceDoc: string;
  status: CheckStatus;
  /** Sentences finished in the running check; null until the server has counted them */
  progress: CheckProgress | null;
  error: string | null;
}

const IDLE_DELAY_MS = 2500;
const SENTENCE_END_DELAY_MS = 600;

/** Key under which a claim marked OK is stored; also sent to the backend as `skip`. */
export const approvalKey = (text: string) => text.trim();

/**
 * Debounces edits, sends only segments (paragraphs and user-selected ranges) whose hash has
 * no complete result, and streams results over SSE. Starting a new check closes the
 * previous stream; its unfinished segments are re-requested.
 *
 * Approved claim texts are sent as `skip`, so they are not verified again; once their text
 * changes they no longer match and get checked like any other sentence.
 */
export function useFactCheck(
  doc: string,
  sentenceEnded: boolean,
  manual: ManualRange[],
  approved: ReadonlySet<string>,
  excludedLines: readonly number[] = [],
): FactCheckState & { recheckAll(): void; recheckAt(pos: number): void } {
  const cache = useRef(new ResultCache()).current;
  const esRef = useRef<EventSource | null>(null);
  const inflightRef = useRef<string[]>([]);
  const runIdRef = useRef(0);
  const inputs = useRef({ doc, manual, approved, excludedLines });
  inputs.current = { doc, manual, approved, excludedLines };
  const [state, setState] = useState<FactCheckState>({
    results: [],
    sourceDoc: "",
    status: "idle",
    progress: null,
    error: null,
  });

  const cancelStream = useCallback(() => {
    esRef.current?.close();
    esRef.current = null;
    cache.reset(inflightRef.current);
    inflightRef.current = [];
  }, [cache]);

  const segmentsOf = useCallback(async (): Promise<[string, DocSegment[]]> => {
    const { doc: text, manual: ranges, excludedLines: skipped } = inputs.current;
    const excludedSet = skipped.length > 0 ? new Set(skipped) : undefined;
    const [paras, spans] = await Promise.all([
      segmentDocument(text, excludedSet),
      manualSegments(text, ranges),
    ]);
    return [text, [...paras, ...spans]];
  }, []);

  const run = useCallback(
    async (before?: (segments: DocSegment[]) => void) => {
      const runId = ++runIdRef.current;
      const [text, segments] = await segmentsOf();
      if (runId !== runIdRef.current) return;
      cancelStream();
      before?.(segments);

      const publish = (patch: Partial<FactCheckState> = {}) => {
        const ok = inputs.current.approved;
        const results = cache.place(segments).filter((r) => !ok.has(approvalKey(r.claim.text)));
        setState((s) => ({ ...s, ...patch, results, sourceDoc: text }));
      };

      const todo = cache.pending(segments);
      if (todo.length === 0) return publish({ status: "idle", progress: null, error: null });
      publish({ status: "checking", progress: null, error: null });

      const hashes = todo.map((s) => s.hash);
      inflightRef.current = hashes;
      const fail = (message: string) => {
        if (runId !== runIdRef.current) return;
        cancelStream();
        publish({ status: "error", progress: null, error: message });
      };

      let job: CheckJob;
      try {
        const body: CheckRequest = {
          segments: todo.map(({ hash, text, forced, context, scope }) => ({
            hash,
            text,
            ...(forced && { forced, context: context ?? null }),
            ...(scope && { scope }),
          })),
          skip: [...inputs.current.approved],
        };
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
      es.addEventListener("progress", (e) => {
        const progress = JSON.parse((e as MessageEvent).data) as CheckProgress;
        setState((s) => ({ ...s, progress }));
      });
      es.addEventListener("done", () => {
        cache.markComplete(hashes);
        inflightRef.current = [];
        es.close();
        esRef.current = null;
        publish({ status: "idle", progress: null });
      });
      // Fires for both server-sent `event: error` (has data) and connection failures.
      // Never let EventSource auto-reconnect: the job is consumed on first GET.
      es.addEventListener("error", (e) => {
        const data = (e as MessageEvent).data;
        fail(data ? JSON.parse(data).message : "サーバーとの接続が切れました");
      });
    },
    [cache, cancelStream, segmentsOf],
  );

  // Typing: debounced
  useEffect(() => {
    const t = setTimeout(() => run(), sentenceEnded ? SENTENCE_END_DELAY_MS : IDLE_DELAY_MS);
    return () => clearTimeout(t);
  }, [doc, sentenceEnded, run]);

  // A range added/toggled, excluded line toggled, or an approval changed: act now.
  const manualKey = manual.map((r) => `${r.id}:${r.enabled}`).join(",");
  const excludedKey = excludedLines.join(",");
  const prevApproved = useRef(approved);
  useEffect(() => {
    const revoked = [...prevApproved.current].filter((t) => !approved.has(t));
    prevApproved.current = approved;
    void run((segments) => {
      // Segments checked while a claim was approved have no result for it: check them again
      if (revoked.length > 0) {
        cache.forget(segments.filter((s) => revoked.some((t) => s.text.includes(t))).map((s) => s.hash));
      }
    });
  }, [manualKey, excludedKey, approved, run, cache]);

  useEffect(() => cancelStream, [cancelStream]);

  // Re-check the whole document now, e.g. after evidence sources were added or removed
  const recheckAll = useCallback(() => {
    cancelStream();
    cache.clear();
    void run();
  }, [cache, cancelStream, run]);

  // Re-check only the segment(s) containing `pos` (e.g. cursor position shortcut)
  const recheckAt = useCallback(
    (pos: number) => {
      void run((segments) => {
        const hits = segments.filter((s) => s.from <= pos && pos <= s.from + s.text.length);
        if (hits.length > 0) cache.forget(hits.map((s) => s.hash));
      });
    },
    [cache, run],
  );

  return { ...state, recheckAll, recheckAt };
}
