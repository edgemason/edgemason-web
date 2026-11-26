package doctor

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

var acceptanceFixtures = []string{
	"pi5-64-healthy",
	"pi5-32bit-os",
	"pi4-64-no-asimddp",
	"pi-zero-armv6",
	"pi3-32bit-kernel",
	"non-pi-arm64",
	"undervoltage",
	"thermal-throttling",
	"vcgencmd-missing",
	"dpkg-getconf-missing",
}

func fixtureDir(name string) string {
	return filepath.Join("testdata", "fixtures", name)
}

func TestAcceptanceFixturesAreSyntheticAndComplete(t *testing.T) {
	for _, name := range acceptanceFixtures {
		t.Run(name, func(t *testing.T) {
			dir := fixtureDir(name)
			source, err := os.ReadFile(filepath.Join(dir, "SOURCE.md"))
			if err != nil {
				t.Fatalf("SOURCE.md: %v", err)
			}
			if !strings.Contains(string(source), "SYNTHETIC") {
				t.Fatalf("SOURCE.md must mark the fixture SYNTHETIC, got %q", source)
			}
			for _, rel := range []string{
				"proc/device-tree/model", "proc/meminfo", "proc/cpuinfo",
				"etc/os-release", "commands.json", "uname.json", "statfs.json",
			} {
				if _, err := os.Stat(filepath.Join(dir, rel)); err != nil {
					t.Errorf("%s: %v", rel, err)
				}
			}
			model, err := os.ReadFile(filepath.Join(dir, "proc/device-tree/model"))
			if err != nil || len(model) == 0 || model[len(model)-1] != 0 {
				t.Fatalf("device-tree model must end with a NUL byte: %q, %v", model, err)
			}
		})
	}
}

func TestFakeSourceServesAcceptanceFixtures(t *testing.T) {
	for _, name := range acceptanceFixtures {
		t.Run(name, func(t *testing.T) {
			src := FakeSource{Dir: fixtureDir(name)}
			if _, err := src.ReadFile("/proc/cpuinfo"); err != nil {
				t.Errorf("cpuinfo: %v", err)
			}
			if _, err := src.Uname(); err != nil {
				t.Errorf("uname: %v", err)
			}
			if _, err := src.Statfs("/"); err != nil {
				t.Errorf("statfs: %v", err)
			}
			if _, err := src.Hostname(); err != nil {
				t.Errorf("hostname: %v", err)
			}
			_, err := src.Run(context.Background(), "dpkg", "--print-architecture")
			if name == "dpkg-getconf-missing" {
				if err == nil {
					t.Error("dpkg must fail in the dpkg-getconf-missing fixture")
				}
			} else if err != nil {
				t.Errorf("dpkg: %v", err)
			}
		})
	}
}
