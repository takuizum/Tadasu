import { useEffect, useRef, useState } from "react";
import { getDiagnostics, getSettings } from "../lib/api";
import type { SettingsInfo, SystemDiagnostics } from "../types/factcheck";
import { LlmStep } from "./setup/LlmStep";
import { PapersStep } from "./setup/PapersStep";
import { PRIMARY, SECONDARY } from "./setup/parts";
import { SearchStep } from "./setup/SearchStep";

const STEPS = ["判定する AI", "検索用のモデル", "資料", "完了"];

interface Props {
  doc: string;
  /** Settings or sources changed: check the document again */
  onChanged(): void;
  onClose(): void;
}

/** First-run guide. Every step saves by itself, so it can be left at any point. */
export function SetupGuide({ doc, onChanged, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState(0);
  const [info, setInfo] = useState<SettingsInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialog.current?.showModal(); // keeps the focus inside, Esc closes
    getSettings()
      .then(setInfo)
      .catch((e: Error) => setError(e.message));
  }, []);

  const last = step === STEPS.length - 1;
  const llmReady = !!info?.values.strict_llm_model;

  return (
    <dialog
      ref={dialog}
      // React also reports the closing of a dialog opened from inside this one
      onClose={(e) => e.target === e.currentTarget && onClose()}
      aria-labelledby="setup-title"
      className="m-auto flex max-h-[90vh] w-[min(36rem,92vw)] flex-col rounded-xl bg-white p-0 text-sm shadow-xl backdrop:bg-slate-900/40"
    >
      <header className="border-b border-slate-200 px-5 py-3">
        <h1 id="setup-title" className="text-base font-semibold text-slate-900">
          Tadasu をはじめる
        </h1>
        <ol className="mt-2 flex gap-1 text-xs">
          {STEPS.map((name, i) => (
            <li
              key={name}
              aria-current={i === step ? "step" : undefined}
              className={`flex-1 border-t-2 pt-1 ${
                i === step
                  ? "border-blue-600 font-medium text-blue-700"
                  : i < step
                    ? "border-blue-300 text-slate-600"
                    : "border-slate-200 text-slate-400"
              }`}
            >
              {i + 1}. {name}
            </li>
          ))}
        </ol>
      </header>
      <div className="min-h-0 flex-1 overflow-auto px-5 py-4">
        {error ? (
          <p role="alert" className="text-red-600">
            ⚠ {error}
          </p>
        ) : !info ? (
          <p className="text-slate-500">読み込み中…</p>
        ) : step === 0 ? (
          <LlmStep
            info={info}
            onSaved={(next) => {
              setInfo(next);
              setStep(1);
              onChanged();
            }}
          />
        ) : step === 1 ? (
          <SearchStep info={info} />
        ) : step === 2 ? (
          <PapersStep doc={doc} info={info} onSaved={setInfo} onChanged={onChanged} />
        ) : (
          <Summary />
        )}
      </div>
      <footer className="flex items-center gap-2 border-t border-slate-200 px-5 py-3">
        {!last && (
          <button
            type="button"
            onClick={() => dialog.current?.close()}
            className="mr-auto text-xs text-slate-500 underline"
          >
            あとで設定する
          </button>
        )}
        {step > 0 && (
          <button
            type="button"
            onClick={() => setStep(step - 1)}
            className={`${SECONDARY} ${last ? "mr-auto" : ""}`}
          >
            戻る
          </button>
        )}
        {last ? (
          <button type="button" onClick={() => dialog.current?.close()} className={PRIMARY}>
            書きはじめる
          </button>
        ) : (
          // The first step goes on by saving; this is for leaving it as it is
          <button
            type="button"
            onClick={() => setStep(step + 1)}
            className={step === 0 ? SECONDARY : PRIMARY}
          >
            {step === 0 && !llmReady ? "選ばずに次へ" : "次へ"}
          </button>
        )}
      </footer>
    </dialog>
  );
}

function Summary() {
  const [state, setState] = useState<SystemDiagnostics | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    getDiagnostics()
      .then(setState)
      .catch((e: Error) => setError(e.message));
  }, []);
  if (error) return <p className="text-red-600">⚠ {error}</p>;
  if (!state) return <p className="text-slate-500">確認しています…</p>;
  // The download of the checking model is expected here, not a problem
  const open = state.issues.filter((i) => i.code !== "nli_downloading");
  return (
    <div className="space-y-3">
      {open.length === 0 ? (
        <p className="font-medium text-emerald-700">✓ 準備ができました。</p>
      ) : (
        <>
          <p className="font-medium text-slate-800">まだ済んでいないことがあります。あとからでも設定できます。</p>
          <ul className="space-y-1.5">
            {open.map((i) => (
              <li key={i.code + i.message} className="rounded bg-amber-50 p-2 text-xs text-amber-900">
                ⚠ {i.message}
              </li>
            ))}
          </ul>
        </>
      )}
      <ul className="list-disc space-y-1 pl-5 text-slate-600">
        <li>左側に文章を書くか、「開く」でファイルを読み込みます。入力が止まると自動で確かめます。</li>
        <li>根拠と合わない可能性のある文に色が付きます。マウスを乗せると理由と根拠が出ます。</li>
        <li>色が付かない文も、正しいとは限りません。大事な主張は根拠を自分で確かめてください。</li>
        {state.issues.some((i) => i.code === "nli_downloading") && (
          <li>二重チェック用のモデル（約340MB）を裏で取得しています。終わるまで数分かかります。</li>
        )}
      </ul>
      <p className="text-xs text-slate-500">この案内は「設定」タブの一番上からもう一度開けます。</p>
    </div>
  );
}
