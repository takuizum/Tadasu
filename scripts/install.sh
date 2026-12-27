#!/bin/sh
# Installs (or updates) Tadasu for the current user (macOS / Linux). No administrator rights needed.
#   curl -LsSf https://github.com/takuizum/Tadasu/releases/latest/download/install.sh | sh
# Settings and papers are kept in the user data folder and are not touched.
set -eu

VERSION="@VERSION@"  # filled in by build_release.sh
# A folder works too (scripts/smoke_test.sh installs what build_release.sh made)
BASE="${TADASU_RELEASE_URL:-https://github.com/takuizum/Tadasu/releases/download/v$VERSION}"

main() {
  OS="$(uname -s)"
  ARCH="$(uname -m)"
  case "$OS" in
    Darwin)
      if [ "$ARCH" != "arm64" ]; then
        echo "Mac 版の配布インストーラーは今のところ Apple シリコン専用です。" >&2
        exit 1
      fi
      if [ "$(sw_vers -productVersion | cut -d. -f1)" -lt 14 ]; then
        echo "macOS 14 以降が必要です。" >&2
        exit 1
      fi
      ;;
    Linux)
      case "$ARCH" in
        x86_64|aarch64|arm64) ;;
        *)
          echo "この CPU アーキテクチャ（$ARCH）は未対応です。" >&2
          exit 1
          ;;
      esac
      ;;
    *)
      echo "この OS（$OS）では install.sh を使えません。Windows では install.ps1 を使ってください。" >&2
      exit 1
      ;;
  esac

  UV="$(command -v uv || true)"
  [ -n "$UV" ] || [ ! -x "$HOME/.local/bin/uv" ] || UV="$HOME/.local/bin/uv"
  if [ -z "$UV" ]; then
    echo "uv（Python の管理ツール）をインストールします…"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    UV="$HOME/.local/bin/uv"
  fi

  if [ "$OS" = "Darwin" ]; then
    # An update must not leave the old server running behind the new program. Ending the app
    # stops its server (see app/mac_app.py); a signal needs no Automation permission.
    pkill -f '/Tadasu.app/Contents/MacOS/applet' 2>/dev/null && sleep 3 || true
  fi

  echo "Tadasu $VERSION をインストールします（初回は数分かかることがあります）…"
  # --managed-python: some other Pythons cannot load SQLite extensions (vector search).
  # The constraints are the versions Tadasu was tested with.
  "$UV" tool install --force --managed-python --python 3.12 \
    --constraints "$BASE/constraints.txt" "$BASE/tadasu-$VERSION-py3-none-any.whl"
  "$UV" tool update-shell >/dev/null 2>&1 || true

  if [ "$OS" = "Darwin" ]; then
    "$("$UV" tool dir --bin)/tadasu" --install-app
    echo
    echo "インストールしました。Launchpad か Spotlight で「Tadasu」を開くと、ブラウザに画面が出ます。"
    echo "終了は、Dock の Tadasu を右クリックして「終了」です。"
    echo "（ターミナルから使うときは、新しいターミナルで tadasu）"
  else
    echo
    echo "インストールしました。新しいターミナルを開いて tadasu と入力すると、ブラウザに画面が出ます。"
    echo "終了は Ctrl+C です。"
  fi
}

main "$@"  # last line, so that a download cut short runs nothing
