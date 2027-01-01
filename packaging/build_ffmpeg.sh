#!/usr/bin/env bash
set -euo pipefail

# Run with Clang on macOS or in the native x86_64 MinGW shell on Windows.
source_dir="$(cd "$1" && pwd)"
mkdir -p "$2"
out="$(cd "$2" && pwd)"
cd "$source_dir"

options=(
  --disable-gpl --disable-nonfree --disable-version3 --disable-autodetect
  --disable-doc --disable-debug --disable-network --disable-shared --enable-static
  --disable-everything --disable-ffplay --enable-ffmpeg --enable-ffprobe
  --enable-protocol=file,pipe
  --enable-demuxer=aac,ac3,aiff,avi,caf,eac3,flac,mov,mp3,mpegts,mxf,wav
  --enable-parser=aac,ac3,h264,hevc,mpeg4video,mpegaudio,mpegvideo
  --enable-decoder=aac,aac_latm,ac3,adpcm_ima_wav,adpcm_ms,alac,eac3,flac,mp2,mp3,mp3float,opus
  --enable-decoder=pcm_alaw,pcm_bluray,pcm_mulaw,pcm_f32be,pcm_f32le,pcm_f64be,pcm_f64le,pcm_s8,pcm_s16be,pcm_s16be_planar,pcm_s16le,pcm_s16le_planar,pcm_s24be,pcm_s24daud,pcm_s24le,pcm_s24le_planar,pcm_s32be,pcm_s32le,pcm_s32le_planar,pcm_u8
  --enable-encoder=pcm_f32le,pcm_s16le
  --enable-muxer=pcm_f32le,pcm_s16le
  --enable-filter=abuffer,abuffersink,aformat,anull,aresample,atrim,asetpts,pan
)
case "$(uname -s)" in
  Darwin)
    jobs="$(sysctl -n hw.logicalcpu)"; suffix=""
    export MACOSX_DEPLOYMENT_TARGET=13.0
    options+=(--extra-cflags=-mmacosx-version-min=13.0 --extra-ldflags=-mmacosx-version-min=13.0) ;;
  MINGW*|MSYS*) jobs="$(nproc)"; suffix=".exe" ;;
  *) jobs="$(nproc)"; suffix="" ;;
esac
./configure "${options[@]}"
make -j"$jobs" ffmpeg"$suffix" ffprobe"$suffix"
for tool in ffmpeg ffprobe; do
  cp "$tool$suffix" "$out/"
  license="$("$out/$tool$suffix" -L 2>/dev/null)"
  [[ "$license" == *"GNU Lesser General Public"* && "$license" == *"version 2.1"* ]]
done
cp COPYING.LGPLv2.1 "$out/"
{
  printf '%s\n' "FFmpeg is licensed under the GNU LGPL version 2.1 or later."
  printf '%s\n' "Source: https://ffmpeg.org/releases/ffmpeg-8.0.4.tar.xz"
  printf 'Configure parameters:'
  printf ' %s' "${options[@]}"
  printf '\n'
} > "$out/FFmpeg-build.txt"
