#!/bin/sh
# Installs the EdgeMason agent for the current user. Run it again to upgrade.
#   curl -fsSL <release>/install.sh | sh -s -- "<server address>"
set -eu

VERSION="0.1.0"
# EDGEMASON_RELEASE_URL is for testing a release before it is published.
RELEASE="${EDGEMASON_RELEASE_URL:-https://github.com/edgemason/edgemason-web/releases/download/agent-v$VERSION}"
SUPPORTED="EdgeMason runs on Windows x64, macOS 14 or newer on Apple Silicon, and Linux x64 or arm64 with glibc 2.28 or newer."

fail() {
  echo "EdgeMason: $*" >&2
  exit 1
}

unsupported() {
  fail "$1 is not supported. $SUPPORTED Nothing was installed."
}

# Prints the release platform of this computer.
platform() {
  os=$(uname -s)
  arch=$(uname -m)
  case "$os" in
    Darwin)
      # A terminal running under Rosetta reports x86_64 on Apple Silicon.
      [ "$arch" = arm64 ] || [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] ||
        unsupported "An Intel Mac"
      macos=$(sw_vers -productVersion)
      [ "${macos%%.*}" -ge 14 ] || unsupported "macOS $macos"
      echo darwin-arm64
      ;;
    Linux)
      case "$arch" in
        x86_64 | amd64) target=linux-amd64 ;;
        aarch64 | arm64) target=linux-arm64 ;;
        *) unsupported "A $arch processor" ;;
      esac
      libc=$(getconf GNU_LIBC_VERSION 2>/dev/null) || unsupported "A Linux without glibc"
      # A 64-bit processor can run a 32-bit system, as some Raspberry Pis do.
      [ "$(getconf LONG_BIT)" = 64 ] || unsupported "A 32-bit system"
      number=${libc#glibc }
      major=${number%%.*}
      minor=${number#*.}
      minor=${minor%%.*}
      [ "$major" -gt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -ge 28 ]; } || unsupported "$libc"
      echo "$target"
      ;;
    *) unsupported "$os" ;;
  esac
}

# Everything runs from main, so that a half-downloaded script does nothing.
main() {
  if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    fail 'give the server address, as in: sh install.sh "https://..."'
  fi
  target=$(platform)
  name="edgemason-agent-$target"

  if command -v sha256sum >/dev/null 2>&1; then
    sha256="sha256sum"
  elif command -v shasum >/dev/null 2>&1; then
    sha256="shasum -a 256"
  else
    fail "sha256sum or shasum is needed to check the download."
  fi

  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  echo "Downloading EdgeMason $VERSION for $target..."
  for file in "$name" SHA256SUMS; do
    curl -fsSL -o "$tmp/$file" "$RELEASE/$file" || fail "could not download $RELEASE/$file"
  done
  want=$(awk -v name="$name" '$2 == name || $2 == "*" name { print $1 }' "$tmp/SHA256SUMS")
  got=$($sha256 "$tmp/$name" | awk '{ print $1 }')
  if [ -z "$want" ] || [ "$want" != "$got" ]; then
    fail "the checksum of $name does not match SHA256SUMS. Nothing was installed."
  fi

  bin="$HOME/.local/bin"
  mkdir -p "$bin"
  # Copy next to the target and rename, so an upgrade can replace a running agent.
  cp "$tmp/$name" "$bin/.edgemason-agent.new"
  chmod 755 "$bin/.edgemason-agent.new"
  mv -f "$bin/.edgemason-agent.new" "$bin/edgemason-agent"
  echo "Installed $bin/edgemason-agent"

  # stdin is this script when it is piped into sh, so setup-scan must not read it.
  "$bin/edgemason-agent" setup-scan --server "$1" </dev/null ||
    fail "setup did not finish. Fix the problem above, then run the install command again."
}

main "$@"
