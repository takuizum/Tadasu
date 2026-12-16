import { useEffect, useRef, useState } from "react";
import { getPull, startPull } from "../../lib/api";
import { pullProgress } from "../../lib/setup";
import type { PullStatus } from "../../types/factcheck";
import { SECONDARY } from "./parts";

interface Props {
  model: string;
  size: string;
  onDone(): void;
}

/** Download button with progress. The download belongs to the server, so one that was started
 * earlier is picked up again. */
export function OllamaPull({ model, size, onDone }: Props) {
  const [status, setStatus] = useState<PullStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const done = useRef(onDone);
  done.current = onDone;
  const running = status?.state === "running";

  useEffect(() => {
    getPull(model)
      .then((s) => s.state === "running" && setStatus(s))
      .catch(() => {}); // the button still works, and reports what is wrong
  }, [model]);

  useEffect(() => {
    if (!running) return;
    const timer = setInterval(async () => {
      try {
        const next = await getPull(model);
        setStatus(next);
        if (next.state === "done") done.current();
      } catch (e) {
        setStatus(null);
        setError((e as Error).message);
      }
    }, 1000);
    return () => clearInterval(timer);
  }, [running, model]);

  const start = async () => {
    setError(null);
    try {
      setStatus(await startPull(model));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (status && running) {
    const { percent, text } = pullProgress(status);
    return (
      <div className="space-y-1 text-xs text-slate-600">
        <progress className="w-full accent-blue-600" max={100} value={percent ?? undefined} aria-label={`${model} の取得`} />
        <p>
          {model} を取得しています: {text}
        </p>
        <p className="text-slate-500">この画面を閉じても続きます。</p>
      </div>
    );
  }
  const failure = error ?? (status?.state === "failed" ? status.message : null);
  return (
    <div className="space-y-1">
      <button type="button" onClick={() => void start()} className={SECONDARY}>
        {model} を取得する（{size}）
      </button>
      {failure && (
        <p role="alert" className="text-xs text-red-600">
          ⚠ {failure}
        </p>
      )}
    </div>
  );
}
