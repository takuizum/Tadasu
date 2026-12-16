import type { ReactNode } from "react";
import type { LLMProvider } from "../types/factcheck";

export function Note({ children }: { children: ReactNode }) {
  return <p className="rounded bg-amber-50 p-2 text-xs text-amber-900">{children}</p>;
}

/** What choosing this service means for the manuscript. Shown wherever it can be chosen. */
export function ProviderNote({ provider }: { provider: LLMProvider }) {
  if (provider === "anthropic") {
    return (
      <Note>
        Claude を使うと、検証する文・直前の1文・見つかった根拠（論文の本文の一部を含む）が Anthropic
        に送られます。
      </Note>
    );
  }
  if (provider === "gemini") {
    return (
      <Note>
        Gemini を使うと、検証する文・直前の1文・見つかった根拠（論文の本文の一部を含む）が Google
        に送られます。無料枠では、送った内容が Google
        の製品の改善に使われ、人が読むこともあります。未発表の原稿には、支払いを設定した有料枠のキーを使ってください。
      </Note>
    );
  }
  return (
    <Note>
      手元での実行は、パソコンの性能とモデルの大きさで速さが大きく変わります。CPU
      だけで動かすと、1文に20〜40秒かかることがあります。遅いときは qwen3:4b-instruct
      などの小さいモデルか、Claude・Gemini を試してください。
    </Note>
  );
}
