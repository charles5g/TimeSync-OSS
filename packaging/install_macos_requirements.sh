#!/usr/bin/env bash
set -euo pipefail
base=$(cd "$(dirname "$0")" && pwd)
python_bin=${PYTHON:-python3}
wheel_dir=$(mktemp -d)
trap 'rm -rf "$wheel_dir"' EXIT
# A native pip resolution on a newer macOS can select Accelerate wheels tagged
# macosx_14_0. Restrict these two pinned dependencies to the OpenBLAS builds.
awk '/^(numpy|scipy)==/' "$base/requirements.txt" > "$wheel_dir/requirements.txt"
"$python_bin" -m pip download --no-cache-dir --platform macosx_12_0_arm64 \
  --only-binary=:all: --no-deps -r "$wheel_dir/requirements.txt" -d "$wheel_dir"
"$python_bin" -m pip install --no-cache-dir --force-reinstall --no-deps "$wheel_dir"/*.whl
"$python_bin" -m pip install --no-cache-dir -r "$base/requirements.txt"
