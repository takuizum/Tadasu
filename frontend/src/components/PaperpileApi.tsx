import type { PaperpileProgress } from "../types/factcheck";

export const PAPERPILE_KEY_URL = "https://paperpile.com/settings/my-account";

export function PaperpileKeyHint() {
  return (
    <>
      <a href={PAPERPILE_KEY_URL} target="_blank" rel="noreferrer" className="text-blue-700 underline">
        Paperpile の設定画面
      </a>
      で作れます。読み取り専用（read）で十分です。API は限定ベータなので、キーを作れない場合は
      support@paperpile.com に利用を申し込んでください。
    </>
  );
}

export function SyncProgress({ progress }: { progress: PaperpileProgress }) {
  if (!progress.total) {
    return (
      <p className="text-xs text-slate-600">
        ⏳ {progress.listing ? "文献の一覧を取得中…" : "確認中…"}
      </p>
    );
  }
  return (
    <div className="space-y-1 text-xs text-slate-600">
      <progress
        value={progress.done}
        max={progress.total}
        aria-label="Paperpile からの取得"
        className="w-full accent-blue-600"
      />
      <p>
        ⏳ {progress.listing ? "文献の一覧を取得中" : "PDF を読み込み中"}: {progress.done} /{" "}
        {progress.total}
        {!progress.listing && "。ほかの作業をしていて構いません。途中で終了しても、次の起動で続きから読み込みます。"}
      </p>
    </div>
  );
}
