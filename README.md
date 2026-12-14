# Tadasu

執筆中の文章（Markdown / LaTeX / プレーンテキスト）をリアルタイムにファクトチェックし、主張ごとの「裏付けステータス」と「書き直し推奨度」をエディタ上に可視化するローカル完結型Webアプリです。
根拠ソースとして、Paperpile で管理しているローカル論文PDF、画面から追加したWebページ・PDF、Web/学術検索API（Tavily / Semantic Scholar）を照合します。

> **開発初期段階です。** LLMによる照合・修正案生成（Anthropic / Ollama）とベクトル検索（Ollama の埋め込み）は実装済み。主張抽出はまだヒューリスティックです。`STRICT_LLM_MODEL` を設定しない場合、検証結果はすべて「未確認」になります。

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

## 確からしさのハイライト

LLM は判定と一緒に「根拠から見て主張が正しい確率」を推定します。エディタでは主張ごとに4段階の色を付け、マウスを乗せると確率・判定・理由・根拠・修正案を表示します。画面下のステータスバーには段階ごとの件数が出ます（色の凡例を兼ねます）。

| 段階 | 確率 | 表示 |
|---|---|---|
| 確からしい | 80% 以上 | 緑 |
| おおむね確か | 60〜80% | 黄緑 |
| 不確か | 40〜60% | 黄 |
| 疑わしい | 40% 未満 | 赤＋波線 |
| 未評価 | （確率なし） | 灰色の点線 |

- 確率は判定と食い違わない範囲に収めます。「裏付けあり」は 60% 以上、「矛盾」は 40% 以下です。「一部裏付け」は 30〜59% で、誤りを含む文が「おおむね確か」と表示されることはありません。
- 根拠が見つからない文や判断できない文には、確率を付けません。50% と表示すると「五分五分」と読めてしまうためです。
- この確率は LLM が自己申告した値で、較正されたものではありません。小さいローカルモデル（qwen3:4b）では、根拠が無関係なのに「一部裏付け」と答えることがありました。高い精度が必要なら、照合には大きいモデルを使ってください。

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

## ベクトル検索の設定

全文検索は語句が一致しないと見つけられません。埋め込みモデルを設定すると、意味の近さでも検索するようになり、言い換えた文や「日本語の文 ↔ 英語の論文」も照合できます。全文検索とベクトル検索の結果は順位を統合（Reciprocal Rank Fusion）して使います。

```bash
ollama pull qwen3-embedding:0.6b
```

```bash
# .env
EMBEDDING_MODEL=qwen3-embedding:0.6b
EMBEDDING_QUERY_PREFIX="Instruct: Given a claim from a paper, retrieve passages that support or refute it\nQuery: "
```

- 埋め込みはサーバー起動時に、まだベクトルのない区画から順に裏で作ります。インデクサの実行後や、資料の追加時にも作ります。
- モデルを変えると、以前のベクトルは捨てて作り直します。
- Ollama が止まっているときは、全文検索だけで動きます。
- `VECTOR_MIN_SIMILARITY`（既定 0.4）より似ていない結果は捨てます。0.4 は qwen3-embedding:0.6b での実測値です。関連する主張と区画の組は 0.49〜0.73、分野の違う組はそれより低くなりました。0.5 にすると関連する根拠まで落ちることがありました。別のモデルを使う場合は調整してください。
- 実測では、日本語の主張から英語の論文の該当箇所を見つけられました（全文検索だけでは見つからないケース）。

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
