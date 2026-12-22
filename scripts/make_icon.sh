#!/bin/sh
# Makes backend/app/assets/Tadasu.icns (the icon of the Mac launcher app, see app/mac_app.py)
# from design/icons/b-tadasu-kanji-macos.svg. Needs macOS and Google Chrome (to draw the SVG).
# Run it again after changing the SVG and commit the result.
set -eu
cd "$(dirname "$0")/.."

CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
SVG="$PWD/design/icons/b-tadasu-kanji-macos.svg"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/Tadasu.iconset"
printf '<html><body style="margin:0"><img src="file://%s" style="width:100vw;height:100vh;display:block"></body></html>' \
  "$SVG" > "$WORK/page.html"

for size in 16 32 64 128 256 512 1024; do
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --default-background-color=00000000 \
    --window-size="$size,$size" --screenshot="$WORK/$size.png" "file://$WORK/page.html" >/dev/null 2>&1
done
for pair in 16x16:16 16x16@2x:32 32x32:32 32x32@2x:64 128x128:128 128x128@2x:256 \
  256x256:256 256x256@2x:512 512x512:512 512x512@2x:1024; do
  cp "$WORK/${pair#*:}.png" "$WORK/Tadasu.iconset/icon_${pair%:*}.png"
done
mkdir -p backend/app/assets
iconutil -c icns "$WORK/Tadasu.iconset" -o backend/app/assets/Tadasu.icns
ls -l backend/app/assets/Tadasu.icns
