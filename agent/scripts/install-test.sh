#!/usr/bin/env bash
# I1 on macOS and Linux (CI): install from a release folder, then open a link.
# Usage: install-test.sh <folder with release/ and stubs/>
# It changes this user account, so only run it on a throwaway one.
set -euo pipefail

dist="$(cd "$1" && pwd)"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
base="http://127.0.0.1:8931"

(cd "$dist/release" && exec python3 -m http.server 8931 --bind 127.0.0.1) >/dev/null 2>&1 &
server=$!
trap 'kill "$server"' EXIT
for _ in $(seq 1 30); do
  curl -fs -o /dev/null "$base/install.sh" && break
  sleep 1
done

command -v uv || echo "uv is not installed: setup-scan has to install it"
# The website's command, twice: the second run is an upgrade.
for _ in 1 2; do
  curl -fsSL "$base/install.sh" | EDGEMASON_RELEASE_URL="$base" sh -s -- "http://localhost:8000"
done

agent="$HOME/.local/bin/edgemason-agent"
data="$HOME/.local/share/edgemason"
"$agent" --version
version="$("$agent" --version | awk '{ print $2 }')"
grep -q '"http://localhost:8000"' "$HOME/.config/edgemason/scan.json"

# The environment is ready: the pipeline runs in it and reads a model.
fixtures="$repo/agent/assets/pipeline/tests/fixtures"
env="$data/versions/$version"
(cd "$env/pipeline" && "$env/venv/bin/python3" -m edgemason_pipeline.driver --check-only \
  --model "$fixtures/toy_cifar.onnx" --dataset "$fixtures/toy_dataset.zip" \
  --preprocess-mode imagenet_meanstd --work-dir "$data/i1" --log-file "$data/i1.log") |
  tee "$data/i1.out"
grep -q '"type": "done"' "$data/i1.out"

# A stand-in takes the agent's place for a while: it records exactly what the link
# started it with.
os=linux
[ "$(uname -s)" != Darwin ] || os=darwin
cp "$agent" "$dist/real-agent"
rm -f "$agent"
cp "$dist/stubs/linkstub-$os" "$agent"
chmod +x "$agent"
argv="$(dirname "$agent")/argv.txt"

wait_for_argv() {
  for _ in $(seq 1 60); do
    [ -f "$argv" ] && return 0
    sleep 1
  done
  echo "FAIL: the link did not start the agent within 60 s" >&2
  return 1
}

# opens <command...>: opens a link and checks the arguments the agent got.
opens() {
  local url="edgemason-agent://scan?job=42&token=st_AbC-123_xyz"
  rm -f "$argv"
  "$@" "$url"
  wait_for_argv
  echo "$* started the agent with:"
  cat "$argv"
  printf 'scan\n%s\n' "$url" | diff - "$argv"
}

if [ "$os" = darwin ]; then
  opens open # starts the app cold
  opens open # and again
  # Shell characters in a link must stay inside one argument and run nothing.
  rm -f "$argv"
  open "edgemason-agent://scan?job=1&token=a';touch\${IFS}$data/pwned;'"
  wait_for_argv
  cat "$argv"
  [ "$(wc -l <"$argv")" -eq 2 ]
  [ ! -e "$data/pwned" ]
else
  command -v xdg-open >/dev/null || sudo apt-get install -y xdg-utils
  # xdg-open only looks up link handlers when there seems to be a screen.
  export DISPLAY="${DISPLAY:-:99}"
  xdg-open --version
  opens gio open
  opens xdg-open
fi
# The real agent again: a link makes it ask the server it was installed for,
# with the link's token.
rm -f "$agent"
cp "$dist/real-agent" "$agent"
log="$dist/requests.log"
rm -f "$log"
python3 "$repo/agent/scripts/recordserver.py" "$log" &
record=$!
trap 'kill "$server" "$record"; pkill -f "$agent scan" || true' EXIT
# A link opened before the server listens gets no answer, and the agent does not
# ask again.
for _ in $(seq 1 60); do
  [ -e "$log" ] && break
  sleep 1
done
[ -e "$log" ] || { echo "FAIL: the recording server is not listening after 60 s" >&2; exit 1; }
url="edgemason-agent://scan?job=42&token=st_AbC-123_xyz"
if [ "$os" = darwin ]; then open "$url"; else xdg-open "$url"; fi
for _ in $(seq 1 60); do
  [ -s "$log" ] && break
  sleep 1
done
if [ ! -s "$log" ]; then
  echo "FAIL: no request within 60 s of opening the link" >&2
  lsof -nP -iTCP:8000 >&2 || true
  ps -axo pid,ppid,etime,command | grep -Ei 'edgemason|recordserver|osascript' >&2 || true
fi
cat "$log"
grep -qx "GET /api/v1/agent/jobs/42 Bearer st_AbC-123_xyz" "$log"
echo "PASS: I1 on $(uname -s) $(uname -m)"
