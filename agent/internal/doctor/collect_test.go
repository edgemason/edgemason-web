package doctor

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestCollectHealthyFixture(t *testing.T) {
	f := Collect(FakeSource{Dir: fixtureDir("pi5-64-healthy")})
	if f.CollectedAt == "" {
		t.Fatal("collected_at is empty")
	}
	if f.Device.Model == nil || *f.Device.Model != "Raspberry Pi 5 Model B Rev 1.0" {
		t.Fatalf("model = %v", f.Device.Model)
	}
	if f.Device.Hostname == nil || *f.Device.Hostname != "raspberrypi" {
		t.Fatalf("hostname = %v", f.Device.Hostname)
	}
	if f.Device.RamMB == nil || *f.Device.RamMB != 8064 {
		t.Fatalf("ram = %v", f.Device.RamMB)
	}
	if f.Device.RamAvailableMB == nil || *f.Device.RamAvailableMB != 7100 {
		t.Fatalf("available = %v", f.Device.RamAvailableMB)
	}
	if f.Device.DiskFreeMB == nil || *f.Device.DiskFreeMB != 52000 {
		t.Fatalf("disk = %v", f.Device.DiskFreeMB)
	}
	if f.OS.ID == nil || *f.OS.ID != "debian" || f.OS.VersionCodename == nil || *f.OS.VersionCodename != "bookworm" {
		t.Fatalf("os = %+v", f.OS)
	}
	if f.OS.UserlandArch == nil || *f.OS.UserlandArch != "arm64" {
		t.Fatalf("userland = %v", f.OS.UserlandArch)
	}
	if f.OS.KernelArch == nil || *f.OS.KernelArch != "aarch64" {
		t.Fatalf("kernel arch = %v", f.OS.KernelArch)
	}
	if f.CPU.Cores == nil || *f.CPU.Cores != 4 || f.CPU.Part == nil || *f.CPU.Part != "0xd0b" {
		t.Fatalf("cpu = %+v", f.CPU)
	}
	if f.CPU.Features == nil || !contains(*f.CPU.Features, "asimddp") {
		t.Fatalf("features = %v", f.CPU.Features)
	}
	if f.Thermal.TempC == nil || *f.Thermal.TempC != 48.2 {
		t.Fatalf("temp = %v", f.Thermal.TempC)
	}
	if f.Thermal.ThrottledNow == nil || *f.Thermal.ThrottledNow {
		t.Fatalf("throttled_now = %v", f.Thermal.ThrottledNow)
	}
	if f.Thermal.Source == nil || *f.Thermal.Source != "vcgencmd" {
		t.Fatalf("source = %v", f.Thermal.Source)
	}
	if len(f.CheckErrors) != 0 {
		t.Fatalf("check errors = %+v", f.CheckErrors)
	}
}

func TestCollectFallbacksAndFailedChecks(t *testing.T) {
	t.Run("vcgencmd missing uses sysfs temperature", func(t *testing.T) {
		f := Collect(FakeSource{Dir: fixtureDir("vcgencmd-missing")})
		if f.Thermal.TempC == nil || *f.Thermal.TempC != 48.2 {
			t.Fatalf("temp = %v", f.Thermal.TempC)
		}
		if f.Thermal.ThrottledRaw != nil || f.Thermal.ThrottledNow != nil {
			t.Fatalf("throttle facts should be null: %+v", f.Thermal)
		}
		if f.Thermal.Source == nil || *f.Thermal.Source != "sysfs" {
			t.Fatalf("source = %v", f.Thermal.Source)
		}
		if len(f.CheckErrors) != 2 {
			t.Fatalf("check errors = %+v", f.CheckErrors)
		}
	})
	t.Run("dpkg and getconf missing leave userland null", func(t *testing.T) {
		f := Collect(FakeSource{Dir: fixtureDir("dpkg-getconf-missing")})
		if f.OS.UserlandArch != nil {
			t.Fatalf("userland = %v", f.OS.UserlandArch)
		}
		if len(f.CheckErrors) != 2 || f.CheckErrors[0].What != "dpkg --print-architecture" {
			t.Fatalf("check errors = %+v", f.CheckErrors)
		}
		if f.Device.Model == nil || f.CPU.Part == nil {
			t.Fatal("a failed command must not stop other checks")
		}
	})
}

func TestCollectDoesNotStopOnMalformedFile(t *testing.T) {
	dir := t.TempDir()
	copyFixtureTree(t, fixtureDir("pi5-64-healthy"), dir)
	if err := os.WriteFile(filepath.Join(dir, "proc", "meminfo"), []byte("nonsense\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	f := Collect(FakeSource{Dir: dir})
	if f.Device.RamMB != nil || f.Device.RamAvailableMB != nil {
		t.Fatalf("ram facts must be null: %+v", f.Device)
	}
	if len(f.CheckErrors) == 0 || f.CheckErrors[0].What != "meminfo" {
		t.Fatalf("check errors = %+v", f.CheckErrors)
	}
	if f.Device.Model == nil || f.OS.UserlandArch == nil || f.CPU.Part == nil {
		t.Fatal("later checks must still run")
	}
}

func TestCollectUsesFixedTimestampAndTwoSecondTimeouts(t *testing.T) {
	src := deadlineCheckingSource{FakeSource{Dir: fixtureDir("pi5-64-healthy")}, t}
	now := time.Date(2026, 11, 26, 10, 0, 0, 0, time.UTC)
	f := collect(src, now)
	if f.CollectedAt != "2026-11-26T10:00:00Z" {
		t.Fatalf("collected_at = %q", f.CollectedAt)
	}
}

func copyFixtureTree(t *testing.T, src, dst string) {
	t.Helper()
	entries, err := os.ReadDir(src)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		in := filepath.Join(src, entry.Name())
		out := filepath.Join(dst, entry.Name())
		if entry.IsDir() {
			if err := os.MkdirAll(out, 0o755); err != nil {
				t.Fatal(err)
			}
			copyFixtureTree(t, in, out)
			continue
		}
		data, err := os.ReadFile(in)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(out, data, 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

type deadlineCheckingSource struct {
	FakeSource
	t *testing.T
}

func (s deadlineCheckingSource) Run(ctx context.Context, name string, args ...string) ([]byte, error) {
	deadline, ok := ctx.Deadline()
	if !ok {
		return nil, errors.New("command context has no deadline")
	}
	remaining := time.Until(deadline)
	if remaining < time.Second || remaining > 2100*time.Millisecond {
		s.t.Errorf("%s %v: timeout = %v, want about 2s", name, args, remaining)
	}
	return s.FakeSource.Run(ctx, name, args...)
}

func TestCheckFailedMessageMentionsWhat(t *testing.T) {
	msg := checkFailedMessage("hostname")
	if !strings.Contains(msg, "hostname") || !strings.HasSuffix(msg, "missing.") {
		t.Fatalf("message = %q", msg)
	}
}
