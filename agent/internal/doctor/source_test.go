package doctor

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func writeFixtureFile(t *testing.T, dir, name, content string) {
	t.Helper()
	path := filepath.Join(dir, name)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatalf("mkdir %s: %v", path, err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatalf("write %s: %v", path, err)
	}
}

func TestFakeSourceReadFileMirrorsOSPaths(t *testing.T) {
	dir := t.TempDir()
	writeFixtureFile(t, dir, "proc/cpuinfo", "processor\t: 0\n")
	writeFixtureFile(t, dir, "proc/device-tree/model", "Pi\x00")
	src := FakeSource{Dir: dir}

	got, err := src.ReadFile("/proc/cpuinfo")
	if err != nil {
		t.Fatalf("ReadFile: %v", err)
	}
	if string(got) != "processor\t: 0\n" {
		t.Fatalf("ReadFile = %q", got)
	}
	got, err = src.ReadFile("/proc/device-tree/model")
	if err != nil || string(got) != "Pi\x00" {
		t.Fatalf("model = %q, %v", got, err)
	}
	if _, err := src.ReadFile("/proc/missing"); err == nil {
		t.Fatal("missing file must return an error")
	}
	if _, err := src.ReadFile("/../etc/passwd"); err == nil {
		t.Fatal("path traversal must be rejected")
	}
}

func TestFakeSourceCommands(t *testing.T) {
	dir := t.TempDir()
	writeFixtureFile(t, dir, "commands.json", `{
		"dpkg --print-architecture": {"stdout": "arm64\n"},
		"vcgencmd measure_temp": {"error": "executable file not found"},
		"getconf LONG_BIT": {"stdout": "64\n", "error": "both fields is a fixture error"}
	}`)
	src := FakeSource{Dir: dir}
	ctx := context.Background()

	out, err := src.Run(ctx, "dpkg", "--print-architecture")
	if err != nil || string(out) != "arm64\n" {
		t.Fatalf("dpkg = %q, %v", out, err)
	}
	if _, err := src.Run(ctx, "vcgencmd", "measure_temp"); err == nil {
		t.Fatal("command with error must fail")
	}
	if _, err := src.Run(ctx, "getconf", "LONG_BIT"); err == nil {
		t.Fatal("command with both stdout and error must fail")
	}
	if _, err := src.Run(ctx, "unknown", "arg"); err == nil {
		t.Fatal("unlisted command must fail")
	}
}

func TestFakeSourceUnameStatfsHostname(t *testing.T) {
	dir := t.TempDir()
	writeFixtureFile(t, dir, "uname.json", `{"machine":"aarch64","release":"6.6.51","hostname":"raspberrypi"}`)
	writeFixtureFile(t, dir, "statfs.json", `{"bavail":1000000,"bsize":4096}`)
	src := FakeSource{Dir: dir}

	u, err := src.Uname()
	if err != nil || u.Machine != "aarch64" || u.Release != "6.6.51" {
		t.Fatalf("Uname = %+v, %v", u, err)
	}
	h, err := src.Hostname()
	if err != nil || h != "raspberrypi" {
		t.Fatalf("Hostname = %q, %v", h, err)
	}
	s, err := src.Statfs("/anything")
	if err != nil || s.Bavail != 1000000 || s.Bsize != 4096 {
		t.Fatalf("Statfs = %+v, %v", s, err)
	}

	empty := t.TempDir()
	writeFixtureFile(t, empty, "uname.json", `{"machine":"aarch64","release":"6.6.51","hostname_error":"hostname unavailable"}`)
	emptySrc := FakeSource{Dir: empty}
	if _, err := emptySrc.Hostname(); err == nil {
		t.Fatal("hostname_error in fixture must fail")
	}
}

func TestFakeSourceMissingConfig(t *testing.T) {
	src := FakeSource{Dir: t.TempDir()}
	if _, err := src.Uname(); err == nil {
		t.Fatal("missing uname.json must fail")
	}
	if _, err := src.Run(context.Background(), "dpkg"); err == nil {
		t.Fatal("missing commands.json must fail")
	}
	if _, err := src.Statfs("/"); err == nil {
		t.Fatal("missing statfs.json must fail")
	}
}

func TestFixtureCommandsHonourContextCancellation(t *testing.T) {
	dir := t.TempDir()
	writeFixtureFile(t, dir, "commands.json", `{"slow command": {"stdout": "ok"}}`)
	src := FakeSource{Dir: dir}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := src.Run(ctx, "slow", "command"); !strings.Contains(err.Error(), "context canceled") {
		t.Fatalf("cancelled context error = %v", err)
	}
}
