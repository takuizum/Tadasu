import { type FormEvent, type ReactNode, useCallback, useEffect, useState } from "react";
import { getOllamaModels, getSettings, updateSettings } from "../lib/api";
import type {
  EditableSettings,
  OllamaModels,
  SecretsSet,
  SettingsInfo,
  SettingsUpdate,
} from "../types/factcheck";

interface Props {
  /** Called after settings were saved and applied, so the document can be re-checked. */
  onSaved(): void;
}

type Provider = EditableSettings["strict_llm_provider"];

const MODEL_OPTIONS: Record<Provider, { placeholder: string; list?: string }> = {
  anthropic: { placeholder: "例: claude-opus-5-5" },
  gemini: { placeholder: "例: gemini-4-hydrogen" },
  ollama: { placeholder: "例: qwen3:4b-instruct", list: "ollama-models" },
};

const INPUT =
  "w-full rounded border border-slate-300 bg-white px-2 py-1 disabled:bg-slate-100 disabled:text-slate-500";

const SECRET_LABEL: Record<keyof SecretsSet, string> = {
  anthropic_api_key: "Anthropic APIキー",
  gemini_api_key: "Gemini APIキー",
  tavily_api_key: "Tavily APIキー",
  semantic_scholar_api_key: "Semantic Scholar APIキー（任意）",
  paperpile_bib_url: "自動更新 BibTeX の URL（BibTeX ファイルが空のときに使う）",
};

export function SettingsPanel({ onSaved }: Props) {
  const [info, setInfo] = useState<SettingsInfo | null>(null);
  // Only what the user changed; everything else is left alone on save
  const [edits, setEdits] = useState<SettingsUpdate>({});
  const [ollama, setOllama] = useState<OllamaModels | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const loadModels = useCallback(async () => {
    try {
      setOllama(await getOllamaModels());
    } catch {
      setOllama({ reachable: false, models: [] });
    }
  }, []);

  useEffect(() => {
    getSettings()
      .then(setInfo)
      .catch((e: Error) => setMessage({ ok: false, text: e.message }));
    void loadModels();
  }, [loadModels]);

  if (!info) {
    return <p className="p-3 text-sm text-slate-500">{message?.text ?? "設定を読み込み中…"}</p>;
  }

  const form: EditableSettings = { ...info.values, ...edits };
  const locked = (field: keyof SettingsUpdate) => info.overridden.includes(field);
  const set = <K extends keyof SettingsUpdate>(field: K, value: SettingsUpdate[K]) => {
    setMessage(null);
    setEdits((prev) => {
      const next = { ...prev, [field]: value };
      const saved = field in info.values ? info.values[field as keyof EditableSettings] : undefined;
      if (saved !== undefined && (saved ?? "") === (value ?? "")) delete next[field];
      return next;
    });
  };
  const dirty = Object.keys(edits).length > 0;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      setInfo(await updateSettings(edits));
      setEdits({});
      setMessage({ ok: true, text: "保存しました。新しい設定で検証し直します。" });
      onSaved();
      void loadModels();
    } catch (err) {
      setMessage({ ok: false, text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const field = (name: keyof SettingsUpdate, label: string, control: ReactNode, hint?: ReactNode) => (
    <label className="block space-y-0.5">
      <span className="text-xs font-medium text-slate-700">{label}</span>
      {control}
      {locked(name) && (
        <span className="block text-xs text-amber-700">
          環境変数 {name.toUpperCase()} で指定されているため、ここでは変更できません。
        </span>
      )}
      {hint && <span className="block text-xs text-slate-500">{hint}</span>}
    </label>
  );

  const text = (
    name: Exclude<keyof EditableSettings, "paperpile_auto_sync" | "llm_timeout_seconds">,
    label: string,
    options: { placeholder?: string; hint?: ReactNode; list?: string } = {},
  ) =>
    field(
      name,
      label,
      <input
        type="text"
        value={form[name] ?? ""}
        onChange={(e) => set(name, e.target.value as never)}
        placeholder={options.placeholder}
        list={options.list}
        disabled={locked(name)}
        autoComplete="off"
        spellCheck={false}
        className={INPUT}
      />,
      options.hint,
    );

  const secret = (name: keyof SecretsSet, hint?: ReactNode) => {
    const removing = edits[name] === "";
    return (
      <div className="space-y-0.5">
        {field(
          name,
          SECRET_LABEL[name],
          <input
            type="password"
            value={edits[name] ?? ""}
            onChange={(e) => {
              const value = e.target.value;
              if (value) return set(name, value);
              // Emptied by typing: back to "unchanged", not "remove"
              setEdits(({ [name]: _, ...rest }) => rest);
            }}
            placeholder={
              removing
                ? "保存すると削除されます"
                : info.secrets_set[name]
                  ? "設定済み（変更するときだけ入力）"
                  : "未設定"
            }
            disabled={locked(name)}
            autoComplete="new-password"
            className={INPUT}
          />,
          hint,
        )}
        {info.secrets_set[name] && !locked(name) && (
          <button
            type="button"
            onClick={() =>
              removing ? setEdits(({ [name]: _, ...rest }) => rest) : set(name, "")
            }
            className="text-xs text-slate-500 underline hover:text-red-600"
          >
            {removing ? "削除をやめる" : "保存済みの値を削除"}
          </button>
        )}
      </div>
    );
  };

  const provider = (name: "strict_llm_provider" | "light_llm_provider") =>
    field(
      name,
      "使うサービス",
      <select
        value={form[name]}
        onChange={(e) => set(name, e.target.value as Provider)}
        disabled={locked(name)}
        className={INPUT}
      >
        <option value="anthropic">Claude（Anthropic API・有料）</option>
        <option value="gemini">Gemini（Google API・無料枠あり）</option>
        <option value="ollama">Ollama（この Mac / PC で実行）</option>
      </select>,
    );

  const modelOptions = (p: Provider) => MODEL_OPTIONS[p];

  const chosen = (p: Provider) => form.strict_llm_provider === p || form.light_llm_provider === p;
  const uses = (p: Provider) =>
    (!!form.strict_llm_model && form.strict_llm_provider === p) ||
    (!!form.light_llm_model && form.light_llm_provider === p);

  return (
    <form onSubmit={onSubmit} className="space-y-4 p-3 text-sm">
      <datalist id="ollama-models">
        {ollama?.models.map((m) => <option key={m} value={m} />)}
      </datalist>

      <Section title="照合に使う LLM">
        {provider("strict_llm_provider")}
        {text("strict_llm_model", "モデル（空にすると照合しない）", modelOptions(form.strict_llm_provider))}
        {(chosen("anthropic") || info.secrets_set.anthropic_api_key) && secret("anthropic_api_key")}
        {uses("anthropic") && (
          <Note>
            Claude を使うと、検証する文・その段落・見つかった根拠（論文の本文の一部を含む）が Anthropic
            に送られます。
          </Note>
        )}
        {(chosen("gemini") || info.secrets_set.gemini_api_key) && secret("gemini_api_key")}
        {chosen("gemini") && (
          <Note>
            Gemini を使うと、検証する文・その段落・見つかった根拠（論文の本文の一部を含む）が Google
            に送られます。無料枠では、送った内容が Google
            の製品の改善に使われ、人が読むこともあります。未発表の原稿には、支払いを設定した有料枠のキーを使ってください。
          </Note>
        )}
        {uses("ollama") && (
          <Note>
            手元での実行は、パソコンの性能とモデルの大きさで速さが大きく変わります。CPU
            だけで動かすと、1文に20〜40秒かかることがあります。遅いときは qwen3:4b-instruct
            などの小さいモデルか、Claude・Gemini を試してください。
          </Note>
        )}
        {field(
          "llm_timeout_seconds",
          "1回の照合を待つ上限（秒）",
          <input
            type="number"
            min={5}
            max={3600}
            step="any"
            required
            value={Number.isNaN(form.llm_timeout_seconds) ? "" : form.llm_timeout_seconds}
            onChange={(e) => set("llm_timeout_seconds", e.target.valueAsNumber)}
            disabled={locked("llm_timeout_seconds")}
            className={INPUT}
          />,
          "「タイムアウトしました」と出るときに延ばします。",
        )}
        <details>
          <summary className="cursor-pointer text-xs text-slate-600">
            2段階照合（先に軽いモデルで判定する・任意）
          </summary>
          <div className="mt-2 space-y-2">
            <p className="text-xs text-slate-500">
              軽いモデルが「要修正」とした文だけを、上のモデルで確かめます。軽いモデルが見逃した誤りは、そのまま残ります。
            </p>
            {provider("light_llm_provider")}
            {text("light_llm_model", "軽いモデル（空にすると使わない）", modelOptions(form.light_llm_provider))}
          </div>
        </details>
      </Section>

      <Section title="Ollama">
        {text("ollama_base_url", "接続先 URL", {
          hint: "別のマシンを指定すると、文章と根拠がそのマシンに送られます。",
        })}
        <p className="text-xs text-slate-600">
          {ollama === null
            ? "確認中…"
            : ollama.reachable
              ? `接続できました。インストール済み: ${ollama.models.join("、") || "なし"}`
              : "接続できません。Ollama を使う場合は起動してください。"}{" "}
          <button type="button" onClick={() => void loadModels()} className="underline">
            再確認
          </button>
        </p>
      </Section>

      <Section title="Paperpile">
        {text("paperpile_dir", "PDF フォルダ", { placeholder: "/Users/…/Paperpile/All Papers" })}
        {text("paperpile_bib", "BibTeX ファイル", { placeholder: "/Users/…/paperpile.bib" })}
        {secret("paperpile_bib_url")}
        <label className="flex items-center gap-1.5 text-xs text-slate-700">
          <input
            type="checkbox"
            checked={form.paperpile_auto_sync}
            onChange={(e) => set("paperpile_auto_sync", e.target.checked)}
            disabled={locked("paperpile_auto_sync")}
          />
          フォルダや BibTeX が変わったら自動で同期する
        </label>
        <p className="text-xs text-slate-500">
          自動同期を使わないときは、保存したあと「資料」タブの「今すぐ同期」を押してください。
        </p>
      </Section>

      <Section title="検索">
        {field(
          "search_provider",
          "Web・学術検索",
          <select
            value={form.search_provider}
            onChange={(e) =>
              set("search_provider", e.target.value as EditableSettings["search_provider"])
            }
            disabled={locked("search_provider")}
            className={INPUT}
          >
            <option value="none">使わない（手元の資料だけ）</option>
            <option value="tavily">Tavily（Web 検索）</option>
            <option value="semantic_scholar">Semantic Scholar（論文検索）</option>
          </select>,
          form.search_provider !== "none" && "検証する文が検索サービスに送られます。",
        )}
        {form.search_provider === "tavily" && secret("tavily_api_key")}
        {form.search_provider === "semantic_scholar" && secret("semantic_scholar_api_key")}
        {text("embedding_model", "埋め込みモデル（Ollama。空にすると、日本語の文に合う英語論文を見落としやすい）", {
          placeholder: "例: qwen3-embedding:0.6b",
          list: "ollama-models",
          hint: "言い換えた文や、日本語の文から英語の論文も探せるようになります。変えるとベクトルを作り直します。",
        })}
        {text("reranker_model", "リランカー（空なら絞り込まない）", {
          placeholder: "例: jinaai/jina-reranker-v2-base-multilingual",
          hint: "関係のない根拠を捨てます。初回は約1GBのモデルを Hugging Face からダウンロードします。例のモデルは非商用ライセンスです。",
        })}
      </Section>

      <div className="sticky bottom-0 -mx-3 space-y-1 border-t border-slate-200 bg-slate-50 px-3 py-2">
        <div className="flex items-center gap-2">
          <button
            type="submit"
            disabled={busy || !dirty}
            className="rounded bg-blue-600 px-3 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
          >
            {busy ? "保存中…" : "保存して反映"}
          </button>
          {dirty && !busy && (
            <button
              type="button"
              onClick={() => {
                setEdits({});
                setMessage(null);
              }}
              className="text-xs text-slate-600 underline"
            >
              変更を取り消す
            </button>
          )}
        </div>
        {message && (
          <p role="status" className={`text-xs ${message.ok ? "text-emerald-700" : "text-red-600"}`}>
            {message.ok ? "✓" : "⚠"} {message.text}
          </p>
        )}
        <p className="break-all text-xs text-slate-400">保存先: {info.env_path}</p>
      </div>
    </form>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
      <h2 className="font-medium text-slate-800">{title}</h2>
      {children}
    </section>
  );
}

function Note({ children }: { children: ReactNode }) {
  return <p className="rounded bg-amber-50 p-2 text-xs text-amber-900">{children}</p>;
}
