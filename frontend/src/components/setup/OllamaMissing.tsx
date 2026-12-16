import { LINK, SECONDARY } from "./parts";

/** Ollama did not answer: not installed, or not started */
export function OllamaMissing({ onRetry }: { onRetry(): void }) {
  return (
    <div className="space-y-2 rounded border border-slate-200 bg-slate-50 p-2 text-xs text-slate-700">
      <p>Ollama が見つかりません。次の順に進めてください。</p>
      <ol className="list-decimal space-y-0.5 pl-5">
        <li>
          <a href="https://ollama.com/download" target="_blank" rel="noreferrer" className={LINK}>
            Ollama のサイト
          </a>
          からアプリを入れる（無料。入っていれば不要です）
        </li>
        <li>Ollama を起動する</li>
        <li>下のボタンを押す</li>
      </ol>
      <button type="button" onClick={onRetry} className={SECONDARY}>
        もう一度確認する
      </button>
    </div>
  );
}
