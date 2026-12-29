package main

import (
	"io"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

// builtIn sets the public key this build trusts.
func builtIn(t *testing.T, key string) {
	t.Helper()
	old := signing.PublicKey
	signing.PublicKey = key
	t.Cleanup(func() { signing.PublicKey = old })
}

func tool(args ...string) error { return run(args, io.Discard) }

// newKey runs keygen and returns the private key file and the public key that
// was written into the source file.
func newKey(t *testing.T) (string, string) {
	t.Helper()
	builtIn(t, "")
	dir := t.TempDir()
	private, source := filepath.Join(dir, "release.key"), filepath.Join(dir, "key.go")
	if err := tool("keygen", private, source); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(source)
	if err != nil {
		t.Fatal(err)
	}
	match := regexp.MustCompile(`(?m)^var PublicKey = "([^"]+)"$`).FindSubmatch(data)
	if match == nil {
		t.Fatalf("no public key in %s", data)
	}
	return private, string(match[1])
}

func checksumFile(t *testing.T) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "SHA256SUMS")
	if err := os.WriteFile(path, []byte("0f0f  edgemason-agent-linux-amd64\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestSignAddsASignatureThatVerifies(t *testing.T) {
	private, public := newKey(t)
	builtIn(t, public)
	sums := checksumFile(t)

	if err := tool("sign", private, sums); err != nil {
		t.Fatal(err)
	}
	if err := tool("verify", sums); err != nil {
		t.Fatal(err)
	}

	if err := os.WriteFile(sums, []byte("changed"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := tool("verify", sums); err == nil {
		t.Fatal("a changed checksum file verified")
	}
}

func TestVerifyFailsWithoutASignature(t *testing.T) {
	_, public := newKey(t)
	builtIn(t, public)

	if err := tool("verify", checksumFile(t)); err == nil {
		t.Fatal("verified")
	}
}

func TestSignRefusesAKeyTheAgentsDoNotTrust(t *testing.T) {
	private, _ := newKey(t)
	_, otherPublic := newKey(t)
	builtIn(t, otherPublic)
	sums := checksumFile(t)

	if err := tool("sign", private, sums); err == nil {
		t.Fatal("signed with the wrong key")
	}
	if _, err := os.Stat(sums + ".sig"); !os.IsNotExist(err) {
		t.Fatalf("a signature was left behind: %v", err)
	}
}

func TestCheckKeyNeedsABuiltInKey(t *testing.T) {
	_, public := newKey(t)

	builtIn(t, "")
	if err := tool("check-key"); err == nil {
		t.Fatal("an empty key passed")
	}
	builtIn(t, public)
	if err := tool("check-key"); err != nil {
		t.Fatal(err)
	}
}

func TestKeygenProtectsThePrivateKey(t *testing.T) {
	private, public := newKey(t)
	if runtime.GOOS != "windows" {
		info, err := os.Stat(private)
		if err != nil {
			t.Fatal(err)
		}
		if info.Mode().Perm() != 0o600 {
			t.Fatalf("mode %v", info.Mode().Perm())
		}
	}
	source := filepath.Join(t.TempDir(), "key.go")

	// An existing key file is never overwritten.
	before, _ := os.ReadFile(private)
	if err := tool("keygen", private, source); err == nil {
		t.Fatal("overwrote the private key")
	}
	if after, _ := os.ReadFile(private); string(after) != string(before) {
		t.Fatal("the private key changed")
	}

	// Installed agents only trust the built-in key, so replacing it is explicit.
	builtIn(t, public)
	other := filepath.Join(t.TempDir(), "new.key")
	err := tool("keygen", other, source)
	if err == nil || !strings.Contains(err.Error(), "-replace") {
		t.Fatalf("err = %v", err)
	}
	if err := tool("keygen", "-replace", other, source); err != nil {
		t.Fatal(err)
	}
}
