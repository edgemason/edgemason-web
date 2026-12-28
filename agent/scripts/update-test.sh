#!/usr/bin/env bash
# The self-update on macOS and Linux (CI), with a space in the home folder: an
# old agent updates itself, runs a real scan on the new version, and the link
# still starts the agent afterwards.
# Usage: update-test.sh <folder with update/ and stubs/>
# It changes this user account, so only run it on a throwaway one.
set -euo pipefail

dist="$(cd "$1" && pwd)"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
os=linux
[ "$(uname -s)" != Darwin ] || os=darwin

# macOS would otherwise still know the app install-test.sh made.
if [ "$os" = darwin ] && [ -d "$HOME/Applications/EdgeMason.app" ]; then
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
    -u "$HOME/Applications/EdgeMason.app"
  rm -rf "$HOME/Applications/EdgeMason.app"
fi
export PATH="$PATH:$HOME/.local/bin" # where uv is, if it was just installed
unset XDG_CONFIG_HOME XDG_DATA_HOME XDG_BIN_HOME
export HOME="$dist/a home"
rm -rf "$HOME"
agent="$HOME/.local/bin/edgemason-agent"
mkdir -p "$(dirname "$agent")"
cp "$dist/update/old-$os" "$agent"
chmod +x "$agent" "$dist/update/release/agent-v99.0.0/"edgemason-agent-*

log="$dist/update-requests.log"
rm -f "$log"
(cd "$dist/update/release" && exec python3 -m http.server 8932 --bind 127.0.0.1) >/dev/null 2>&1 &
releases=$!
python3 "$repo/agent/scripts/jobserver.py" 8933 99.0.0 "$log" &
jobs=$!
trap 'kill "$releases" "$jobs"' EXIT
for _ in $(seq 1 60); do
  [ -e "$log" ] && curl -fs -o /dev/null http://127.0.0.1:8932/ && break
  sleep 1
done

"$agent" setup-scan --server http://127.0.0.1:8933
url="edgemason-agent://scan?job=42&token=st_AbC-123_xyz"
fixtures="$repo/agent/assets/pipeline/tests/fixtures"
"$agent" scan --model "$fixtures/toy_cifar.onnx" --dataset "$fixtures/toy_dataset.zip" \
  --approve-account ci@example.com "$url"

[ "$("$agent" --version)" = "edgemason-agent 99.0.0" ]
cat "$log"
grep -q "^PUT /api/v1/agent/jobs/42/inputs 99.0.0$" "$log"
# The old agent only asked for the test and reported steps; the new one did all the uploads.
! grep "^PUT" "$log" | grep -vq " 99.0.0$"

# The link leads to the updated agent. A stand-in takes its place to show it.
cp "$dist/stubs/linkstub-$os" "$agent"
chmod +x "$agent"
argv="$(dirname "$agent")/argv.txt"
rm -f "$argv"
if [ "$os" = darwin ]; then
  open "$url"
else
  # Not xdg-open: before xdg-utils 1.2 it cannot handle this home folder.
  gio open "$url"
fi
for _ in $(seq 1 60); do
  [ -f "$argv" ] && break
  sleep 1
done
printf 'scan\n%s\n' "$url" | diff - "$argv"
echo "PASS: self-update on $(uname -s) $(uname -m)"
