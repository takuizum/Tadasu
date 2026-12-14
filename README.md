# Tadasu

執筆中の文章（Markdown / LaTeX / プレーンテキスト）をリアルタイムにファクトチェックし、主張ごとの「裏付けステータス」と「書き直し推奨度」をエディタ上に可視化するローカル完結型Webアプリです。
根拠ソースとして、Paperpile で管理しているローカル論文PDF、画面から追加したWebページ・PDF、Web/学術検索API（Tavily / Semantic Scholar）を照合します。

> **開発初期段階です。** LLMによる照合・修正案生成は実装済み（Anthropic / Ollama）。主張抽出はまだヒューリスティックで、ベクトル検索用の埋め込みは未実装です。`STRICT_LLM_MODEL` を設定しない場合、検証結果はすべて「未確認」になります。

## 構成

- `backend/` — FastAPI。主張抽出 → 根拠検索（SQLite FTS5 + sqlite-vec / Web検索）→ 照合を行い、結果を SSE で配信
- `frontend/` — React + Vite + CodeMirror 6。左ペインがエディタ、右ペインが検証結果カード

## 必要なもの

- [uv](https://docs.astral.sh/uv/)（Python 3.11+ は uv が自動取得）
- Node.js 20+

## セットアップと起動

```bash
cp .env.example .env          # 必要に応じて編集
cd backend && uv sync
cd ../frontend && npm install
```

ターミナルを2つ開いて起動します。

```bash
cd backend && uv run uvicorn app.main:app --reload --port 8000
```

```bash
cd frontend && npm run dev
```

ブラウザで http://localhost:5173 を開きます（`/api` は Vite が :8000 にプロキシします）。

## LLMの設定

`.env` で照合に使うモデルを指定します。

```bash
# Claude を使う場合
STRICT_LLM_PROVIDER=anthropic
STRICT_LLM_MODEL=claude-opus-5-5
ANTHROPIC_API_KEY=sk-ant-...

# ローカルの Ollama を使う場合
STRICT_LLM_PROVIDER=ollama
STRICT_LLM_MODEL=qwen3:4b-instruct
```

LLM は与えられた根拠だけで判定するよう指示しています。根拠が1件も見つからない主張には LLM を呼ばず「未確認」を返します。

## Webページ・PDFを資料として追加する

右ペインの「資料」タブから追加できます。

- **URL を追加**: Webページなら本文だけを取り出して保存します（ナビゲーションや広告は除外）。PDF の URL なら PDF として読み込みます。同じ URL をもう一度追加すると取り直します。
- **PDF を追加**: 手元の PDF ファイルを選ぶと `SOURCES_DIR`（既定は `backend/data/sources/`）にコピーして読み込みます。
- 追加・削除すると、文書全体が新しい資料で再検証されます。
- 検証結果カードの根拠には、ローカルPDFなら該当ページ（`#page=N`）を開くリンク、WebページやDOI付き論文なら元ページへのリンクが付きます。
- スキャン画像だけの PDF（文字データがないもの）はアップロードできません（Paperpile 側で BibTeX に `abstract` がある論文は Abstract が代わりに索引化されます）。

## Paperpile 論文の同期・インデックス作成

`.env` に `PAPERPILE_DIR`（Google Drive 同期フォルダなど）と `PAPERPILE_BIB`（ローカル `.bib` パス）または `PAPERPILE_BIB_URL`（Paperpile の自動更新 BibTeX URL）を設定すると、右ペイン「資料」タブの **「今すぐ同期」** ボタンからいつでも差分同期できます。

CLI から実行することもできます。

```bash
cd backend && uv run python -m app.services.indexer "/path/to/Paperpile" --bib /path/to/paperpile.bib
```

`PAPERPILE_DIR` / `PAPERPILE_BIB` を設定していれば引数は省略できます。

- `--bib`（または `PAPERPILE_BIB` / `PAPERPILE_BIB_URL`）には Paperpile の BibTeX エクスポートを指定します。各PDFに引用キー・タイトル・著者・年・DOI/URL・Abstract が付き、本文中の `[@key]` や `\cite{key}` で引用された論文が優先して参照されます（日本語本文から英語論文を引用した場合も Abstract・冒頭チャンクにフォールバックして照合されます）。
- ローカルにまだ PDF がない書誌エントリでも、BibTeX に `abstract` が含まれていれば Abstract のみで索引化され検索・引用照合に使えます。削除・移動された古い PDF レコードは同期時に自動整理されます。
- PDF と BibTeX の対応付けは、`file` フィールドがあればそれを使い、なければ Paperpile のファイル名（`著者 年 - タイトル.pdf`、長いタイトルは途中で切れる）とタイトル（LaTeX アクセント記法も自動デコード）を照合します。候補が複数あって決められない場合は対応付けしません。
- 更新日時が変わっていないPDFは再解析しません（BibTeX 側の変更は反映されます）。

## テスト

```bash
cd backend && uv run pytest
```

```bash
cd frontend && npm test
```

## 今後の実装予定

- LLM による主張抽出（`claim_extractor.py`）
- 埋め込みモデルによるベクトル検索（`sqlite_store.search_vec` は実装済み、埋め込み生成が未実装）
