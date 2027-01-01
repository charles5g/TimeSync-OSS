#!/bin/bash
set -euo pipefail
ENGINE_DIR=${1:?usage: build_pkg.sh ENGINE_DIR OUTPUT.pkg}
OUTPUT=${2:?usage: build_pkg.sh ENGINE_DIR OUTPUT.pkg [ELECTRON.zip]}
PYTHON=${PYTHON:-python3}
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
base=$(cd "$(dirname "$0")/../.." && pwd)
[ -d "$base/plugin" ] || { echo '缺少仓库 plugin/，无法构建安装包。' >&2; exit 1; }
[ -x "$ENGINE_DIR/timesync" ] || { echo '缺少可执行的 timesync 引擎。' >&2; exit 1; }
payload="$STAGE/payload"
app_args=()
if [ "$#" -ge 3 ]; then app_args+=(--electron-archive "$3"); fi
"$PYTHON" "$base/packaging/build_app.py" darwin-arm64 "$payload/Applications/TimeSync.app" ${app_args[@]+"${app_args[@]}"}
mkdir -p "$payload/Library/Application Support/TimeSync/engine" "$payload/Library/Application Support/Adobe/CEP/extensions/TimeSync"
cp -R "$ENGINE_DIR"/. "$payload/Library/Application Support/TimeSync/engine/"
cp -R "$base/plugin"/. "$payload/Library/Application Support/Adobe/CEP/extensions/TimeSync/"
if [ -d "$base/resolve" ]; then
  dest="$payload/Library/Application Support/Blackmagic Design/DaVinci Resolve/Workflow Integration Plugins/com.timesync.resolve"
  mkdir -p "$dest/ui"
  cp -R "$base/resolve"/. "$dest/"
  cp -R "$base/plugin"/. "$dest/ui/"
else echo '提示：仓库缺少 resolve/，已略过达芬奇插件。'; fi
scripts="$STAGE/scripts"; mkdir -p "$scripts"
cp "$(dirname "$0")/preinstall" "$scripts/preinstall"; cp "$(dirname "$0")/postinstall" "$scripts/postinstall"
chmod +x "$scripts"/*
"$PYTHON" "$base/packaging/verify_minos.py" "$payload"
version=$("$PYTHON" -c 'import json, sys; print(json.load(sys.stdin)["version"])' < "$base/app/package.json")
pkgbuild --root "$payload" --component-plist "$base/packaging/install/components.plist" --scripts "$scripts" --identifier local.timesync.pkg --version "$version" --install-location / "$OUTPUT"
