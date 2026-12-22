# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

ドキュメント・コメント・UI文言は基本的に日本語で書く（コード中の識別子・docstringは英語可）。

## プロジェクト概要
執筆中の文章（Markdown / LaTeX / プレーンテキスト）をリアルタイムにファクトチェックし、「真偽・裏付けステータス」と「書き直し推奨度」を可視化するローカル完結型Webアプリ。
Paperpileで管理しているローカル論文PDF（Google Drive同期フォルダ等）、ユーザーが画面から追加したWebページ・PDF、Web/学術検索API（Tavily / Semantic Scholar）を根拠ソースとして照合する。

**現状:** 主張抽出はルールだけで行う（文分割＋表・数式・コード・疑問文などの除外。LLM は使わない）。`verifier.py` は `STRICT_LLM_MODEL`（と任意の `LIGHT_LLM_MODEL`）設定時に LLM で照合し、どちらも未設定なら `unverified` を返す。ベクトル検索は既定で有効（`EMBEDDING_MODEL`、Ollama。空なら無効）、根拠の絞り込みは `RERANKER_MODEL` 設定時のみ有効。「裏付けあり」の二重チェック（`NLI_CHECK`）は既定で有効。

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

利用者向けの起動はリポジトリ直下の `./tadasu`（= `backend/` で `uv run tadasu`、`app/cli.py`）。画面のソースが `frontend/dist` より新しければビルドし、FastAPI が `frontend/dist` を `/` に配信するので1プロセス・1ポートで動く（`main.FRONTEND_DIST`、API より後にマウント）。起動済みの本体のプログラムが今と違えば（`/api/health` の `code`）、CLI は開かずに終了を促す。

配布用は `./scripts/build_release.sh`（`release/` に wheel・`constraints.txt`・`install.sh` を作る。公開はしない）、確認は `./scripts/smoke_test.sh`。公開は `v*` タグの push で `.github/workflows/release.yml` が行う。`install.sh` は最後に `tadasu --install-app`（`app/mac_app.py`）で `~/Applications/Tadasu.app` を作る。これは手元で osacompile する AppleScript のアプレットなので公証は要らない。アプレットが終わるとサーバーも止まる（見張りのシェルが止めるので、Apple Event も自動化の許可も要らない）。保存先は `app/paths.py` の `home_dir()` が決める: リポジトリから動かすと `backend/`、インストール版は `~/Library/Application Support/Tadasu`、`TADASU_HOME` があればそこ（このときリポジトリ直下の `.env` は読み書きしない）。CLI がそこへ `chdir` するので、`.env` と `data/` は相対パスのまま書く。リポジトリ内のファイル（`frontend/`、`eval/` など）に実行時に頼ると、インストール版で壊れる（あるかどうかは `IS_CHECKOUT`）。`tadasu --import-from` は `app/importer.py`。

`.claude/launch.json` に `backend` / `frontend` の起動設定がある。設定は `.env.example` を参照（`backend/.env` かリポジトリ直下 `.env` を読む）。

## アーキテクチャ（1回の検証の流れ）

1. **段落分割とハッシュ**（`frontend/src/lib/segments.ts`）: 空行区切りで段落化し SHA-256 を計算。キャッシュ単位は段落。
2. **デバウンスと差分送信**（`hooks/useFactCheck.ts` + `lib/resultCache.ts`）: 入力停止 2.5 秒、文末記号の入力時は 0.6 秒で発火。`done` まで受信し終えた段落ハッシュだけを「完了」とみなし、それ以外を送る。新しい検証が始まると前のストリームを閉じ、未完了段落の途中結果は捨てて再送する。
3. **2段階のSSE**（`backend/app/main.py`）: EventSource は GET しかできないため `POST /api/check` → `job_id`、`GET /api/check/{job_id}/stream` で `progress`（済んだ主張の数／全体。最初に 0 件）と `result`* → `done`（または `error`）を受信。画面は左下に「検証中… 3 / 8 文」と出す。ジョブは最初の GET で消費されるため、フロントは EventSource の自動再接続を許さず `error` で必ず閉じる。パイプラインはストリーム内で実行されるので、接続を閉じれば処理もキャンセルされる。
4. **パイプライン**（`services/pipeline.py`）: `claim_extractor` → `retriever` → `verifier` を主張ごとに並列実行（`MAX_CONCURRENT_CLAIMS`）し、完了順に返す。主張の直前の1文（`previous_sentence`）を検索と照合の両方に渡す。
5. **根拠検索**（`services/retriever.py`）: ローカル（`sqlite_store`、同期なので `asyncio.to_thread`）と Web 検索を並列実行。ローカルは全文検索（FTS5）とベクトル検索（sqlite-vec、コサイン）を RRF（`fuse`）で統合する。ベクトル側は `VECTOR_MIN_SIMILARITY`（既定 0.4）未満を捨てる（捨てないと常に何かしら返り、無関係な根拠で毎回 LLM を呼ぶことになる）。0.4 は qwen3-embedding:0.6b＋クエリ指示文で、約700字の区画を使って実測した値（関連ペア 0.49〜0.73）。区画が長いほど類似度は下がるので、0.5 以上にすると関連する根拠を落とす。ベクトル検索は「主張だけ」と「直前の文＋主張」の両方で行い、どちらの順位も RRF に入れる（「この薬は…」のような文のため。つないだ文だけで検索すると、話題が変わる箇所で根拠を取りこぼす）。全文検索と Web 検索は主張だけで行う。根拠が1件もないときに限り、`VECTOR_MIN_SIMILARITY` より 0.1 低い結果まで使う（`_search_relaxed`）。クエリの埋め込みに失敗したら全文検索だけで続ける。LLM には区画全体（最大1200字）を渡す。主張に引用キー（`[@key]` / `\cite{key}`、数字を含む `@key`）があれば、その論文だけを検索し、ほかの資料・Web・`_search_relaxed` は使わない。1件もヒットしなければ（日本語の文から英語の論文を引用した場合など）、その論文の Abstract・冒頭の区画を根拠にする（`get_fallback_chunks`）。引用論文内のベクトル検索は、KNN の上位から漏れないよう対象論文の区画を全件比較する。片方が失敗しても他方の結果は返す。最後に、リランカー（`services/reranker.py`）を設定していれば全根拠を採点し、`RERANKER_MIN_SCORE` 未満を捨てる（引用した論文は、論文ごとに最も関連する1件を必ず残す）。全部捨てられると verifier は LLM を呼ばずに `unverified` を返す。リランカーの失敗時は絞り込まずに続ける。
6. **配置と表示**: 結果の位置は「段落ハッシュ＋段落内オフセット」。フロントは現在の段落一覧から絶対位置を再計算する（`ResultCache.place`）。`EditorPane` は結果の計算元テキスト（`sourceDoc`）が現在の本文と完全一致するときだけデコレーションを差し替え、それ以外は既存デコレーションを編集に追従（map）させる。修正案の適用も対象範囲の本文が主張テキストと一致する場合のみ行う。引用キー補完は `lib/citations.ts` が `[@`・`@`・`\cite{` の入力時に `/api/papers/citations` の候補を絞り込む。ローカル PDF の根拠は `Evidence.pdf_url`（`/api/papers/{id}/pdf#page=N`）で該当ページを開く。

7. **LLM照合**（`services/verifier.py` + `services/llm.py`）: 主張・段落の文脈・番号付き根拠を渡し、`VerdictOutput` を構造化出力で受け取る。Anthropic は構造化出力（`output_config.format`）、OpenAI 互換 API（`provider=openai`、`OpenAICompatibleLLM`）は `/chat/completions` の `response_format`（`json_schema`、strict）、Gemini は `generateContent` の `responseFormat`（SDK なし、httpx）、Ollama は `/api/chat` の `format` に JSON Schema を渡す。画面で選べるのは Ollama・Claude・OpenAI 互換 API の3つで、Gemini（ネイティブ API）は以前の設定のためだけに残している（新しく使うなら OpenAI 互換 API の URL で）。Anthropic の `system` には `cache_control` を付ける。`LIGHT_LLM_MODEL` と `STRICT_LLM_MODEL` の両方を設定すると、一次判定で要修正になった主張だけを上位モデルに回し、同じ claim id の結果を2回流して上書きする。`NLI_CHECK` が有効なら、「裏付けあり」だけを `services/nli.py` で確かめ、食い違えば上位モデルに回す。上位モデルがないか失敗したときは `needs_review`（画面では「要確認」）を付ける。引用のある文が、引用した文献の根拠で `unverified` になったときも `needs_review` を付け（文言は `labels.reviewNote` が理由で分ける）、上位モデルに回す。「引用先にこの記述がない」は利用者が確かめるべきことで、引用のない文の「関係する資料がない」とは違う。判定（修正案も）は `verification_cache` テーブルに保存する。根拠ゼロなら LLM を呼ばない。LLM の失敗はその主張だけ `unverified` にしてストリームは続ける。LLM に書かせるのは理由・判定・確率・使った根拠の番号だけで、`rewrite_priority` は判定から決める。根拠は使ったものを先頭に並べ替えるので、理由文の `[番号]` も `renumber` で画面の並びに合わせる。
   **修正案**（`services/rewriter.py`、`POST /api/suggest`）: 検証とは別で、利用者が「修正案を作る」を押したときだけ作る。上位モデル（なければ軽量モデル）に、元の文・理由・判定に使った根拠（先頭の `used_evidence` 件）を渡す。結果は `clean_suggestion` で後処理する（元の文にない引用の除去、消えた引用と句点の復元、「旧 → 新」形式の破棄）。
   **引用候補**（`services/citation_finder.py`、`POST /api/cite`）: 引用のない文に合う文献を探す。これも検証とは別で、ボタンを押したときか、「自動で探す」（localStorage、既定はオフ）のときだけ動く。`Retriever.closest_papers` が文献ごとに最も良い区画の順位だけで上位3件を選び（区画の数で長い論文を有利にしない）、1件ずつ引用した文献と同じ検索で根拠を集めて `Verifier` で判定する。プロンプトには引用キーを「著者が引用した」とは書かない。`unverified` になった文献は返さず、本文に入れるのは利用者が「引用する」を押したときだけ。画面側は `lib/citationSearch.ts` が同時2件までに抑え、資料か設定が変わると結果を捨てる。文献のクラスタで絞る方法は測って不採用（`eval/citation.py`）。
8. **確からしさの表示**: `VerificationResult.probability`（0〜1、判定不能なら null）を `frontend/src/lib/confidence.ts` が4段階（0.8 / 0.6 / 0.4 区切り）に分ける。エディタで色を付けるのは段階3・4（`isFlagged`）だけで、それ以外も装飾自体は置くのでホバーで詳細が出る。確率のない文は `unverified_reason` で「判断できない」（LLM の判定）・「資料なし」・「引用先が未読み込み」・「未判定」（LLM 未設定・失敗）に分けて表示する（`kindOf`。LLM が判定した文を「未評価」のように呼ばない）。ホバーは装飾（`decorationField`）の `spec.result` から結果を引くので、本文を編集して位置がずれた後もカードが文に追従する。
9. **手動検証と確認済み**: 手動範囲は `EditorPane` の `manualField`（編集に追従）が持ち、`onManualChange` で App に渡す。`manualSegments` が `forced: true` のセグメントにし、ハッシュは `manual\0` + 本文（同じ本文の段落とキャッシュを共有しないため）。バックエンドは forced を文分割・フィルタなしの1主張にする。OK 済みの文は本文（trim）をキーに localStorage に保存し、`CheckRequest.skip` で送ってパイプラインが除外する。本文が変われば一致しなくなり、自動で再検証される。OK を取り消したときは、その文を含むセグメントを `ResultCache.forget` で未完了に戻す（OK 中に検証した段落にはその文の結果がないため）。
10. **文書の保存**: 本文・手動範囲・ファイル名・最後に保存した本文を `lib/documentStore.ts` が localStorage に自動保存し、起動時に `EditorPane` の `initialDoc` / `initialManual` へ渡す（以後の本文はエディタが持つ）。ファイルの読み書きは `lib/fileAccess.ts`（File System Access API、なければ input とダウンロード）。ファイルハンドルは保存できないので、再読み込み後の保存は保存先を聞く。ファイルを開くと `EditorHandle.load` が本文を差し替え、手動範囲と装飾を消す。

**ユーザー追加資料**（`routes_sources.py` + `services/sources.py`）: 「資料」タブから URL 追加・PDF アップロード・削除ができる。どれも Paperpile の論文と同じ `papers` テーブルに入り、`kind` 列で区別する（`paperpile` / `pdf` / `web`）。Web ページは trafilatura で本文だけ抽出し（文字コードは自動判定させるため bytes のまま渡す）、ページ番号のない資料のチャンクは `page=0`。引用キーは `source_keys.default_key` が URL・ファイルのハッシュから作り（`upsert_paper` と、キーのない既存の行は `_init_schema`）、画面で変えられる。再追加してもキーは変えない。Paperpile の文献と同じキーは断る。使える文字は `claim_extractor` が読み取れる範囲に収める。アップロード PDF は内容の SHA-256 をファイル名にして `SOURCES_DIR` に保存するので、同じファイルの再アップロードは同じ行を更新する。資料が変わるとフロントは `recheckAll` でキャッシュを捨てて全文を再検証する。API から削除できるのは `pdf` / `web` だけで、Paperpile の論文はインデクサが管理する。

**設定画面と診断**（`routes_settings.py` + `services/env_file.py` + `runtime.py`）: `PUT /api/settings` は変更された項目だけを `.env` に書き（コメント・未知のキーは保持）、`get_settings.cache_clear()` のあと `runtime.start_services` でパイプラインと裏の処理を作り直す。起動時も同じ関数を使う。`app.state.settings` などを起動時に取り出して持ち続けると、変更が反映されない。書き込み先は優先される方の `.env`（直下があれば直下）。Paperpile の同期中は 409 を返す。`GET /api/diagnostics` は設定の不備（LLM 未設定、キーなし、Ollama 停止・モデルなし、資料なし）を返し、フロントは検証が終わるたびに取り直す。`lib/notices.ts` がこれと `VerificationResult.error`（LLM の失敗。根拠なしとは区別する）をまとめて警告にする。文言の一致で判定しない。

**初回の案内**（`components/SetupGuide.tsx` + `setup/`、`routes_setup.py`）: LLM が未設定で、まだ一度も閉じていないときだけ自動で出す（`lib/setup.ts`）。各段階は既存の設定・接続テスト・資料の API でその場で保存する。Ollama のモデル取得はサーバーのタスク（`state.pull_tasks`）で、設定の保存（`stop_background`）で止まらないよう分けてある。取得できるのは `_allowed` のモデルだけ。サービスごとの注意書きは `ProviderNote.tsx` に1つだけ置き、設定タブと共用する。

**リランカー**（`services/reranker.py`）: fastembed（ONNX Runtime、CPU）のクロスエンコーダで主張と根拠の関連度（ロジットを sigmoid で 0〜1）を出す。モデルは初回に Hugging Face から `RERANKER_CACHE_DIR`（`data/models`）へ取得し、サーバー起動時に裏で読み込む（`warm_up`）。評価は `backend/eval/`（`cases.jsonl` の正解付き例文と `run.py`、結果は `eval/README.md`）。

**二重チェック**（`services/nli.py`）: 多言語 NLI モデル（mDeBERTa、量子化 ONNX、約340MB）で、根拠の各文が主張を支持するか矛盾するかを調べる。リビジョンを固定して `RERANKER_CACHE_DIR` に取得する。しきい値はこのモデル専用なので、モデル名は設定項目にしない。読み込みに失敗したら60秒は試し直さず、`GET /api/diagnostics` が `nli_unavailable` を返す。既定で有効だが、LLM が未設定なら読み込まない（`nli_needed`。使わないモデルをダウンロードさせない）。ダウンロード中は検証を待たせず、二重チェックなしで判定して `nli_downloading` を返す（ディスクからの読み込みは待つ）。評価は `eval/nli.py`。

**埋め込み**（`services/embeddings.py`）: `VectorIndex` が埋め込みモデルとストアをつなぐ。`chunks_vec` の次元はモデルで決まるため起動時には作らず、`prepare` が1回埋め込んで次元を調べてから `configure_vec` で作る。モデル名と次元は `meta` テーブルに保存し、変わったらテーブルを作り直す。`ready`（保存済みベクトルのモデル＝設定中のモデル）のときだけ検索に使う。`backfill` はベクトルのない区画を埋めるだけの冪等な処理で、サーバー起動時（バックグラウンド）、インデクサ実行後、資料追加時（応答前）に呼ばれる。同時実行はロックで1本にする。起動時の `backfill_in_background` は成功するまで30秒ごとに試し直す（Ollama を後から起動しても有効になる）。検索文の指示は `query_prefix` がモデルに合わせて決める（`EMBEDDING_QUERY_PREFIX` があればそれを優先）。

**Paperpile の同期**（`routes_papers.py`）: `POST /api/papers/sync` と `PAPERPILE_AUTO_SYNC` の監視タスクが `index_directory` を呼ぶ（ロックで1本ずつ）。埋め込みは応答後に裏で作る。PDF のない文献は Abstract を `bib:{key}` という path の行として索引化する。

**Paperpile API からの取得**（`services/paperpile_api.py`、仕様は https://www.paperpile.dev ）: `PAPERPILE_API_KEY` があればフォルダと BibTeX は読まず、こちらを使う。API の呼び出しを抑えるため2段階に分ける。`refresh_library` は一覧だけを `paperpile_library` テーブルに保存し（100件で1回）、`load_selected` は `selected` の文献だけ PDF を読んで `papers` に入れる（同時2件は Paperpile 側の上限。足りないものがなければ1回も呼ばない）。選んでいない文献は根拠にせず、選択画面と引用キーの補完にだけ使う。PDF は保存せず、`papers.path` は `paperpile:{file_id}`、根拠のリンクは Paperpile のビューア（`view_url`）。ファイルの `created_at` を `mtime` に入れて変更の有無を見る。裏のタスク `_run_api_sync` は1本だけで、途中で来た要求は `paperpile_load_wanted` / `paperpile_refresh_wanted` で同じタスクが拾う。設定の保存では止め、`follow_paperpile_api` が続きから始める。一覧の自動更新は1日1回まで。画面は `PaperpileLibraryBox.tsx`（資料タブと案内で共用）と `PaperpilePicker.tsx`、絞り込みは `lib/library.ts`。

`indexer.py` は CLI からも実行でき、PDFをページ単位で約1200字チャンクに分割して格納する。Paperpile の BibTeX（`bibtex.py` で読む）があれば `paper_matcher.py` で各PDFを引用キーに対応付ける。実際の Paperpile エクスポートには `file` フィールドがないため、主な経路は「ファイル名 `著者 年 - タイトル.pdf` のタイトル部分 ↔ BibTeX の title」の正規化一致・前方一致（長いタイトルは途中で切れる）。ファイル名ではタイトル中の `:` が ` - ` に置き換わり、著者がいない論文は先頭が `切れたタイトル...` になる。PDF が未変更でも BibTeX が変わっていれば書誌情報だけ更新する（`update_paper_meta`）。

### 守るべき不変条件
- **型の同期**: `backend/app/schemas.py`（Pydantic）と `frontend/src/types/factcheck.ts` は同一スキーマ。片方を変えたら必ずもう片方も更新する。LLM の構造化出力スキーマもこの Pydantic モデルから生成する（`verifier.VerdictOutput`）。
- **全文検索は trigram トークナイザ**: 日本語に単語境界がないため。クエリは `build_fts_query` で 3 文字以上の引用符付き部分文字列の OR に変換する（長いトークンは 4 文字ずつ分割）。FTS5 に生テキストを直接渡さない。
- **SQLite 接続は共有・ロック必須**: API（イベントループ）と検索（`asyncio.to_thread` のワーカー）が同じ接続を使うため、`SqliteStore` の公開メソッドはすべて `@_locked` を付ける。スキーマ変更は `_init_schema` に既存DB向けの `ALTER TABLE` も書く。
- **チャンクIDの共有**: `chunks.id` = `chunks_fts.rowid` = `chunks_vec.rowid`。論文の再インデックス時は `upsert_paper` が3テーブルから古いチャンクを削除する。
- **リランカーのしきい値は低く保つ**: リランカーは主張と矛盾する根拠を「関連が低い」と採点する。しきい値を上げると誤りを示す根拠が消えて `unverified`（色なし）になり、誤りを見逃す。既定 0.1 は `eval/` で jina-reranker-v2-base-multilingual を測って決めた値。モデルやしきい値を変えるときは `uv run python eval/retrieval.py --llm ...` で「誤りの見逃し」を確認する。
- **NLI は疑う役にだけ使う**: NLI の結果だけで「裏付けあり」を確定したり、LLM の呼び出しを省いたりしない（誤った文も通す）。正しい文も疑うので、`needs_review` では本文に色を付けず、一覧にだけ出す（`confidence.ts` の `isListed`）。しきい値を変えるときは `cases.jsonl` で決め、`eval/nli.py` の例文は確認だけに使う。
- **同期で既存の登録を失わない**: `index_directory` が行を消してよいのは、取得元を実際に確認できたときだけ。フォルダがない・PDF が0件・サブフォルダだけの指定・BibTeX が0件のときは消さず、引用キーも外さない（Google Drive 未接続やログイン画面の HTML で全件消えるのを防ぐ）。
- **引用のある文は、引用した文献だけで照合する**: 引用した文献に本文がなければ（`Retriever.missing_citations`）、ほかの資料で代用せず `citation_missing` を返す。一部だけないときは残りで照合し、`missing_citations` で画面に出す。ホバーと一覧のカードの「引用した文献を読み込む」（`lib/loadCitations.ts`）は、Paperpile の一覧で選ぶ API（`/api/papers/library/selection`）を使い、読み終わるのを待って全文を検証し直す。一覧にない文献は「資料」タブへ案内する。引用は1文に効き、行の最後の句点の後ろにある引用は直前の文、文と文の間なら後ろの文に付ける（`split_sentences`）。何で照合したかは `labels.ts` の `scopeNote` が必ず表示する。見出しのすぐ下に引用だけの行（または引用で始まる文）があれば、次の同じか上の階層の見出しまで、引用のない文にその引用を当てる（`lib/sectionCitations.ts` が `Segment.scope` を付け、`claim_extractor._with_section_citations` が `Claim.section_citation` にする）。指定はハッシュに含めるので、変えれば検証し直す。
- **自分の書き込みを根拠にしない**: Paperpile API の PDF には利用者の注釈が埋め込まれ、`get_text()` はテキスト注釈の文字も返す。`extract_pdf_text` で注釈を消してから本文を取り出す。
- **Paperpile に原稿を送らない**: API は一覧・フォルダ・PDF の取得だけに使う。検索 API（`/search`）に主張を渡さない。
- **判定の再利用は LLM への入力が同じときだけ**: `build_cache_key` は system・スキーマ・プロンプト全文・モデルのハッシュ。プロンプトに項目を足せば自動でキーも変わる。文脈は直前の1文だけ（`claim_extractor.previous_sentence`）なので、1文を直しても再照合はその文と次の文で済む。渡す範囲を広げると、その分だけ再照合が増える。
- **判定例（few-shot）を評価の例文と重ねない**: 小型モデルは判定例の答えをそのまま写す。似た文を例に入れると、逆の主張まで「裏付けあり」になる。プロンプトを変えたら `eval/run.py --llm` で `rev-` の例文を確認する。
- **確率は判定と整合させる**: `verifier.PROBABILITY_RANGE` で判定ごとに範囲を制限する（supported ≥0.6、partially ≤0.59、contradicted ≤0.39）。この境界は `confidence.ts` の段階の区切りと対応しているので、片方を変えたらもう片方も見直す。`unverified` は必ず null（50% と表示しない）。`VerdictOutput` では、理由を書かせてから確率を答えさせるため、`probability` を最後に置いている。**Ollama はスキーマの並びを無視して、項目をアルファベット順に書かせる**ので、JSON の名前もその順に並ぶようにしている（`probability` の別名 `truth_probability`、`test_verdict_keys_sort_in_writing_order`）。項目を足すときは名前の順も確かめる。以前は確率が理由より先に書かれ、`eval/stability.py` で Brier 0.100 だったのが、直して 0.015 になった。
- **ホバーカードは textContent だけで作る**: 理由・根拠・タイトルは LLM や Web ページ由来なので、`claimTooltip.ts` で innerHTML を使わない。Tailwind のクラス名は文字列の加工で作らず、ソース中にそのまま書く（加工して作ったクラス名は生成されない）。
- **Claude にツールを強制しない**: Opus 5.5 / Sonnet 5.5 以降は `tool_choice` の強制・`temperature` などのサンプリング指定・思考の無効化を 400 で拒否する。`max_tokens` は思考の分も含むので小さくしない。
- **Gemini は `generateContent` を `store: false` で呼ぶ**: 新しい Interactions API は会話をサーバーに残す。キーは URL に入れずヘッダーで送る。誤ったキーは 401 ではなく 400（`API_KEY_INVALID`）で返る。429 は `RetryInfo` の秒数だけ待って試し直し、長ければ諦める。
- **OpenAI 互換 API には、どのサービスも受け付ける項目だけを送る**: 温度・出力の上限は送らない（推論モデルが拒否し、名前もサービスで違う）。`store: false` は `api.openai.com` にだけ付ける。キーは任意（手元のサーバーは要らない）なので、`MissingKeyLLM` を使わない。Ollama の `/v1` は `num_ctx` を渡せないので、Ollama は専用の `OllamaLLM` で使う。
- **LLM のサービスを増やすとき**: `config.LLMProvider`・`make_llm`・`describe_llm_error`・`diagnostics.py`・`SecretsSet` / `SettingsUpdate`・`factcheck.ts`・`notices.ts` の `LLM_CAUSES`・`SettingsPanel.tsx`・README の「外部に送られるもの」を揃える。
- **Ollama の `num_ctx` は固定値で必ず渡す**: 既定の 4096 では日本語の根拠4件ほどで 400 になる。値を変えるとモデルが読み直されるので、リクエストごとに変えない。根拠の合計は `retriever.cap_evidence`（`MAX_EVIDENCE`）、直前の文は `claim_extractor.MAX_CONTEXT_CHARS` で抑える。どちらかを増やすときは `OLLAMA_NUM_CTX` に収まるか確かめる（日本語の区画は約750トークン、指示文は約1300）。
- **Ollama には出力の上限（`num_predict`）を渡す**: 既定では無制限で、小型モデルが同じ出力を繰り返すとタイムアウトまで止まらない。上限で切れた回答は `LLMError` にする。
- **主張の除外ルールは狭く保つ**（`claim_extractor._is_checkable`）: 除外した文の誤りは誰にも知らされない。引用キーのある文は「本研究では…」の形でも残し、迷う文は照合する。ルールを足すときは、残すべき文の例（`test_claims_are_not_dropped_by_the_filter`）も足す。
- **検索や照合を変えたら `eval/retrieval.py` で測る**: `eval/run.py` は根拠を固定しているので、検索の取りこぼしが見えない。 判定のプロンプトを変えたら `eval/sciciteval.py`（公開データ298件）でも測る。調整に使ってよいのは `dev` だけで、`test` は合計だけを見る。
- **判定の出力は短く保つ**: 判定にかかる時間の大半は出力の生成。`VerdictOutput` に項目を足すときは `eval/retrieval.py --llm` で時間と見逃しを測る。理由文は「主張は…、根拠は…」と並べて書かせる（「根拠は…と述べており一致する」の形だと、小型モデルは逆の内容でも「一致する」と続けてしまう）。
- **LLM 出力スキーマはフラットに、全フィールド必須に**: `VerdictOutput` は `$defs` を生まないよう Enum ではなく `Literal` を使い、デフォルト値を持たせない。小型モデル（qwen3:4b で確認）は任意フィールドを黙って省略する。
- **LLM が勝手な引用を足す前提で扱う**: 小型モデルは `[@1]` `[@key]` のような存在しない引用を付けがち。修正案をエディタに適用する前に必ず `clean_suggestion` を通す。
- **テストは実 LLM を呼ばない**: `conftest.py` で `STRICT_LLM_MODEL=""` にしている。全テストで作業フォルダを一時フォルダに移し、開発者の `.env` を読み書きさせない（読むと実際の LLM を呼ぶ）。verifier のテストは `FakeLLM` を、クライアントのテストは `MockTransport` を使う（Anthropic SDK は `httpx` ではなく `httpx2` を使うので、そちらの `MockTransport` が必要）。FakeLLM に渡す辞書が `VerdictOutput` の検証に落ちると例外経路に入り、別の理由でテストが通ってしまうため、`status` も併せて確認する。
- **曖昧なら対応付けない**: `PaperLibrary.match` は候補が一意に決まらなければ `None` を返す。誤った引用キーが付くと、verifier が別の論文を「著者が引用した文献」として信頼してしまうため、取りこぼしより誤対応のほうが害が大きい。
- **プロバイダ切替は `config.py` 経由**: 検索プロバイダ・LLM・APIキーは `Settings` から読む。サービス層にハードコードしない。
- **API はローカルの自分のブラウザ専用**: ログインがないので、`main.local_only` で Host が `ALLOWED_HOSTS`（localhost / 127.0.0.1 / ::1）以外を拒否し（DNS リバインディング対策）、Origin 付きの更新系リクエストは自ページか `CORS_ORIGINS` からのものだけ通す。JSON 以外の本文を受ける API（PDF アップロード）は Content-Type を必ず検査する（text/plain などはプリフライトなしで他サイトから送れる）。`./tadasu` は 127.0.0.1 固定で、`--host` は意図的に用意していない。テストの TestClient は `base_url="http://localhost:8000"` にしている。
- **秘密の値は API から返さない**: APIキー（`PAPERPILE_API_KEY` も）と `PAPERPILE_BIB_URL`（URL にトークンを含む）は `SecretsSet` で設定済みかどうかだけを返し、エラー文にも値を入れない。画面から変えられる項目は `SettingsUpdate` に並べたものだけで、`ALLOWED_HOSTS` / `CORS_ORIGINS` は加えない（加えるとアクセス制限を画面から外せてしまう）。
- **接続テストに原稿を送らない**: `POST /api/settings/test`（`services/connection_test.py`）は固定の例文だけを送り、何も保存しない。未保存の値も `_checked` / `_build` を通して保存時と同じ検査をする。例文は `SYSTEM_PROMPT` の判定例と重ならない話題にする。
- **モデルの一覧は各サービスから取る**（`services/model_list.py`、`POST /api/settings/models`）: モデル名を画面に直書きしない。Claude は構造化出力に対応するものだけ、Gemini は名前で画像・音声用などを除く（API に区別する項目がない）、Ollama は `capabilities` で埋め込み用と分ける。一覧が取れなくても手入力で設定できるようにしておく。
- **数値の設定は範囲と初期値を揃える**: `config.Settings` の初期値、`SettingsUpdate` の範囲と初期値（テストで照合）、`SettingsPanel.tsx` の `ADVANCED` の範囲。
- **`.env` に書く値は読み戻して確かめる**: `updated_text` は書く前に python-dotenv で読み直し、値が変わるなら保存しない（`${...}` は引用符の中でも展開されるので拒否する）。改行を含む値を通すと別の設定を書き込める。
- **Anthropic / Gemini のキーがなければ送信前に止める**: `api_key=None` で SDK を作ると、SDK がこのマシンの別の認証情報を探し、設定が壊れていると起動時に例外になる。`MissingKeyLLM` を使う。
- **外部由来の URL はそのままリンクにしない**: 根拠や資料の URL は `lib/safeUrl.ts` の `safeHref` を通し、http(s) だけをリンクにする。例外は自分の API が組み立てる `pdf_url` だけ。
- **取り込みは元のフォルダを変えず、上書きもしない**（`importer.py`）: アップロード PDF の `papers.path` は必ずコピー先に書き換える（元を指したままだと、資料の削除で元のファイルが消える）。
- **ライセンスは AGPL-3.0-or-later**: 依存を足すときは AGPL と両立するか確かめる。画面に同梱する部品の表示は、ビルド時に `licenses.txt` に自動で出る。
- **ローカル完結**: 論文本文とインデックスはローカル SQLite のみ。外部に出るのは検索クエリと LLM 呼び出しだけ。

## 技術スタック
- Frontend: React 19 + Vite + TypeScript、CodeMirror 6、Tailwind CSS v4（`@tailwindcss/vite`）、vitest
- Backend: Python 3.11+ / FastAPI / Uvicorn、PyMuPDF、SQLite（FTS5 + sqlite-vec）、httpx、pydantic-settings、pytest、ruff
- LLM: 厳密な照合・修正案生成は Anthropic（`anthropic` SDK）・OpenAI 互換 API・Ollama（と以前の設定の Gemini）のいずれか。軽量 LLM（`LIGHT_LLM_*`）は任意の一次判定用。いずれも構造化出力を使う。
