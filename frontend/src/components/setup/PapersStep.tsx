import { type FormEvent, useState } from "react";
import { findPaperpileFolders, syncPaperpile, updateSettings } from "../../lib/api";
import type { SettingsInfo, SettingsUpdate } from "../../types/factcheck";
import { SourcesPanel } from "../SourcesPanel";
import { PaperpileConnect } from "./PaperpileConnect";
import { INPUT, SECONDARY } from "./parts";

interface Props {
  doc: string;
  info: SettingsInfo;
  onSaved(info: SettingsInfo): void;
  onChanged(): void;
}

export function PapersStep({ doc, info, onSaved, onChanged }: Props) {
  const [folder, setFolder] = useState(info.values.paperpile_dir ?? "");
  const [bibUrl, setBibUrl] = useState("");
  const [found, setFound] = useState<string[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const search = async () => {
    setMessage(null);
    try {
      const folders = await findPaperpileFolders();
      setFound(folders);
      if (folders.length === 1) setFolder(folders[0]);
    } catch (e) {
      setMessage({ ok: false, text: (e as Error).message });
    }
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setMessage(null);
    setBusy("論文を読み込んでいます…（多いと数分かかります）");
    try {
      const changes: SettingsUpdate = { paperpile_dir: folder.trim() };
      if (bibUrl.trim()) changes.paperpile_bib_url = bibUrl.trim();
      onSaved(await updateSettings(changes));
      const status = await syncPaperpile();
      setMessage({ ok: true, text: `論文 ${status.total_papers} 本を使えます。` });
      onChanged();
    } catch (err) {
      setMessage({ ok: false, text: (err as Error).message });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-3">
      <p className="text-slate-600">
        文の裏付けになる資料を登録します。1つもないと、どの文も「資料なし」になります。論文のファイルはこのパソコンから出しません（Claude か Gemini を選んだ場合は、根拠に使う部分だけを送ります）。
      </p>
      <details className="rounded-lg border border-slate-200 p-3" open>
        <summary className="cursor-pointer font-medium text-slate-800">
          Paperpile を使っている場合
        </summary>
        <PaperpileConnect doc={doc} info={info} onSaved={onSaved} onChanged={onChanged} />
        {!info.secrets_set.paperpile_api_key && (
          <details className="mt-3" open={!!info.values.paperpile_dir}>
            <summary className="cursor-pointer text-xs text-slate-600">
              APIキーを使わず、Google ドライブのフォルダから読み込む
            </summary>
            <form onSubmit={onSubmit} className="mt-2 space-y-2">
              <label className="block space-y-0.5">
                <span className="text-xs font-medium text-slate-700">PDF フォルダ（Google ドライブの中）</span>
                <input
                  type="text"
                  value={folder}
                  onChange={(e) => setFolder(e.target.value)}
                  placeholder="/Users/…/Paperpile"
                  disabled={busy !== null}
                  spellCheck={false}
                  className={INPUT}
                />
              </label>
              <button type="button" onClick={() => void search()} disabled={busy !== null} className={SECONDARY}>
                フォルダを自動で探す
              </button>
              {found?.length === 0 && (
                <p className="text-xs text-slate-600">
                  見つかりませんでした。パソコン版の Google ドライブが動いているか確かめるか、Finder
                  でフォルダを選び、⌥⌘C でコピーした場所を貼り付けてください。
                </p>
              )}
              {found && found.length > 1 && (
                <ul className="space-y-1 text-xs">
                  {found.map((f) => (
                    <li key={f}>
                      <label className="flex gap-1.5 break-all">
                        <input type="radio" checked={folder === f} onChange={() => setFolder(f)} />
                        {f}
                      </label>
                    </li>
                  ))}
                </ul>
              )}
              <label className="block space-y-0.5">
                <span className="text-xs font-medium text-slate-700">
                  自動更新 BibTeX の URL（任意・引用キーを使う場合）
                </span>
                <input
                  type="password"
                  value={bibUrl}
                  onChange={(e) => setBibUrl(e.target.value)}
                  placeholder={info.secrets_set.paperpile_bib_url ? "設定済み（変更するときだけ入力）" : "https://…"}
                  disabled={busy !== null}
                  autoComplete="off"
                  className={INPUT}
                />
              </label>
              <button
                type="submit"
                disabled={busy !== null || (!folder.trim() && !bibUrl.trim())}
                className={SECONDARY}
              >
                保存して論文を読み込む
              </button>
              {busy && <p className="text-xs text-slate-500">⏳ {busy}</p>}
              {message && (
                <p role="status" className={`text-xs ${message.ok ? "text-emerald-700" : "text-red-600"}`}>
                  {message.ok ? "✓" : "⚠"} {message.text}
                </p>
              )}
            </form>
          </details>
        )}
      </details>
      <div className="rounded-lg border border-slate-200">
        <p className="px-3 pt-3 font-medium text-slate-800">PDF や Webページを追加する</p>
        <SourcesPanel hidePaperpile onChanged={onChanged} />
      </div>
    </div>
  );
}
