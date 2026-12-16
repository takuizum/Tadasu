import { useCallback, useEffect, useRef, useState } from "react";
import { listModels, testConnection, updateSettings } from "../../lib/api";
import { isInstalled, pickModel, RECOMMENDED_OLLAMA } from "../../lib/setup";
import type { LLMProvider, ModelList, SettingsInfo, SettingsUpdate } from "../../types/factcheck";
import { ModelPicker } from "../ModelPicker";
import { ProviderNote } from "../ProviderNote";
import { OllamaMissing } from "./OllamaMissing";
import { OllamaPull } from "./OllamaPull";
import { INPUT, LINK, PRIMARY } from "./parts";

const CHOICES: { id: LLMProvider; name: string; description: string }[] = [
  {
    id: "ollama",
    name: "Ollama（このパソコンで動かす）",
    description: "無料。原稿を外に送りません。未発表の原稿に向きますが、判定は Claude などより遅めです。",
  },
  {
    id: "gemini",
    name: "Gemini（Google）",
    description: "Google のアカウントで APIキーを作ります。無料枠は、公開してよい文章だけに使ってください。",
  },
  {
    id: "anthropic",
    name: "Claude（Anthropic）",
    description: "有料です。APIキーを作り、支払いを設定して使います。",
  },
];

const KEYS = {
  anthropic: {
    field: "anthropic_api_key",
    name: "Anthropic",
    url: "https://platform.claude.com/settings/keys",
  },
  gemini: { field: "gemini_api_key", name: "Gemini", url: "https://aistudio.google.com/apikey" },
} as const;

const KEY_DELAY_MS = 800;

interface Props {
  info: SettingsInfo;
  onSaved(info: SettingsInfo): void;
}

export function LlmStep({ info, onSaved }: Props) {
  const saved = info.values;
  const [provider, setProvider] = useState<LLMProvider | null>(
    saved.strict_llm_model ? saved.strict_llm_provider : null,
  );
  const [key, setKey] = useState("");
  const [model, setModel] = useState(saved.strict_llm_model ?? "");
  const [list, setList] = useState<ModelList | "loading" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);

  const service = provider && provider !== "ollama" ? KEYS[provider] : null;
  const hasKey = service ? key !== "" || info.secrets_set[service.field] : true;

  const load = useCallback(
    async (p: LLMProvider, newKey: string) => {
      const current = ++request.current;
      setList("loading");
      const changes: SettingsUpdate =
        p !== "ollama" && newKey ? { [KEYS[p].field]: newKey } : {};
      const result = await listModels(p, changes).catch(
        (e: Error): ModelList => ({ ok: false, models: [], message: e.message }),
      );
      if (request.current !== current) return;
      setList(result);
      const before = saved.strict_llm_provider === p ? (saved.strict_llm_model ?? "") : "";
      if (result.ok) setModel((m) => pickModel(p, result.models, m || before));
    },
    [saved.strict_llm_provider, saved.strict_llm_model],
  );

  // Ask for the models once the key is complete: pasted, or typing has paused
  useEffect(() => {
    if (!provider || !hasKey) return;
    const timer = setTimeout(() => void load(provider, key), key ? KEY_DELAY_MS : 0);
    return () => clearTimeout(timer);
  }, [provider, key, hasKey, load]);

  const choose = (p: LLMProvider) => {
    request.current += 1; // an answer about the other service is no longer wanted
    setProvider(p);
    setKey("");
    setModel("");
    setList(null);
    setError(null);
  };

  const save = async () => {
    if (!provider) return;
    setBusy(true);
    setError(null);
    try {
      const changes: SettingsUpdate = {
        strict_llm_provider: provider,
        strict_llm_model: model,
        ...(service && key ? { [service.field]: key } : {}),
      };
      const test = await testConnection("strict_llm", changes);
      if (test.ok) onSaved(await updateSettings(changes));
      else setError(test.message);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const loaded = list !== "loading" ? list : null;
  const options = loaded?.ok ? loaded.models.filter((m) => !m.embedding) : [];
  const ollama = provider === "ollama";

  return (
    <div className="space-y-3">
      <p className="text-slate-600">
        文が正しいかを判定する AI（LLM）を選びます。あとから「設定」タブで変えられます。
      </p>
      <fieldset className="space-y-2" disabled={busy}>
        <legend className="sr-only">使うサービス</legend>
        {CHOICES.map((c) => (
          <label
            key={c.id}
            className={`flex cursor-pointer gap-2 rounded-lg border p-2.5 ${
              provider === c.id ? "border-blue-500 bg-blue-50" : "border-slate-200 hover:bg-slate-50"
            }`}
          >
            <input
              type="radio"
              name="setup-provider"
              checked={provider === c.id}
              onChange={() => choose(c.id)}
              className="mt-1"
            />
            <span>
              <span className="block font-medium text-slate-800">{c.name}</span>
              <span className="block text-xs text-slate-600">{c.description}</span>
            </span>
          </label>
        ))}
      </fieldset>

      {provider && <ProviderNote provider={provider} />}

      {service && (
        <label className="block space-y-0.5">
          <span className="text-xs font-medium text-slate-700">{service.name} の APIキー</span>
          <input
            type="password"
            value={key}
            onChange={(e) => {
              setKey(e.target.value.trim());
              setError(null);
            }}
            disabled={busy}
            placeholder={info.secrets_set[service.field] ? "設定済み（変更するときだけ入力）" : "貼り付けてください"}
            autoComplete="new-password"
            className={INPUT}
          />
          <span className="block text-xs text-slate-500">
            <a href={service.url} target="_blank" rel="noreferrer" className={LINK}>
              {service.name} のサイトでキーを作る
            </a>
            。キーはこのパソコンの中にだけ保存します。
          </span>
        </label>
      )}

      {list === "loading" && <p className="text-xs text-slate-500">使えるモデルを調べています…</p>}
      {loaded && !loaded.ok && ollama && <OllamaMissing onRetry={() => void load("ollama", "")} />}
      {loaded && !loaded.ok && !ollama && (
        <p role="alert" className="text-xs text-red-600">
          ⚠ {loaded.message}
        </p>
      )}
      {loaded?.ok && ollama && !isInstalled(RECOMMENDED_OLLAMA, loaded.models) && (
        <div className="space-y-1">
          <p className="text-xs text-slate-600">
            {options.length ? "迷ったら、次の小さなモデルがおすすめです。" : "判定に使うモデルを取得してください。"}
          </p>
          <OllamaPull
            model={RECOMMENDED_OLLAMA}
            size="約2.5GB"
            onDone={() => void load("ollama", "")}
          />
        </div>
      )}
      {options.length > 0 && (
        <label className="block space-y-0.5">
          <span className="text-xs font-medium text-slate-700">モデル</span>
          <ModelPicker
            value={model}
            options={options}
            emptyLabel="選んでください"
            placeholder=""
            disabled={busy}
            className={INPUT}
            onChange={(m) => {
              setModel(m);
              setError(null);
            }}
          />
        </label>
      )}

      {provider && (
        <div className="space-y-1">
          <button
            type="button"
            onClick={() => void save()}
            disabled={busy || !model || !hasKey || list === "loading"}
            className={PRIMARY}
          >
            {busy ? "試しています…" : "接続を試して保存"}
          </button>
          <p className="text-xs text-slate-500">
            決まった例文を1つ判定させて確かめます。書いている文章は送りません。
            {ollama && "初回はモデルの読み込みに時間がかかることがあります。"}
          </p>
          {error && (
            <p role="alert" className="text-xs text-red-600">
              ⚠ {error}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
