import type { ReactNode } from "react";
import type { LLMProvider } from "../types/factcheck";

export function Note({ children }: { children: ReactNode }) {
  return <p className="rounded bg-amber-50 p-2 text-xs text-amber-900">{children}</p>;
}

/**
 * How much one sentence costs, for the services that charge by the token. Measured with
 * backend/eval/tokens.py (eval/README.md); update both together.
 */
export function TokenNote() {
  return (
    <p className="text-xs text-slate-500">
      使う量の目安（1文の照合）: 入力 約2,400〜3,800 トークン、出力 約90 トークン（根拠5件のとき。日本語の根拠が多いほど増え、上限の12件では入力が最大 約7,900）。照合し直すのは、直した文と次の文だけです。修正案は押したときに約750、引用候補は探すときに1文で約3,200 トークン使います。数え方はモデルで違うので前後します。
    </p>
  );
}

/** Where to find the URL to enter; shared by the settings tab and the guide */
export function OpenAIUrlHint() {
  return (
    <>
      /chat/completions の手前までを入れます。例: OpenAI は https://api.openai.com/v1、Gemini は
      https://generativelanguage.googleapis.com/v1beta/openai、LM Studio は http://localhost:1234/v1。
      Ollama は上の「Ollama」を選んでください（こちらからでは長い根拠を渡せません）。
    </>
  );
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
  if (provider === "openai") {
    return (
      <Note>
        OpenAI 互換 API を使うと、検証する文・直前の1文・見つかった根拠（論文の本文の一部を含む）が、入力した URL
        のサービスに送られます。LM Studio などをこのパソコンで動かしているなら、外には出ません。サービスによっては、送った内容を学習に使います（無料枠に多い）。未発表の原稿に使う前に、そのサービスの規約を確かめてください。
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
      などの小さいモデルか、Claude・OpenAI 互換 API を試してください。
    </Note>
  );
}
