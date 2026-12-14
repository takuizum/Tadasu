# Tadasu

執筆中の文章（Markdown / LaTeX / プレーンテキスト）をリアルタイムにファクトチェックし、主張ごとの「裏付けステータス」と「書き直し推奨度」をエディタ上に可視化するローカル完結型Webアプリです。
根拠ソースとして、Paperpile で管理しているローカル論文PDFと、Web/学術検索API（Tavily / Semantic Scholar）を照合します。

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

## 論文PDFのインデックス作成

```bash
cd backend && uv run python -m app.services.indexer "/path/to/Paperpile/All Papers"
```

`PAPERPILE_DIR` を設定していれば引数は省略できます。更新日時が変わっていないPDFはスキップされます。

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
- Paperpile の BibTeX エクスポートから PDF ↔ 引用キー・著者・年の対応付け
