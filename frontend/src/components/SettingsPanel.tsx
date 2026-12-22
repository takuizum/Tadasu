import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { getSettings, listModels, testConnection, updateSettings } from "../lib/api";
import type {
  ConnectionTarget,
  ConnectionTestResult,
  EditableSettings,
  ModelList,
  SecretsSet,
  SettingsInfo,
  SettingsUpdate,
} from "../types/factcheck";
import { ModelPicker, type PickerOption } from "./ModelPicker";
import { PaperpileKeyHint } from "./PaperpileApi";
import { OpenAIUrlHint, ProviderNote, TokenNote } from "./ProviderNote";

interface Props {
  /** Called after settings were saved and applied, so the document can be re-checked. */
  onSaved(): void;
  onOpenGuide(): void;
}

type Provider = EditableSettings["strict_llm_provider"];

const MODEL_EXAMPLE: Record<Provider, string> = {
  anthropic: "例: claude-opus-5-5",
  gemini: "例: gemini-4-hydrogen",
  openai: "サービスでのモデル名",
  ollama: "例: qwen3:4b-instruct",
};

/** The settings that decide which models a service can list */
const ACCESS_FIELDS = {
  anthropic: ["anthropic_api_key"],
  gemini: ["gemini_api_key"],
  openai: ["openai_base_url", "openai_api_key"],
  ollama: ["ollama_base_url"],
} as const satisfies Record<Provider, readonly (keyof SettingsUpdate)[]>;

/** Services whose list cannot be had without a key */
const KEY_FIELD = {
  anthropic: "anthropic_api_key",
  gemini: "gemini_api_key",
} as const satisfies Partial<Record<Provider, keyof SecretsSet>>;

/** The two measured in backend/eval/README.md */
const RERANKERS: PickerOption[] = [
  { id: "jinaai/jina-reranker-v2-base-multilingual", label: "jina v2 多言語・非商用のみ" },
  { id: "BAAI/bge-reranker-v2-m3-int8", label: "bge v2 m3・商用可" },
];

const INPUT =
  "w-full rounded border border-slate-300 bg-white px-2 py-1 disabled:bg-slate-100 disabled:text-slate-500";

const SECRET_LABEL: Record<keyof SecretsSet, string> = {
  anthropic_api_key: "Anthropic APIキー",
  gemini_api_key: "Gemini APIキー",
  openai_api_key: "OpenAI 互換 API の APIキー",
  tavily_api_key: "Tavily APIキー",
  semantic_scholar_api_key: "Semantic Scholar APIキー（任意）",
  paperpile_bib_url: "自動更新 BibTeX の URL（BibTeX ファイルが空のときに使う）",
  paperpile_api_key: "Paperpile の APIキー",
};

/** Unsaved changes that matter for each connection test */
const TEST_FIELDS: Record<ConnectionTarget, (keyof SettingsUpdate)[]> = {
  strict_llm: [
    "strict_llm_provider",
    "strict_llm_model",
    "anthropic_api_key",
    "gemini_api_key",
    "openai_base_url",
    "openai_api_key",
    "ollama_base_url",
    "ollama_num_ctx",
    "llm_timeout_seconds",
  ],
  light_llm: [
    "light_llm_provider",
    "light_llm_model",
    "anthropic_api_key",
    "gemini_api_key",
    "openai_base_url",
    "openai_api_key",
    "ollama_base_url",
    "ollama_num_ctx",
    "llm_timeout_seconds",
  ],
  search: ["search_provider", "tavily_api_key", "semantic_scholar_api_key"],
  paperpile: ["paperpile_api_key"],
};

/** Limits match SettingsUpdate in backend/app/schemas.py */
const ADVANCED = [
  {
    name: "max_concurrent_claims",
    label: "同時に照合する文の数",
    min: 1,
    max: 16,
    step: 1,
    hint: "増やすと速くなりますが、API の回数制限に当たりやすくなります。手元の Ollama では、増やしても速くならないことがあります。",
  },
  {
    name: "evidence_per_source",
    label: "1回の検索で集める根拠の件数",
    min: 1,
    max: 20,
    step: 1,
    hint: "減らすと速く安くなりますが、根拠を見落としやすくなります。",
  },
  {
    name: "max_evidence",
    label: "1つの文について LLM に渡す根拠の上限（件）",
    min: 1,
    max: 40,
    step: 1,
    hint: "増やすと LLM に送る量が増えます。Ollama では「渡せる長さ」も合わせて増やしてください。",
  },
  {
    name: "ollama_num_ctx",
    label: "Ollama に渡せる長さ（トークン）",
    min: 2048,
    max: 262144,
    step: 1,
    hint: "「長すぎます」と出るときに増やします。増やすとメモリを多く使います。",
  },
  {
    name: "vector_min_similarity",
    label: "ベクトル検索で捨てる類似度（0〜1、これ未満を捨てる）",
    min: 0,
    max: 1,
    step: 0.01,
    hint: "初期値は qwen3-embedding:0.6b で測った値です。0.5 以上にすると、関係のある根拠も捨てます。",
  },
  {
    name: "reranker_min_score",
    label: "リランカーで捨てる関連度（0〜1、これ未満を捨てる）",
    min: 0,
    max: 1,
    step: 0.01,
    hint: "上げると、文と矛盾する根拠まで捨てて誤りを見逃します。リランカーを使うときだけ効きます。",
  },
] as const;

type NumberField = "llm_timeout_seconds" | (typeof ADVANCED)[number]["name"];

export function SettingsPanel({ onSaved, onOpenGuide }: Props) {
  const [info, setInfo] = useState<SettingsInfo | null>(null);
  // Only what the user changed; everything else is left alone on save
  const [edits, setEdits] = useState<SettingsUpdate>({});
  const [lists, setLists] = useState<Partial<Record<Provider, ModelList | "loading">>>({});
  const listRequest = useRef<Partial<Record<Provider, number>>>({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const [tests, setTests] = useState<
    Partial<Record<ConnectionTarget, "running" | ConnectionTestResult>>
  >({});
  // Raised by every edit, so the answer to an older test is not shown next to new values
  const revision = useRef(0);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const loadModels = useCallback(async (provider: Provider, unsaved: SettingsUpdate = {}) => {
    const current = (listRequest.current[provider] ?? 0) + 1;
    listRequest.current[provider] = current;
    setLists((prev) => ({ ...prev, [provider]: "loading" }));
    const changes = Object.fromEntries(
      ACCESS_FIELDS[provider].filter((f) => f in unsaved).map((f) => [f, unsaved[f]]),
    ) as SettingsUpdate;
    const list = await listModels(provider, changes).catch(
      (e: Error): ModelList => ({ ok: false, models: [], message: e.message }),
    );
    if (listRequest.current[provider] === current) {
      setLists((prev) => ({ ...prev, [provider]: list }));
    }
  }, []);

  /** Ask every service that is set up */
  const loadAllModels = useCallback(
    ({ secrets_set: secrets, values, defaults }: SettingsInfo) => {
      void loadModels("ollama");
      if (secrets.anthropic_api_key) void loadModels("anthropic");
      if (secrets.gemini_api_key) void loadModels("gemini");
      if (secrets.openai_api_key || values.openai_base_url !== defaults.openai_base_url) {
        void loadModels("openai");
      }
    },
    [loadModels],
  );

  useEffect(() => {
    getSettings()
      .then((loaded) => {
        setInfo(loaded);
        loadAllModels(loaded);
      })
      .catch((e: Error) => setMessage({ ok: false, text: e.message }));
  }, [loadAllModels]);

  if (!info) {
    return <p className="p-3 text-sm text-slate-500">{message?.text ?? "設定を読み込み中…"}</p>;
  }

  const form: EditableSettings = { ...info.values, ...edits };
  const clearTests = () => {
    revision.current += 1;
    setTests({});
  };
  const unset = (field: keyof SettingsUpdate) => {
    clearTests();
    setEdits(({ [field]: _, ...rest }) => rest);
  };
  const locked = (field: keyof SettingsUpdate) => info.overridden.includes(field);
  const set = <K extends keyof SettingsUpdate>(field: K, value: SettingsUpdate[K]) => {
    setMessage(null);
    clearTests();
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
      const saved = await updateSettings(edits);
      setInfo(saved);
      setEdits({});
      setMessage({ ok: true, text: "保存しました。新しい設定で検証し直します。" });
      onSaved();
      loadAllModels(saved);
    } catch (err) {
      setMessage({ ok: false, text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const runTest = async (target: ConnectionTarget) => {
    const current = ++revision.current;
    const changes = Object.fromEntries(
      Object.entries(edits).filter(([k]) =>
        TEST_FIELDS[target].includes(k as keyof SettingsUpdate),
      ),
    ) as SettingsUpdate;
    setTests({ [target]: "running" });
    const result = await testConnection(target, changes).catch(
      (e: Error): ConnectionTestResult => ({ ok: false, message: e.message }),
    );
    if (revision.current === current) setTests({ [target]: result });
  };

  const testButton = (target: ConnectionTarget, disabled: boolean, hint: string) => {
    const state = tests[target];
    return (
      <div className="space-y-1">
        <button
          type="button"
          onClick={() => void runTest(target)}
          disabled={disabled || busy || Object.values(tests).includes("running")}
          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs hover:bg-slate-50 disabled:opacity-50"
        >
          {state === "running" ? "試しています…" : "接続を試す"}
        </button>
        <p className="text-xs text-slate-500">{hint}</p>
        {state && state !== "running" && (
          <p role="status" className={`text-xs ${state.ok ? "text-emerald-700" : "text-red-600"}`}>
            {state.ok ? "✓" : "⚠"} {state.message}
          </p>
        )}
      </div>
    );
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
    name: Exclude<keyof EditableSettings, "paperpile_auto_sync" | "nli_check" | NumberField>,
    label: string,
    options: { placeholder?: string; hint?: ReactNode; onBlur?: () => void } = {},
  ) =>
    field(
      name,
      label,
      <input
        type="text"
        value={form[name] ?? ""}
        onChange={(e) => set(name, e.target.value as never)}
        placeholder={options.placeholder}
        onBlur={options.onBlur}
        disabled={locked(name)}
        autoComplete="off"
        spellCheck={false}
        className={INPUT}
      />,
      options.hint,
    );

  const number = (
    name: NumberField,
    label: string,
    range: { min: number; max: number; step: number | "any" },
    hint: ReactNode,
  ) =>
    field(
      name,
      label,
      <input
        type="number"
        {...range}
        required
        value={Number.isNaN(form[name]) ? "" : form[name]}
        onChange={(e) => set(name, e.target.valueAsNumber)}
        disabled={locked(name)}
        className={INPUT}
      />,
      hint,
    );

  const secret = (name: keyof SecretsSet, hint?: ReactNode, onEntered?: () => void) => {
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
              unset(name);
            }}
            placeholder={
              removing
                ? "保存すると削除されます"
                : info.secrets_set[name]
                  ? "設定済み（変更するときだけ入力）"
                  : "未設定"
            }
            onBlur={() => edits[name] && onEntered?.()}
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
              removing ? unset(name) : set(name, "")
            }
            className="text-xs text-slate-500 underline hover:text-red-600"
          >
            {removing ? "削除をやめる" : "保存済みの値を削除"}
          </button>
        )}
      </div>
    );
  };

  const changeProvider = (
    name: "strict_llm_provider" | "light_llm_provider",
    value: Provider,
  ) => {
    set(name, value);
    // A model name of one service means nothing to another
    const model = name === "strict_llm_provider" ? "strict_llm_model" : "light_llm_model";
    if (value === info.values[name]) unset(model);
    else set(model, "");
    const keyField = value === "anthropic" || value === "gemini" ? KEY_FIELD[value] : null;
    if (!lists[value] && (!keyField || info.secrets_set[keyField])) {
      void loadModels(value, edits);
    }
  };

  const modelField = (
    name: "strict_llm_model" | "light_llm_model" | "embedding_model" | "reranker_model",
    label: string,
    options: PickerOption[],
    rest: { emptyLabel: string; placeholder: string; hint?: ReactNode },
  ) =>
    field(
      name,
      label,
      <ModelPicker
        key={options.length ? "list" : "text"}
        value={form[name] ?? ""}
        options={options}
        emptyLabel={rest.emptyLabel}
        placeholder={rest.placeholder}
        disabled={locked(name)}
        className={INPUT}
        onChange={(value) => set(name, value)}
      />,
      rest.hint,
    );

  const modelsOf = (p: Provider) => {
    const list = lists[p];
    return list && list !== "loading" ? list.models : [];
  };

  const llmModel = (name: "strict_llm_model" | "light_llm_model", label: string, empty: string) => {
    const p = form[name === "strict_llm_model" ? "strict_llm_provider" : "light_llm_provider"];
    const list = lists[p];
    const options = modelsOf(p).filter((m) => !m.embedding);
    const keyField = p === "anthropic" || p === "gemini" ? KEY_FIELD[p] : null;
    const needsKey = !!keyField && !info.secrets_set[keyField] && !edits[keyField];
    return (
      <div className="space-y-0.5">
        {modelField(name, label, options, { emptyLabel: empty, placeholder: MODEL_EXAMPLE[p] })}
        <p className="text-xs text-slate-500">
          {needsKey
            ? "APIキーを入れると、使えるモデルを一覧から選べます。"
            : list === undefined
              ? "キーの入力欄から離れると、一覧を取得します。"
              : list === "loading"
                ? "一覧を取得中…"
                : !list.ok
                ? `一覧を取得できません: ${list.message}`
                : options.length === 0
                  ? p === "ollama"
                    ? "判定に使えるモデルが入っていません。ターミナルで ollama pull qwen3:4b-instruct を実行してください。"
                    : "使えるモデルが見つかりませんでした。"
                  : `${options.length} 件から選べます。`}{" "}
          {!needsKey && list !== "loading" && (
            <button type="button" onClick={() => void loadModels(p, edits)} className="underline">
              一覧を更新
            </button>
          )}
        </p>
      </div>
    );
  };

  const provider = (name: "strict_llm_provider" | "light_llm_provider") =>
    field(
      name,
      "使うサービス",
      <select
        value={form[name]}
        onChange={(e) => changeProvider(name, e.target.value as Provider)}
        disabled={locked(name)}
        className={INPUT}
      >
        <option value="ollama">Ollama</option>
        <option value="anthropic">Claude</option>
        <option value="openai">OpenAI 互換 API</option>
        {form[name] === "gemini" && <option value="gemini">Gemini（以前の設定）</option>}
      </select>,
    );

  const usesPaperpileApi =
    edits.paperpile_api_key === undefined ? info.secrets_set.paperpile_api_key : edits.paperpile_api_key !== "";

  const chosen = (p: Provider) => form.strict_llm_provider === p || form.light_llm_provider === p;
  const uses = (p: Provider) =>
    (!!form.strict_llm_model && form.strict_llm_provider === p) ||
    (!!form.light_llm_model && form.light_llm_provider === p);

  return (
    <form onSubmit={onSubmit} className="space-y-4 p-3 text-sm">
      <button
        type="button"
        onClick={onOpenGuide}
        disabled={dirty}
        title={dirty ? "先に、変更を保存するか取り消してください" : undefined}
        className="text-xs text-blue-700 underline disabled:text-slate-400"
      >
        はじめての設定の案内を開く
      </button>
      <Section title="照合に使う LLM">
        {provider("strict_llm_provider")}
        {(chosen("anthropic") || info.secrets_set.anthropic_api_key) && secret("anthropic_api_key", undefined, () => void loadModels("anthropic", edits))}
        {(chosen("gemini") || info.secrets_set.gemini_api_key) && secret("gemini_api_key", undefined, () => void loadModels("gemini", edits))}
        {chosen("openai") &&
          text("openai_base_url", "OpenAI 互換 API の URL", {
            placeholder: info.defaults.openai_base_url,
            hint: <OpenAIUrlHint />,
            onBlur: () => void loadModels("openai", edits),
          })}
        {(chosen("openai") || info.secrets_set.openai_api_key) &&
          secret(
            "openai_api_key",
            "このパソコンで動かすサーバー（LM Studio など）なら、空のままで構いません。",
            () => void loadModels("openai", edits),
          )}
        {llmModel("strict_llm_model", "モデル", "選んでください（選ばないと照合しません）")}
        {uses("anthropic") && <ProviderNote provider="anthropic" />}
        {chosen("gemini") && <ProviderNote provider="gemini" />}
        {uses("openai") && <ProviderNote provider="openai" />}
        {uses("ollama") && <ProviderNote provider="ollama" />}
        {(uses("anthropic") || uses("openai") || uses("gemini")) && <TokenNote />}
        {number(
          "llm_timeout_seconds",
          "1回の照合を待つ上限（秒）",
          { min: 5, max: 3600, step: "any" },
          "「タイムアウトしました」と出るときに延ばします。",
        )}
        {testButton(
          "strict_llm",
          !form.strict_llm_model,
          "保存する前に試せます。決まった例文を1つ判定させるだけで、書いている文章は送りません。",
        )}
        <details>
          <summary className="cursor-pointer text-xs text-slate-600">
            2段階照合（先に軽いモデルで判定する・任意）
          </summary>
          <div className="mt-2 space-y-2">
            <p className="text-xs text-slate-500">
              軽いモデルが「要修正」とした文だけを、上のモデルで確かめます。軽いモデルが見逃した誤りは、下の「二重チェック」を使わなければそのまま残ります。
            </p>
            {provider("light_llm_provider")}
            {llmModel("light_llm_model", "軽いモデル", "使わない")}
            {testButton("light_llm", !form.light_llm_model, "軽いモデルを、同じ例文で試します。")}
          </div>
        </details>
      </Section>

      <Section title="Ollama">
        {text("ollama_base_url", "接続先 URL", {
          hint: "別のマシンを指定すると、文章と根拠がそのマシンに送られます。",
          onBlur: () => "ollama_base_url" in edits && void loadModels("ollama", edits),
        })}
        <p className="text-xs text-slate-600">
          {lists.ollama === undefined || lists.ollama === "loading"
            ? "確認中…"
            : lists.ollama.ok
              ? `接続できました。インストール済み: ${lists.ollama.models.map((m) => m.id).join("、") || "なし"}`
              : "接続できません。Ollama を使う場合は起動してください。"}{" "}
          <button type="button" onClick={() => void loadModels("ollama", edits)} className="underline">
            再確認
          </button>
        </p>
      </Section>

      <Section title="Paperpile">
        {secret("paperpile_api_key", <PaperpileKeyHint />)}
        {testButton("paperpile", !usesPaperpileApi, "文献の件数だけを確かめます。")}
        <details open={!usesPaperpileApi}>
          <summary className="cursor-pointer text-xs text-slate-600">
            APIキーを使わず、Google ドライブのフォルダから読み込む
          </summary>
          <div className="mt-2 space-y-2">
            {usesPaperpileApi && (
              <p className="text-xs text-amber-700">
                APIキーがある間は、下のフォルダと BibTeX は使いません。
              </p>
            )}
            {text("paperpile_dir", "PDF フォルダ", { placeholder: "/Users/…/Paperpile/All Papers" })}
            {text("paperpile_bib", "BibTeX ファイル", { placeholder: "/Users/…/paperpile.bib" })}
            {secret("paperpile_bib_url")}
          </div>
        </details>
        <label className="flex items-center gap-1.5 text-xs text-slate-700">
          <input
            type="checkbox"
            checked={form.paperpile_auto_sync}
            onChange={(e) => set("paperpile_auto_sync", e.target.checked)}
            disabled={locked("paperpile_auto_sync")}
          />
          {usesPaperpileApi
            ? "1日1回、文献の一覧を自動で更新する"
            : "フォルダや BibTeX が変わったら自動で同期する"}
        </label>
        <p className="text-xs text-slate-500">
          {usesPaperpileApi
            ? "保存したあと、「資料」タブの「一覧を更新」で文献の一覧を取り、根拠に使う文献を選んでください。"
            : "自動同期を使わないときは、保存したあと「資料」タブの「今すぐ同期」を押してください。"}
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
        {form.search_provider !== "none" &&
          testButton("search", false, "決まった語句で1回検索します。書いている文章は送りません。")}
        {modelField(
          "embedding_model",
          "埋め込みモデル（Ollama）",
          modelsOf("ollama").filter((m) => m.embedding),
          {
            emptyLabel: "使わない（日本語の文に合う英語論文を見落としやすい）",
            placeholder: "例: qwen3-embedding:0.6b",
            hint: "言い換えた文や、日本語の文から英語の論文も探せるようになります。変えるとベクトルを作り直します。",
          },
        )}
        {modelField("reranker_model", "リランカー", RERANKERS, {
          emptyLabel: "使わない（根拠を絞り込まない）",
          placeholder: "例: jinaai/jina-reranker-v2-base-multilingual",
          hint: "関係のない根拠を捨てます。初めて使うときは、大きなモデル（約1GB）を Hugging Face からダウンロードします。",
        })}
      </Section>

      <Section title="二重チェック">
        <label className="flex items-center gap-1.5 text-xs text-slate-700">
          <input
            type="checkbox"
            checked={form.nli_check}
            onChange={(e) => set("nli_check", e.target.checked)}
            disabled={locked("nli_check")}
          />
          「裏付けあり」の判定を別のモデルで確かめる
        </label>
        <p className="text-xs text-slate-500">
          誤りの見逃しを減らします。根拠と食い違う可能性があれば、厳密な照合のモデルで判定し直すか、「要確認」と表示します。
          手元で動き、文章は外部に送りません。LLM を設定して初めて使うときに、モデル（約340MB）を Hugging Face からダウンロードします。
        </p>
      </Section>

      <details
        open={advancedOpen}
        onToggle={(e) => setAdvancedOpen(e.currentTarget.open)}
        // The browser cannot point at a wrong value inside a closed section
        onInvalidCapture={() => {
          setAdvancedOpen(true);
          setMessage({ ok: false, text: "「詳細設定」に正しくない値があります。" });
        }}
        className="rounded-lg border border-slate-200 bg-white p-3"
      >
        <summary className="cursor-pointer font-medium text-slate-800">詳細設定</summary>
        <div className="mt-2 space-y-2">
          <p className="text-xs text-slate-500">ふだんは初期値のままで使えます。</p>
          {ADVANCED.map(({ name, label, min, max, step, hint }) => (
            <div key={name}>
              {number(name, label, { min, max, step }, hint)}
              {form[name] !== info.defaults[name] && !locked(name) && (
                <button
                  type="button"
                  onClick={() => set(name, info.defaults[name])}
                  className="text-xs text-slate-500 underline"
                >
                  初期値（{info.defaults[name]}）に戻す
                </button>
              )}
            </div>
          ))}
        </div>
      </details>

      <p className="text-xs text-slate-400">
        Tadasu は無保証の自由ソフトウェアです（AGPL-3.0 以降）。
        <a href="https://github.com/takuizum/Tadasu" target="_blank" rel="noreferrer" className="underline">
          ソースコードとライセンス
        </a>
        {" / "}
        <a href="/licenses.txt" target="_blank" rel="noreferrer" className="underline">
          同梱している部品
        </a>
      </p>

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
                clearTests();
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
