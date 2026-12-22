# アプリアイコンの候補

**B を使う。** ブラウザのタブには `b-tadasu-kanji-32.svg` を `frontend/public/favicon.svg` として、画面左上と README には `b-tadasu-kanji.svg`（画面は `frontend/public/logo.svg` にコピー）を使う。変えるときは、こちらと `frontend/public/` の両方を直す。

| 案 | 大きいサイズ | 32px 用 | 16px 用 |
| --- | --- | --- | --- |
| A. 波線の一行（エディタの「要修正」表示） | `a-wavy-line.svg` | `a-wavy-line-32.svg` | `a-wavy-line-16.svg` |
| B. 「正」の最後の横画を赤い波線に | `b-tadasu-kanji.svg` | `b-tadasu-kanji-32.svg` | `b-tadasu-kanji-16.svg` |

小さいサイズ用は線を太くし、細部を省いている（16px では波線を直線にしている）。
色は画面に合わせている: スレート（`#1e293b` など）、黄（`#fde68a`、`.fc-level-3`）、赤（`#ef4444`、`.fc-level-4` の波線）。

Mac の起動用アプリには、`b-tadasu-kanji.svg` を macOS のアイコンの枠（1024px の中に 824px のタイル）に置いた `b-tadasu-kanji-macos.svg` を使う。変えたら `./scripts/make_icon.sh` で `backend/app/assets/Tadasu.icns` を作り直す。
