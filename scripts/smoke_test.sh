#!/bin/sh
# Installs what scripts/build_release.sh made into release/ with release/install.sh, the way a
# user would, but into a throwaway home folder, then starts it and asks the page and the API.
# Touches nothing of the real installation, settings or ~/Applications.
set -eu
cd "$(dirname "$0")/.."
# A free port: whatever answers on a fixed one could pass for Tadasu
PORT="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"

WORK="$(mktemp -d)"
SERVER=""
cleanup() {
  [ -z "$SERVER" ] || kill "$SERVER" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

# uv's own cache and Pythons stay where they are, so a second run is quick
UV_CACHE_DIR="$(uv cache dir)" UV_PYTHON_INSTALL_DIR="$(uv python dir)" \
  HOME="$WORK/home" UV_TOOL_DIR="$WORK/tools" UV_TOOL_BIN_DIR="$WORK/bin" \
  TADASU_RELEASE_URL="$PWD/release" sh release/install.sh
if [ "$(uname -s)" = "Darwin" ]; then
  test -f "$WORK/home/Applications/Tadasu.app/Contents/Resources/applet.icns"
  codesign --verify --strict "$WORK/home/Applications/Tadasu.app"
fi

TADASU_HOME="$WORK/data" "$WORK/bin/tadasu" --no-browser --port "$PORT" > "$WORK/log" 2>&1 &
SERVER=$!
for _ in $(seq 120); do
  curl -fs "http://localhost:$PORT/api/health" | grep -q '"code"' && break
  kill -0 "$SERVER" 2>/dev/null || { cat "$WORK/log"; exit 1; }
  sleep 0.5
done
curl -fsS "http://localhost:$PORT/api/health" | grep -q '"code"' || { cat "$WORK/log"; exit 1; }
curl -fsS "http://localhost:$PORT/" | grep -q '<div id="root">' || { echo "画面が返りません" >&2; exit 1; }
curl -fsS "http://localhost:$PORT/api/diagnostics" > /dev/null
test -d "$WORK/data"  # TADASU_HOME was used, not the real folder
echo "OK: インストール・起動・画面・API"
