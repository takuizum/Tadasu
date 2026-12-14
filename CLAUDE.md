# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

ドキュメント・コメント・UI文言は基本的に日本語で書く（コード中の識別子・docstringは英語可）。

## プロジェクト概要
執筆中の文章（Markdown / LaTeX / プレーンテキスト）をリアルタイムにファクトチェックし、「真偽・裏付けステータス」と「書き直し推奨度」を可視化するローカル完結型Webアプリ。
Paperpileで管理しているローカル論文PDF（Google Drive同期フォルダ等）、ユーザーが画面から追加したWebページ・PDF、Web/学術検索API（Tavily / Semantic Scholar）を根拠ソースとして照合する。

**現状:** 主張抽出はヒューリスティック（文分割＋Markdown/LaTeX構造行フィルタ）。`verifier.py` は `STRICT_LLM_MODEL`（および任意の一次判定 `LIGHT_LLM_MODEL` による2段階カスケード）設定時に LLM で照合し、結果を `verification_cache` テーブルに主張×根拠単位で永続キャッシュする。ベクトル検索は `EMBEDDING_PROVIDER`（`ollama` / `fastembed`）設定時に `sqlite-vec` と FTS5 を RRF で統合するハイブリッド検索として動作する。

## コマンド

Backend（`backend/` で実行、uv が Python 3.12 を `.python-version` で固定）:
```bash
uv sync                                                # 依存インストール
uv run uvicorn app.main:app --reload --port 8000       # 開発サーバ
uv run pytest                                          # 全テスト
uv run pytest tests/test_api.py::test_job_is_consumed_once   # 単一テスト
uv run ruff check . && uv run ruff format .            # Lint / 整形
uv run python -m app.services.indexer [PDF_DIR] [--bib paperpile.bib]   # 論文PDFのインデックス作成
```

Frontend（`frontend/` で実行）:
```bash
npm install
npm run dev          # http://localhost:5173（/api は :8000 にプロキシ）
npm test             # vitest
npx vitest run src/lib/segments.test.ts   # 単一テストファイル
npm run typecheck    # tsc（Lint はこれのみ。ESLint 未導入）
npm run build
```

`.claude/launch.json` に `backend` / `frontend` の起動設定がある。設定は `.env.example` を参照（`backend/.env` かリポジトリ直下 `.env` を読む）。

## アーキテクチャ（1回の検証の流れ）

1. **段落分割とハッシュ**（`frontend/src/lib/segments.ts`）: 空行区切りで段落化し SHA-256 を計算。キャッシュ単位は段落。
2. **デバウンスと差分送信**（`hooks/useFactCheck.ts` + `lib/resultCache.ts`）: 入力停止 2.5 秒、文末記号の入力時は 0.6 秒で発火。`done` まで受信し終えた段落ハッシュだけを「完了」とみなし、それ以外を送る。新しい検証が始まると前のストリームを閉じ、未完了段落の途中結果は捨てて再送する。
3. **2段階のSSE**（`backend/app/main.py`）: EventSource は GET しかできないため `POST /api/check` → `job_id`、`GET /api/check/{job_id}/stream` で `result`* → `done`（または `error`）を受信。ジョブは最初の GET で消費されるため、フロントは EventSource の自動再接続を許さず `error` で必ず閉じる。パイプラインはストリーム内で実行されるので、接続を閉じれば処理もキャンセルされる。
4. **パイプライン**（`services/pipeline.py`）: `claim_extractor` → `retriever` → `verifier` を主張ごとに並列実行（`MAX_CONCURRENT_CLAIMS`）し、完了順に返す。
5. **根拠検索**（`services/retriever.py` + `services/embedder.py`）: ローカル（`sqlite_store`、同期なので `asyncio.to_thread`）と Web 検索を並列実行。`EMBEDDING_PROVIDER` 設定時は FTS5 と `sqlite-vec` を RRF（Reciprocal Rank Fusion）で統合する。主張に引用キー（`[@key]` / `\cite{key}`）があればその論文を優先検索し、日英ギャップ等でヒットがない場合は BibTeX Abstract・冒頭チャンクにフォールバックする。
6. **配置・表示・引用補完**: 結果の位置は「段落ハッシュ＋段落内オフセット」。フロントは現在の段落一覧から絶対位置を再計算する（`ResultCache.place`）。`EditorPane` は `[@`・`@`・`\cite{` 入力時に `/api/papers/citations` の書誌候補からインメモリ補完を提供する（`lib/citations.ts`）。根拠カードのローカルPDFは `/api/papers/{id}/pdf#page=N` で該当ページを直接開ける。

7. **LLM照合**（`services/verifier.py` + `services/llm.py`）: 主張・段落の文脈・番号付き根拠を渡し、`VerdictOutput` を構造化出力で受け取る。Anthropic は強制ツール呼び出し（`tool_choice`）＋ `tools`/`system` への Prompt Caching（`cache_control`）、Ollama は `/api/chat` の `format` に JSON Schema を渡す。`LIGHT_LLM_MODEL` と `STRICT_LLM_MODEL` を両方設定すると、一次判定で `partially_supported`/`contradicted`（または推奨度2以上）になった主張だけを上位モデルへエスカレーションし、SSE で段階的に上書き配信する。成功した判定は SQLite `verification_cache` に保存する。修正案は `clean_suggestion` で後処理する（元の文にない引用キーの除去、「旧 → 新」形式の破棄）。

**ユーザー追加資料**（`routes_sources.py` + `services/sources.py`）: 「資料」タブから URL 追加・PDF アップロード・削除ができる。どれも Paperpile の論文と同じ `papers` テーブルに入り、`kind` 列で区別する（`paperpile` / `pdf` / `web`）。Web ページは trafilatura で本文だけ抽出し（文字コードは自動判定させるため bytes のまま渡す）、ページ番号のない資料のチャンクは `page=0`。アップロード PDF は内容の SHA-256 をファイル名にして `SOURCES_DIR` に保存するので、同じファイルの再アップロードは同じ行を更新する。資料が変わるとフロントは `recheckAll` でキャッシュを捨てて全文を再検証する。API から削除できるのは `pdf` / `web` だけで、Paperpile の論文はインデクサが管理する。

`indexer.py`（および `routes_papers.py` の `/api/papers/sync`・`PAPERPILE_AUTO_SYNC` 監視タスク）は、PDFをページ単位で約1200字チャンクに分割して格納する。Paperpile の BibTeX（ローカル `.bib` または `PAPERPILE_BIB_URL`、`bibtex.py` で LaTeX 記法をデコードして読む）があれば `paper_matcher.py` で各PDFを引用キー・DOI/URL・Abstract に対応付ける。ローカルPDFが未取得でも BibTeX に `abstract` があれば `bib:{key}` として索引化し、削除・移動された古い行は自動削除する。`EMBEDDING_PROVIDER` 設定時は未埋め込みの既存チャンクも差分バックフィルする。

### 守るべき不変条件
- **型の同期**: `backend/app/schemas.py`（Pydantic）と `frontend/src/types/factcheck.ts` は同一スキーマ。片方を変えたら必ずもう片方も更新する。LLM の構造化出力スキーマもこの Pydantic モデルから生成する（`verifier.VerdictOutput`）。
- **全文検索は trigram トークナイザ**: 日本語に単語境界がないため。クエリは `build_fts_query` で 3 文字以上の引用符付き部分文字列の OR に変換する（長いトークンは 4 文字ずつ分割）。FTS5 に生テキストを直接渡さない。
- **SQLite 接続は共有・ロック必須**: API（イベントループ）と検索（`asyncio.to_thread` のワーカー）が同じ接続を使うため、`SqliteStore` の公開メソッドはすべて `@_locked` を付ける。スキーマ変更は `_init_schema` に既存DB向けの `ALTER TABLE` も書く。
- **チャンクIDの共有**: `chunks.id` = `chunks_fts.rowid` = `chunks_vec.rowid`。論文の再インデックス時は `upsert_paper` が3テーブルから古いチャンクを削除する。
- **LLM 出力スキーマはフラットに、全フィールド必須に**: `VerdictOutput` は `$defs` を生まないよう Enum ではなく `Literal` を使い、デフォルト値を持たせない。小型モデル（qwen3:4b で確認）は任意フィールドを黙って省略し、修正案が一切返らなくなる。
- **LLM が勝手な引用を足す前提で扱う**: 小型モデルは `[@1]` `[@key]` のような存在しない引用を付けがち。修正案をエディタに適用する前に必ず `clean_suggestion` を通す。
- **テストは実 LLM を呼ばない**: `conftest.py` で `STRICT_LLM_MODEL=""` にしている。verifier のテストは `FakeLLM` を、クライアントのテストは `MockTransport` を使う（Anthropic SDK は `httpx` ではなく `httpx2` を使うので、そちらの `MockTransport` が必要）。FakeLLM に渡す辞書が `VerdictOutput` の検証に落ちると例外経路に入り、別の理由でテストが通ってしまうため、`status` も併せて確認する。
- **曖昧なら対応付けない**: `PaperLibrary.match` は候補が一意に決まらなければ `None` を返す。誤った引用キーが付くと、verifier が別の論文を「著者が引用した文献」として信頼してしまうため、取りこぼしより誤対応のほうが害が大きい。
- **プロバイダ切替は `config.py` 経由**: 検索プロバイダ・LLM・APIキーは `Settings` から読む。サービス層にハードコードしない。
- **ローカル完結**: 論文本文とインデックスはローカル SQLite のみ。外部に出るのは検索クエリと LLM 呼び出しだけ。

## 技術スタック
- Frontend: React 19 + Vite + TypeScript、CodeMirror 6、Tailwind CSS v4（`@tailwindcss/vite`）、vitest
- Backend: Python 3.11+ / FastAPI / Uvicorn、PyMuPDF、SQLite（FTS5 + sqlite-vec）、httpx、pydantic-settings、pytest、ruff
- LLM: 厳密な照合・修正案生成は Anthropic（`anthropic` SDK）または Ollama。主張抽出用の軽量 LLM は未接続。いずれも構造化出力を使う。
