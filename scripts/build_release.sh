#!/bin/sh
# Builds what a release needs into release/: the wheel (with the built page inside), the tested
# versions of all dependencies, and the installer. Publishes nothing.
set -eu
cd "$(dirname "$0")/.."

VERSION="$(uv version --short --directory backend)"
WEB=backend/app/web
trap 'rm -rf "$WEB"' EXIT
rm -rf release "$WEB"
mkdir release

(cd frontend && npm ci && npm run build)
cp -R frontend/dist "$WEB"
uv build --directory backend --wheel --out-dir ../release
rm -f release/.gitignore
uv export --directory backend --frozen --no-dev --no-emit-project --no-hashes --quiet \
  --output-file ../release/constraints.txt
sed "s/@VERSION@/$VERSION/" scripts/install.sh > release/install.sh
sed "s/@VERSION@/$VERSION/" scripts/install.ps1 > release/install.ps1

for f in app/web/index.html app/web/licenses.txt licenses/LICENSE; do
  unzip -l "release/tadasu-$VERSION-py3-none-any.whl" | grep -q "$f" || {
    echo "$f が wheel に入っていません。" >&2
    exit 1
  }
done
ls -lh release
