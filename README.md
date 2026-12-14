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
- 検証結果カードの根拠には、Webページなら元ページへのリンクが付きます。
- スキャン画像だけの PDF（文字データがないもの）は読み込めません。

## 論文PDFのインデックス作成

```bash
cd backend && uv run python -m app.services.indexer "/path/to/Paperpile" --bib /path/to/paperpile.bib
```

`PAPERPILE_DIR` / `PAPERPILE_BIB` を設定していれば引数は省略できます。

- `--bib` には Paperpile から BibTeX 形式でエクスポートしたライブラリを指定します。各PDFに引用キー・タイトル・著者・年が付き、本文中の `[@key]` や `\cite{key}` で引用された論文が優先して参照されるようになります。BibTeX なしでも動きますが、引用キーによる優先参照は効きません。
- PDF と BibTeX の対応付けは、`file` フィールドがあればそれを使い、なければ Paperpile のファイル名（`著者 年 - タイトル.pdf`、長いタイトルは途中で切れる）とタイトルを照合します。候補が複数あって決められない場合は対応付けしません。対応付けできなかったPDFは実行後に一覧表示されます。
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
