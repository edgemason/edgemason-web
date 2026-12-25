#!/usr/bin/env bash
# Put everything a release attaches into one folder.
# Usage: package-release.sh agent-v<version> <new output dir>
set -euo pipefail

tag="$1"
agent="$(cd "$(dirname "$0")/.." && pwd)"

version="$(sed -n 's/^[[:space:]]*AgentVersion[[:space:]]*=[[:space:]]*"\(.*\)".*/\1/p' "$agent/internal/doctor/facts.go")"
if [ -z "$version" ] || [ "$tag" != "agent-v$version" ]; then
  echo "tag $tag does not match AgentVersion \"$version\" (expected agent-v$version)" >&2
  exit 1
fi

mkdir -p "$2"
out="$(cd "$2" && pwd)"
bash "$agent/scripts/build.sh" "$out"

for script in install.sh install.ps1; do
  if [ -f "$agent/$script" ]; then
    cp "$agent/$script" "$out/"
  else
    echo "::warning::agent/$script is missing, so the release will not include it"
  fi
done

cd "$out"
sha256sum -- * > SHA256SUMS
