#!/usr/bin/env bash
# Make the release signing key, once, on your own computer. The private key goes
# into the file you name; the public key into the agent's source, to be committed.
# Usage: release-key.sh [-replace] <new private key file, outside the repository>
set -euo pipefail

[ "$#" -ge 1 ] || {
  echo "usage: release-key.sh [-replace] <new private key file>" >&2
  exit 2
}
flags=()
[ "$1" != -replace ] || {
  flags=(-replace)
  shift
}
key="$(realpath -m "$1")"

cd "$(dirname "$0")/.."
go run ./cmd/releasetool keygen ${flags[@]+"${flags[@]}"} "$key" internal/signing/key.go
