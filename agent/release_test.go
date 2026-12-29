// Tests publishing a release as the maintainer does it: the release workflow
// packages a draft, and sign-release.sh signs it on the maintainer's computer.
package agent_test

import (
	"crypto/sha256"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

var tag = "agent-v" + doctor.AgentVersion

// fakeGH stands in for the GitHub CLI. The release is the folder $RELEASE.
const fakeGH = `#!/bin/sh
case "$1 $2" in
  "release view") cat "$RELEASE.draft" ;;
  "release download") while [ "$1" != --dir ]; do shift; done; mkdir -p "$2"; cp "$RELEASE"/* "$2"/ ;;
  "release upload") cp "$4" "$RELEASE"/ ;;
  *) echo "unexpected: gh $*" >&2; exit 1 ;;
esac
`

// checkout is a copy of the agent's source, so that a test can give it a key.
func checkout(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "agent")
	if err := os.CopyFS(dir, os.DirFS(".")); err != nil {
		t.Fatal(err)
	}
	return dir
}

func script(dir, name string, env []string, args ...string) (string, error) {
	cmd := exec.Command("bash", append([]string{filepath.Join(dir, "scripts", name)}, args...)...)
	cmd.Env = append(os.Environ(), env...)
	out, err := cmd.CombinedOutput()
	return string(out), err
}

// draft is a release that was packaged but not yet signed, with the maintainer's
// checkout and key.
type draft struct {
	t                  *testing.T
	source, key, files string
	env                []string
}

func newDraft(t *testing.T) *draft {
	t.Helper()
	if runtime.GOOS != "linux" {
		t.Skip("releases are packaged and signed on Linux")
	}
	d := &draft{t: t, source: checkout(t), key: filepath.Join(t.TempDir(), "release.key"),
		files: filepath.Join(t.TempDir(), "release")}
	if out, err := script(d.source, "release-key.sh", nil, "-replace", d.key); err != nil {
		t.Fatalf("release-key.sh: %v: %s", err, out)
	}

	// GitHub builds the draft from another copy of the same source and locale.
	ci := checkout(t)
	write(t, filepath.Join(ci, "internal", "signing", "key.go"), read(t, filepath.Join(d.source, "internal", "signing", "key.go")))
	if out, err := script(ci, "package-release.sh", []string{"LC_ALL=en_US.UTF-8"}, tag, d.files); err != nil {
		t.Fatalf("package-release.sh: %v: %s", err, out)
	}
	d.isDraft(true)

	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "gh"), []byte(fakeGH), 0o755); err != nil {
		t.Fatal(err)
	}
	d.env = []string{"PATH=" + bin + string(os.PathListSeparator) + os.Getenv("PATH"), "RELEASE=" + d.files, "LC_ALL=C"}
	return d
}

func write(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}
}

func (d *draft) isDraft(yes bool) { write(d.t, d.files+".draft", fmt.Appendf(nil, "%t\n", yes)) }

func (d *draft) sign() (string, error) {
	return script(d.source, "sign-release.sh", d.env, tag, d.key)
}

func (d *draft) assertNotSigned(out string, err error, want string) {
	d.t.Helper()
	if err == nil || !strings.Contains(out, want) {
		d.t.Fatalf("err = %v, want %q in output: %s", err, want, out)
	}
	if _, err := os.Stat(filepath.Join(d.files, "SHA256SUMS.sig")); !os.IsNotExist(err) {
		d.t.Fatalf("a signature was added: %v", err)
	}
}

// tamper changes one asset and its line in SHA256SUMS, as someone holding the
// GitHub account could.
func (d *draft) tamper(name string) {
	d.t.Helper()
	path := filepath.Join(d.files, name)
	old := fmt.Sprintf("%x", sha256.Sum256(read(d.t, path)))
	write(d.t, path, []byte("tampered"))
	sums := filepath.Join(d.files, "SHA256SUMS")
	replaced := strings.Replace(string(read(d.t, sums)), old, fmt.Sprintf("%x", sha256.Sum256([]byte("tampered"))), 1)
	write(d.t, sums, []byte(replaced))
}

func TestAReleaseWithoutASigningKeyIsNotBuilt(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("releases are packaged and signed on Linux")
	}
	source := checkout(t)
	write(t, filepath.Join(source, "internal", "signing", "key.go"), []byte("package signing\n\nvar PublicKey = \"\"\n"))
	out := filepath.Join(t.TempDir(), "release")

	log, err := script(source, "package-release.sh", nil, tag, out)
	if err == nil || !strings.Contains(log, "release-key.sh") {
		t.Fatalf("err = %v, output = %s", err, log)
	}
	if entries, _ := os.ReadDir(out); len(entries) != 0 {
		t.Fatalf("built %v", entries)
	}
}

func TestSigningADraftAddsASignatureThatVerifies(t *testing.T) {
	d := newDraft(t)

	out, err := d.sign()
	if err != nil {
		t.Fatalf("sign-release.sh: %v: %s", err, out)
	}

	public := regexp.MustCompile(`PublicKey = "([^"]+)"`).
		FindSubmatch(read(t, filepath.Join(d.source, "internal", "signing", "key.go")))
	sums := read(t, filepath.Join(d.files, "SHA256SUMS"))
	if err := signing.Verify(string(public[1]), sums, read(t, filepath.Join(d.files, "SHA256SUMS.sig"))); err != nil {
		t.Fatal(err)
	}
	// The signed file names the version, so an old release can't pose as a new one.
	version := read(t, filepath.Join(d.files, "VERSION"))
	if string(version) != doctor.AgentVersion+"\n" ||
		!strings.Contains(string(sums), fmt.Sprintf("%x  VERSION\n", sha256.Sum256(version))) {
		t.Fatalf("VERSION %q is not signed: %s", version, sums)
	}
	if !strings.Contains(out, "gh release edit "+tag+" --draft=false") {
		t.Fatalf("no publish command in %s", out)
	}
}

func TestSigningRefusesADraftThatDiffersFromTheSource(t *testing.T) {
	t.Run("changed binary", func(t *testing.T) {
		d := newDraft(t)
		d.tamper("edgemason-agent-linux-amd64")
		out, err := d.sign()
		d.assertNotSigned(out, err, "edgemason-agent-linux-amd64")
	})
	t.Run("added file", func(t *testing.T) {
		d := newDraft(t)
		write(t, filepath.Join(d.files, "extra.exe"), []byte("x"))
		out, err := d.sign()
		d.assertNotSigned(out, err, "extra.exe")
	})
	t.Run("already published", func(t *testing.T) {
		d := newDraft(t)
		d.isDraft(false)
		out, err := d.sign()
		d.assertNotSigned(out, err, "not a draft")
	})
}
