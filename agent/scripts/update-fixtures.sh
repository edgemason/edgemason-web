#!/usr/bin/env bash
# What update-test.sh and update-test.ps1 need (CI): an old agent that downloads
# from this computer, and a signed newer release for it.
# Usage: update-fixtures.sh <private key file> <new output dir>
# The key must be the one built into the agent, so run release-key.sh first.
set -euo pipefail

key="$(realpath "$1")"
mkdir -p "$2"
out="$(cd "$2" && pwd)"
cd "$(dirname "$0")/.."

newer=99.0.0
release="$out/release/agent-v$newer"
mkdir -p "$release"
url="-X main.releaseURL=http://127.0.0.1:8932"
version="-X github.com/MayankDew08/edgemason-web/agent/internal/doctor.AgentVersion=$newer"
for target in linux-amd64 darwin-arm64 windows-amd64; do
  goos="${target%-*}" goarch="${target#*-}" ext=""
  [ "$goos" != windows ] || ext=.exe
  CGO_ENABLED=0 GOOS="$goos" GOARCH="$goarch" go build -ldflags "$url" -o "$out/old-$goos$ext" ./cmd/edgemason-agent
  CGO_ENABLED=0 GOOS="$goos" GOARCH="$goarch" go build -ldflags "$url $version" \
    -o "$release/edgemason-agent-$target$ext" ./cmd/edgemason-agent
done
echo "$newer" >"$release/VERSION"
(cd "$release" && sha256sum -- edgemason-agent-* VERSION >SHA256SUMS)
go run ./cmd/releasetool sign "$key" "$release/SHA256SUMS"
