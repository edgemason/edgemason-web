#!/usr/bin/env bash
# Proof for P10 spec 6.3: on macOS an edgemason-agent:// link can start a plain
# program, with the link as an argument, through a small AppleScript app.
set -euo pipefail

work="$(mktemp -d)"
dir="$work/with space"
mkdir -p "$dir" "$HOME/Applications"

# Stands in for the agent: records its arguments, one per line.
stub="$dir/edgemason-agent"
cat > "$stub" <<'STUB'
#!/bin/sh
out="$(dirname "$0")/argv.txt"
printf '%s\n' "$@" > "$out.tmp"
mv "$out.tmp" "$out"
STUB
chmod +x "$stub"

cat > "$work/handler.applescript" <<APPLESCRIPT
on open location theURL
	do shell script quoted form of "$stub" & " scan " & quoted form of theURL & " > /dev/null 2>&1 &"
end open location
APPLESCRIPT

app="$HOME/Applications/EdgeMason Link Proof.app"
rm -rf "$app"
osacompile -o "$app" "$work/handler.applescript"

plist="$app/Contents/Info.plist"
pb() { /usr/libexec/PlistBuddy -c "$1" "$plist"; }
pb "Add :CFBundleIdentifier string com.edgemason.agent-link-proof" 2>/dev/null ||
  pb "Set :CFBundleIdentifier com.edgemason.agent-link-proof"
pb "Add :LSUIElement bool true"
pb "Add :CFBundleURLTypes array"
pb "Add :CFBundleURLTypes:0 dict"
pb "Add :CFBundleURLTypes:0:CFBundleURLName string EdgeMason"
pb "Add :CFBundleURLTypes:0:CFBundleURLSchemes array"
pb "Add :CFBundleURLTypes:0:CFBundleURLSchemes:0 string edgemason-agent"

# Editing Info.plist breaks the signature osacompile made.
codesign --force --sign - "$app"
codesign --verify --verbose "$app"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app"

wait_for_argv() {
  for _ in $(seq 1 60); do
    [ -f "$dir/argv.txt" ] && return 0
    sleep 1
  done
  echo "FAIL: the program was not started within 60 s" >&2
  return 1
}

# A normal link, twice: the first starts the app cold, the second must work too.
for job in 42 43; do
  url="edgemason-agent://scan?job=$job&token=st_AbC-123_xyz"
  rm -f "$dir/argv.txt"
  open "$url"
  wait_for_argv
  echo "received:"; cat "$dir/argv.txt"
  printf 'scan\n%s\n' "$url" | diff - "$dir/argv.txt"
done

# Shell characters in a link must stay inside one argument and run nothing.
rm -f "$dir/argv.txt"
open "edgemason-agent://scan?job=1&token=a';touch\${IFS}$work/pwned;'"
wait_for_argv
echo "received:"; cat "$dir/argv.txt"
[ "$(wc -l < "$dir/argv.txt")" -eq 2 ]
[ ! -e "$work/pwned" ]

echo "PASS: macOS $(sw_vers -productVersion) $(uname -m)"
