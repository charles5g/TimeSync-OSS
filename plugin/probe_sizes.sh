#!/bin/bash
# Frame size of every listed video, read from the files themselves.
#   probe_sizes.sh <ffprobe> <list file, one path per line> <output file> [seconds per file] [seconds in all]
# The output appears all at once, as the last step: "<line number> <width> <height>" for each file
# that could be read, then "end". Removing the list file tells the script to give up.
# bash 3.2 and BSD tools only. CEP gives no reliable word on whether a process has ended.
set -u
export LC_ALL=C
ffprobe=$1
list=$2
out=$3
per_file=${4:-20}
in_all=${5:-240}
workers=4
exec >/dev/null 2>&1

count=0
while IFS= read -r line || [[ -n "$line" ]]; do
  files[count]=$line
  count=$((count + 1))
done < "$list"

probe() {   # worker, index
  local raw="$out.$1.raw" file=${files[$2]} pid waited=0 key value width='' height='' turn=''
  [[ "$file" == /* ]] || file="./$file"
  "$ffprobe" -v error -select_streams V:0 \
    -show_entries stream=width,height:stream_tags=rotate:stream_side_data=rotation \
    -of default=noprint_wrappers=1 -i "file:$file" > "$raw" < /dev/null &
  pid=$!
  while kill -0 "$pid"; do
    if [[ $waited -ge $((per_file * 10)) ]]; then
      kill -9 "$pid"
      break
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
  wait "$pid" || return
  while IFS='=' read -r key value; do
    case "$key" in
      width) [[ -n "$width" ]] || width=$value ;;
      height) [[ -n "$height" ]] || height=$value ;;
      rotation|TAG:rotate) [[ -n "$turn" ]] || turn=${value#-} ;;
    esac
  done < "$raw"
  [[ "$width" =~ ^[1-9][0-9]*$ && "$height" =~ ^[1-9][0-9]*$ ]] || return
  case "${turn%%.*}" in
    90|270) printf '%s %s %s\n' $(($2 + 1)) "$height" "$width" ;;
    *) printf '%s %s %s\n' $(($2 + 1)) "$width" "$height" ;;
  esac >> "$out.$1.part"
}

work() {   # worker: every fourth file
  local i=$1
  : > "$out.$1.part"
  while [[ $i -lt $count && $SECONDS -lt $in_all && -e "$list" ]]; do
    probe "$1" "$i"
    i=$((i + workers))
  done
  rm -f "$out.$1.raw"
  [[ -e "$list" ]] || rm -f "$out.$1.part"
}

for ((worker = 0; worker < workers; worker++)); do
  work "$worker" &
done
wait
if [[ -e "$list" ]]; then
  { cat "$out".[0-3].part; printf 'end\n'; } > "$out.tmp"
  mv -f "$out.tmp" "$out"
fi
rm -f "$out".[0-3].part
