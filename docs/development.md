# 開発・テスト・リリース

[README に戻る](../README.md)

## リポジトリからの起動オプション

```bash
./tadasu
```

- 初回は依存のインストールと画面のビルドが自動で走るので、少し時間がかかります。
- 2回目以降は、画面のソースを変えたときだけビルドし直します。
- 終了は Ctrl+C です。すでに起動していれば、ブラウザを開くだけで終わります。
- オプション: `--port 8001`（ポートを変える）、`--no-browser`（ブラウザを開かない）、`--rebuild`（画面を必ずビルドし直す）
- `backend/` で `uv run tadasu` としても同じです。

## 開発サーバーの起動

画面を編集しながら確認するときは、ターミナルを2つ開いて別々に起動します（変更がすぐ反映されます）。

```bash
cd backend && uv run uvicorn app.main:app --reload --port 8000
```

```bash
cd frontend && npm run dev
```

この場合は http://localhost:5173 を開きます（`/api` は Vite が :8000 にプロキシします）。

ブラウザに自動保存した文章は、開いたアドレスごとに別々に保存されます。`./tadasu`（:8000）と開発用（:5173）では、同じ文章は出てきません。

## テストと精度評価

```bash
cd backend && uv run pytest
```

```bash
cd frontend && npm test
```

照合の精度は、正解付きの例文で計測できます（[backend/eval/README.md](../backend/eval/README.md)）。

```bash
cd backend && uv run python eval/retrieval.py --llm ollama:qwen3:4b-instruct   # 検索から判定まで
```

公開データ SciCiteVal で計測するときは、先に例文を取得します。

```bash
cd backend && uv run python eval/sciciteval.py prepare
```

```bash
cd backend && uv run python eval/sciciteval.py run --llm ollama:qwen3:4b-instruct --lang ja
```

## 配布物を作る・公開する

```bash
./scripts/build_release.sh   # release/ に wheel・依存のバージョン一覧・install.sh・install.ps1 を作る（公開はしない）
./scripts/smoke_test.sh      # release/ を使い捨ての場所に入れ、起動して画面と API を確かめる（macOS / Linux）
# Windows では pwsh scripts/smoke_test.ps1
```

公開は、`backend/pyproject.toml` の `version` を上げてから、同じ番号のタグを push します。GitHub Actions（`.github/workflows/release.yml`）がテスト・ビルド・macOS / Linux / Windows での動作確認を行い、GitHub Release を作ります。README のインストール手順は、いちばん新しい Release の `install.sh` / `install.ps1` を使います。

```bash
git tag v0.1.0 && git push origin v0.1.0
```

起動用アプリのアイコン（`backend/app/assets/Tadasu.icns`）は、`design/icons/b-tadasu-kanji-macos.svg` を変えたら `./scripts/make_icon.sh` で作り直します。
