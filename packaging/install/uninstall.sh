#!/bin/bash
set -euo pipefail
ROOT=${TIMESYNC_ROOT:-}; ROOT=${ROOT%/}
user=${INSTALL_USER:-$(/usr/bin/stat -f %Su /dev/console 2>/dev/null || true)}
[ -n "$user" ] && [ "$user" != root ] || { echo '无法确定当前登录用户，卸载失败。' >&2; exit 1; }
home=${INSTALL_HOME:-$(dscl . -read "/Users/$user" NFSHomeDirectory 2>/dev/null | awk '{print $2}')}; [ -n "$home" ] || { echo '无法确定当前登录用户的家目录，卸载失败。' >&2; exit 1; }
rm -rf "$ROOT/Library/Application Support/TimeSync" "$ROOT/Library/Application Support/Adobe/CEP/extensions/TimeSync" "$ROOT/Library/Application Support/Blackmagic Design/DaVinci Resolve/Workflow Integration Plugins/com.timesync.resolve"
app="$ROOT/Applications/TimeSync.app"
if [ ! -L "$app" ] && [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null)" = local.timesync.app ]; then
  rm -rf "$app"
fi
if [ -z "$ROOT" ]; then pkgutil --forget local.timesync.pkg >/dev/null 2>&1 || true; fi
if [ "${1:-}" = --cache ]; then rm -rf "$home/Library/Caches/TimeSync"; fi
