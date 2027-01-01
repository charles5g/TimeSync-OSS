#!/bin/bash
# CEP exposes a process handle, but no exit status. Only publish numeric status.
set -u
status_file=$1
engine=$2
shift 2
publish() {
  (set -o noclobber; printf '%s\n' "$1" > "$status_file")
}
if [[ ! -f "$engine" ]]; then publish 127; exit 127; fi
if [[ ! -x "$engine" ]]; then publish 126; exit 126; fi
"$engine" "$@" >/dev/null 2>&1 &
pid=$!
stop() {
  kill -TERM "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null
  publish 143
  exit 143
}
trap stop TERM INT HUP
wait "$pid" 2>/dev/null
code=$?
publish "$code"
exit "$code"
