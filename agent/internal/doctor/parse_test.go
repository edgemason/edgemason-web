package doctor

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func readFixtureFile(t *testing.T, scenario, rel string) []byte {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(fixtureDir(scenario), rel))
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func ptr[T any](v T) *T { return &v }

func TestParseMeminfo(t *testing.T) {
	tests := []struct {
		name    string
		input   string
		want    MemInfo
		wantErr bool
	}{
		{"fixture", string(readFixtureFile(t, "pi5-64-healthy", "proc/meminfo")), MemInfo{TotalMB: ptr(8064), AvailableMB: ptr(7100)}, false},
		{"empty", "", MemInfo{}, true},
		{"malformed value", "MemTotal: bananas kB\nMemAvailable: 10 kB\n", MemInfo{AvailableMB: ptr(0)}, true},
		{"missing available", "MemTotal: 1024 kB\n", MemInfo{TotalMB: ptr(1)}, false},
		{"no units", "MemTotal: 1024\n", MemInfo{}, true},
		{"negative", "MemTotal: -1 kB\n", MemInfo{}, true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := parseMeminfo([]byte(tt.input))
			if (err != nil) != tt.wantErr {
				t.Fatalf("error = %v, wantErr %v", err, tt.wantErr)
			}
			if !reflect.DeepEqual(got, tt.want) {
				t.Fatalf("got %+v, want %+v", got, tt.want)
			}
		})
	}
}

func TestParseCPUInfo(t *testing.T) {
	fixture, err := parseCPUInfo(readFixtureFile(t, "pi5-64-healthy", "proc/cpuinfo"))
	if err != nil {
		t.Fatalf("fixture: %v", err)
	}
	if fixture.Cores == nil || *fixture.Cores != 4 {
		t.Fatalf("cores = %v", fixture.Cores)
	}
	if fixture.Part == nil || *fixture.Part != "0xd0b" {
		t.Fatalf("part = %v", fixture.Part)
	}
	if fixture.Architecture == nil || *fixture.Architecture != 8 {
		t.Fatalf("arch = %v", fixture.Architecture)
	}
	if fixture.Features == nil || !contains(*fixture.Features, "asimddp") {
		t.Fatalf("features = %v", fixture.Features)
	}

	empty, err := parseCPUInfo(nil)
	if err == nil || !reflect.DeepEqual(empty, CPUInfo{}) {
		t.Fatalf("empty: %+v, %v", empty, err)
	}
	malformed, err := parseCPUInfo([]byte("processor : 0\nCPU part : zzz\nCPU architecture: banana\n"))
	if err == nil || malformed.Part != nil || malformed.Architecture != nil {
		t.Fatalf("malformed: %+v, %v", malformed, err)
	}
	_, err = parseCPUInfo([]byte("Hardware : BCM2835\n"))
	if err == nil {
		t.Fatal("input without processor blocks must fail")
	}
	firstBlock, err := parseCPUInfo([]byte(
		"processor : 0\nFeatures : fp asimddp\n\nprocessor : 1\nFeatures : fp\n",
	))
	if err != nil || firstBlock.Features == nil || !contains(*firstBlock.Features, "asimddp") {
		t.Fatalf("first block features: %+v, %v", firstBlock, err)
	}
}

func contains(list []string, want string) bool {
	for _, item := range list {
		if item == want {
			return true
		}
	}
	return false
}

func TestParseOSRelease(t *testing.T) {
	fixture, err := parseOSRelease(readFixtureFile(t, "pi5-64-healthy", "etc/os-release"))
	if err != nil {
		t.Fatalf("fixture: %v", err)
	}
	if fixture.ID == nil || *fixture.ID != "debian" {
		t.Fatalf("id = %v", fixture.ID)
	}
	if fixture.Codename == nil || *fixture.Codename != "bookworm" {
		t.Fatalf("codename = %v", fixture.Codename)
	}
	if fixture.PrettyName == nil || *fixture.PrettyName != "Debian GNU/Linux 12 (bookworm)" {
		t.Fatalf("pretty name = %v", fixture.PrettyName)
	}

	empty, err := parseOSRelease(nil)
	if err == nil || !reflect.DeepEqual(empty, OSRelease{}) {
		t.Fatalf("empty: %+v, %v", empty, err)
	}
	malformed, err := parseOSRelease([]byte("ID='debian'\nthis line has no equals\nPRETTY_NAME=\"Quoted \\\"name\\\"\"\n"))
	if err != nil || malformed.ID == nil || *malformed.ID != "debian" {
		t.Fatalf("malformed: %+v, %v", malformed, err)
	}
}

func TestParseThrottled(t *testing.T) {
	tests := []struct {
		input      string
		now        bool
		sinceBoot  bool
		raw        string
		wantErr    bool
	}{
		{"throttled=0x0\n", false, false, "0x0", false},
		{"throttled=0x10001\n", true, true, "0x10001", false},
		{"throttled=0x4", true, false, "0x4", false},
		{"0x10000", false, true, "0x10000", false},
		{"throttled=0X2", true, false, "0x2", false},
		{"", false, false, "", true},
		{"throttled=nope", false, false, "", true},
		{"throttled=0xZZ", false, false, "", true},
	}
	for _, tt := range tests {
		t.Run(tt.input, func(t *testing.T) {
			now, since, raw, err := parseThrottled([]byte(tt.input))
			if (err != nil) != tt.wantErr {
				t.Fatalf("error = %v, wantErr %v", err, tt.wantErr)
			}
			if tt.wantErr {
				return
			}
			if now == nil || *now != tt.now || since == nil || *since != tt.sinceBoot || raw == nil || *raw != tt.raw {
				t.Fatalf("got now=%v since=%v raw=%v", now, since, raw)
			}
		})
	}
	bits, ok := throttledBits("0x10001")
	if !ok || bits&0x1 == 0 || bits&0x10000 == 0 {
		t.Fatalf("throttledBits = %x, %v", bits, ok)
	}
	if _, ok := throttledBits("garbage"); ok {
		t.Fatal("malformed raw value must not yield bits")
	}
}

func TestParseDeviceTreeModel(t *testing.T) {
	got, err := parseDeviceTreeModel([]byte("Raspberry Pi 5 Model B Rev 1.0\x00"))
	if err != nil || got == nil || *got != "Raspberry Pi 5 Model B Rev 1.0" {
		t.Fatalf("got %v, %v", got, err)
	}
	got, err = parseDeviceTreeModel([]byte("Pi\x00\x00"))
	if err != nil || got == nil || *got != "Pi" {
		t.Fatalf("multiple NULs: %v, %v", got, err)
	}
	for _, input := range [][]byte{nil, {}, {0}} {
		got, err := parseDeviceTreeModel(input)
		if err == nil || got != nil {
			t.Fatalf("empty model %q: %v, %v", input, got, err)
		}
	}
}

func TestParseVcgencmdTemp(t *testing.T) {
	got, err := parseVcgencmdTemp([]byte("temp=48.2'C\n"))
	if err != nil || got == nil || *got != 48.2 {
		t.Fatalf("got %v, %v", got, err)
	}
	for _, input := range []string{"", "temp=nope'C", "48.2"} {
		got, err := parseVcgencmdTemp([]byte(input))
		if err == nil || got != nil {
			t.Fatalf("%q: %v, %v", input, got, err)
		}
	}
}

func TestParseSysfsTemp(t *testing.T) {
	raw := readFixtureFile(t, "vcgencmd-missing", "sys/class/thermal/thermal_zone0/temp")
	got, err := parseSysfsTemp(raw)
	if err != nil || got == nil || *got != 48.2 {
		t.Fatalf("fixture: %v, %v", got, err)
	}
	for _, input := range []string{"", "nope\n", "-1"} {
		got, err := parseSysfsTemp([]byte(input))
		if err == nil || got != nil {
			t.Fatalf("%q: %v, %v", input, got, err)
		}
	}
}

func TestParseArchitecture(t *testing.T) {
	for input, want := range map[string]string{"arm64\n": "arm64", " armhf ": "armhf"} {
		got, err := parseArchitecture([]byte(input))
		if err != nil || got != want {
			t.Fatalf("%q: %q, %v", input, got, err)
		}
	}
	for _, input := range []string{"", "arm64 armhf", "bad\nvalue"} {
		if _, err := parseArchitecture([]byte(input)); err == nil {
			t.Fatalf("%q must fail", input)
		}
	}
	for input, want := range map[string]string{"64\n": "arm64", "32": "armhf"} {
		got, err := parseLongBit([]byte(input))
		if err != nil || got != want {
			t.Fatalf("%q: %q, %v", input, got, err)
		}
	}
	for _, input := range []string{"", "128", "banana"} {
		if _, err := parseLongBit([]byte(input)); err == nil {
			t.Fatalf("%q must fail", input)
		}
	}
}
