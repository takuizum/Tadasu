import { useCallback, useEffect, useState } from "react";
import { listModels } from "../../lib/api";
import { isInstalled } from "../../lib/setup";
import type { ModelList, SettingsInfo } from "../../types/factcheck";
import { OllamaMissing } from "./OllamaMissing";
import { OllamaPull } from "./OllamaPull";

/** The embedding model runs in Ollama whichever LLM was chosen */
export function SearchStep({ info }: { info: SettingsInfo }) {
  const model = info.values.embedding_model;
  const [list, setList] = useState<ModelList | null>(null);

  const load = useCallback(async () => {
    setList(null);
    setList(
      await listModels("ollama", {}).catch(
        (e: Error): ModelList => ({ ok: false, models: [], message: e.message }),
      ),
    );
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="space-y-3">
      <p className="text-slate-600">
        論文の中から、言い回しが違っても意味の近い箇所を探すためのモデルです。日本語の文を英語の論文と照らし合わせるときに、特に効きます。このパソコンの
        Ollama で動き、文章は外に送りません。
      </p>
      {!model ? (
        <p className="text-slate-700">
          使わない設定になっています。使う場合は「設定」タブの「埋め込みモデル」で選んでください。
        </p>
      ) : !list ? (
        <p className="text-xs text-slate-500">調べています…</p>
      ) : !list.ok ? (
        <OllamaMissing onRetry={() => void load()} />
      ) : isInstalled(model, list.models) ? (
        <p className="text-emerald-700">✓ {model} を使えます。</p>
      ) : (
        <OllamaPull
          model={model}
          size={model === info.defaults.embedding_model ? "約640MB" : "大きさはモデルによります"}
          onDone={() => void load()}
        />
      )}
      {model && !(list?.ok && isInstalled(model, list.models)) && (
        <p className="text-xs text-slate-500">
          なくても使えますが、同じ語句を含む箇所しか見つからず、根拠を見落としやすくなります。あとから用意すれば、自動で使い始めます。
        </p>
      )}
    </div>
  );
}
