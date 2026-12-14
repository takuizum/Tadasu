# Tadasu

執筆中の文章（Markdown / LaTeX / プレーンテキスト）をリアルタイムにファクトチェックし、主張ごとの「裏付けステータス」と「書き直し推奨度」をエディタ上に可視化するローカル完結型Webアプリです。
根拠ソースとして、Paperpile で管理しているローカル論文PDF、画面から追加したWebページ・PDF、Web/学術検索API（Tavily / Semantic Scholar）を照合します。

> **ステータス:** LLM照合・修正案生成（Anthropic Prompt Caching 対応 / Ollama、2段階カスケード照合、SQLite 永続検証キャッシュ）、Paperpile 連携（画面からの同期・自動ファイル監視同期・引用キー補完・PDFページ遷移）、およびローカル多言語ベクトル検索（Ollama / FastEmbed + `sqlite-vec` RRF ハイブリッド検索）は実装済みです。`STRICT_LLM_MODEL`（または `LIGHT_LLM_MODEL`）を設定しない場合、検証結果はすべて「未確認」になります。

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

# 2段階カスケード照合（高速一次判定で要修正になった主張だけ上位モデルへエスカレーション）
LIGHT_LLM_PROVIDER=ollama
LIGHT_LLM_MODEL=qwen3:4b-instruct
STRICT_LLM_PROVIDER=anthropic
STRICT_LLM_MODEL=claude-opus-5-5
```

LLM は与えられた根拠だけで判定するよう指示しています。根拠が1件も見つからない主張には LLM を呼ばず「未確認」を返します。判定結果は SQLite に主張×根拠単位で永続キャッシュされるため、段落の一部だけを編集した際は変更した文のみが再照合されます。

## 多言語ベクトル検索（ハイブリッド検索）の設定（任意）

日本語で執筆しながら英語論文を検索・照合する場合、ローカル埋め込みモデルを有効にすると FTS5（全文検索）と `sqlite-vec`（ベクトル検索）を RRF で統合したハイブリッド検索が有効になります。既存のインデックス済みチャンクも次回同期時に自動でバックフィルされます。

```bash
# Ollama の埋め込みモデルを使う場合（追加パッケージ不要）
EMBEDDING_PROVIDER=ollama
EMBEDDING_MODEL=bge-m3
EMBEDDING_DIM=1024

# FastEmbed (ONNX CPU) を使う場合（初回のみ `cd backend && uv sync --extra embed`）
EMBEDDING_PROVIDER=fastembed
EMBEDDING_MODEL=intfloat/multilingual-e5-small
EMBEDDING_DIM=384
```

## Webページ・PDFを資料として追加する

右ペインの「資料」タブから追加できます。

- **URL を追加**: Webページなら本文だけを取り出して保存します（ナビゲーションや広告は除外）。PDF の URL なら PDF として読み込みます。同じ URL をもう一度追加すると取り直します。
- **PDF を追加**: 手元の PDF ファイルを選ぶと `SOURCES_DIR`（既定は `backend/data/sources/`）にコピーして読み込みます。
- 追加・削除すると、文書全体が新しい資料で再検証されます。
- 検証結果カードの根拠には、ローカルPDFなら該当ページ（`#page=N`）を開くリンク、WebページやDOI付き論文なら元ページへのリンクが付きます。
- スキャン画像だけの PDF（文字データがないもの）はアップロードできません（Paperpile 側で BibTeX に `abstract` がある論文は Abstract が代わりに索引化されます）。

## Paperpile 論文の同期・インデックス作成

`.env` に `PAPERPILE_DIR`（Google Drive 同期フォルダなど）と `PAPERPILE_BIB`（ローカル `.bib` パス）または `PAPERPILE_BIB_URL`（Paperpile の自動更新 BibTeX URL）を設定すると、右ペイン「資料」タブの **「今すぐ同期」** ボタンからいつでも差分同期できます。さらに `PAPERPILE_AUTO_SYNC=true` にすると、バックエンド起動中に PDF や `.bib` の変更を自動検知してバックグラウンドで同期します。

また、エディタ上で `[@`・`@`・`\cite{` を入力すると、同期済みの Paperpile 論文を引用キー・タイトル・著者・年からインクリメンタル補完できます。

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

- LLM による主張抽出・複合文分割（`claim_extractor.py`）
