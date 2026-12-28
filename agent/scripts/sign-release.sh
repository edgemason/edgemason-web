#!/usr/bin/env bash
# Sign a draft release on your own computer, before publishing it.
# Usage: sign-release.sh agent-v<version> <private key file>
#
# The draft is signed only if it is byte for byte what your own checkout builds,
# so whoever can change files on GitHub cannot get them signed.
set -euo pipefail

[ "$#" -eq 2 ] || {
  echo "usage: sign-release.sh agent-v<version> <private key file>" >&2
  exit 2
}
tag="$1"
key="$(realpath "$2")"
agent="$(cd "$(dirname "$0")/.." && pwd)"

fail() {
  echo "$*" >&2
  exit 1
}

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$agent"

draft="$(gh release view "$tag" --json isDraft --jq .isDraft)"
[ "$draft" = true ] || fail "$tag is not a draft. Sign a release before publishing it."

echo "Building $tag from your checkout..."
bash scripts/package-release.sh "$tag" "$tmp/built"
gh release download "$tag" --dir "$tmp/draft"

# A signature from an earlier run is replaced.
rm -f "$tmp/draft/SHA256SUMS.sig"
diff -rq "$tmp/built" "$tmp/draft" ||
  fail "The draft differs from what your checkout builds. Nothing was signed. Check out the tag $tag with the same Go version; if it still differs, do not publish."

go run ./cmd/releasetool sign "$key" "$tmp/built/SHA256SUMS"
gh release upload "$tag" "$tmp/built/SHA256SUMS.sig" --clobber

echo "Checking what is now on GitHub..."
gh release download "$tag" --dir "$tmp/check"
(cd "$tmp/check" && sha256sum --check --quiet SHA256SUMS)
go run ./cmd/releasetool verify "$tmp/check/SHA256SUMS"

echo "The signature verifies. To publish:"
echo "  gh release edit $tag --draft=false"
