#!/usr/bin/env bash
# Build CGO-free agent binaries.
# Usage: build.sh <output dir> [target...]   (no targets: every released one)
set -euo pipefail

mkdir -p "$1"
out="$(cd "$1" && pwd)"
shift
[ "$#" -gt 0 ] || set -- windows-amd64 darwin-arm64 linux-amd64 linux-arm64 linux-armv6

cd "$(dirname "$0")/.."
# -trimpath and -buildvcs=false: sign-release.sh rebuilds a release byte for byte.
for target in "$@"; do
  goos="${target%-*}" goarch="${target#*-}" goarm="" ext=""
  [ "$goarch" != armv6 ] || { goarch=arm goarm=6; }
  [ "$goos" != windows ] || ext=.exe
  CGO_ENABLED=0 GOOS="$goos" GOARCH="$goarch" GOARM="$goarm" \
    go build -trimpath -buildvcs=false -o "$out/edgemason-agent-$target$ext" ./cmd/edgemason-agent
done
