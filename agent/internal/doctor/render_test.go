package doctor

import (
	"bytes"
	"encoding/json"
	"errors"
	"strings"
	"testing"
)

func sampleFacts() Facts {
	return Facts{
		CollectedAt: "2026-11-26T10:00:00Z",
		Device: DeviceFacts{
			Model:      ptr("Raspberry Pi 5 Model B Rev 1.0"),
			Hostname:   ptr("raspberrypi"),
			RamMB:      ptr(8064),
			DiskFreeMB: ptr(52000),
		},
		OS: OSFacts{
			ID:              ptr("debian"),
			VersionCodename: ptr("bookworm"),
			PrettyName:      ptr("Debian GNU/Linux 12 (bookworm)"),
			UserlandArch:    ptr("arm64"),
			KernelArch:      ptr("aarch64"),
			Kernel:          ptr("6.6.51+rpt-rpi-2712"),
		},
		CPU: CPUFacts{
			Cores:        ptr(4),
			Part:         ptr("0xd0b"),
			Architecture: ptr(8),
			Features:     &[]string{"fp", "asimd", "asimddp"},
		},
		Thermal: ThermalFacts{
			TempC:              ptr(48.2),
			ThrottledNow:       ptr(false),
			ThrottledRaw:       ptr("0x0"),
			ThrottledSinceBoot: ptr(false),
			Source:             ptr("vcgencmd"),
		},
	}
}

func TestRenderJSONIsTheWholeReport(t *testing.T) {
	f := sampleFacts()
	f.Device.RamAvailableMB = ptr(7100)
	v := Evaluate(f)
	var out bytes.Buffer
	if err := Render(&out, f, v, ModeJSON, false); err != nil {
		t.Fatal(err)
	}
	var report map[string]json.RawMessage
	if err := json.Unmarshal(out.Bytes(), &report); err != nil {
		t.Fatalf("stdout is not JSON: %q: %v", out.String(), err)
	}
	for _, key := range []string{"schema_version", "agent_version", "collected_at", "device", "os", "cpu", "thermal", "verdict"} {
		if _, ok := report[key]; !ok {
			t.Errorf("missing %s", key)
		}
	}
	var schemaVersion int
	if err := json.Unmarshal(report["schema_version"], &schemaVersion); err != nil || schemaVersion != 1 {
		t.Fatalf("schema_version = %v, %v", schemaVersion, err)
	}
	if !strings.Contains(out.String(), `"status":"ready"`) {
		t.Fatalf("report = %s", out.String())
	}
	if strings.Count(out.String(), "\n") != 1 {
		t.Fatalf("JSON output must be one line: %q", out.String())
	}
}

func TestRenderTextPlainAndColoured(t *testing.T) {
	f := sampleFacts()
	f.Thermal.ThrottledRaw = ptr("0x10001")
	f.Thermal.ThrottledNow = ptr(true)
	v := Evaluate(f)
	var plain bytes.Buffer
	if err := Render(&plain, f, v, ModeText, false); err != nil {
		t.Fatal(err)
	}
	text := plain.String()
	for _, want := range []string{
		"EdgeMason doctor 0.1.0", "Raspberry Pi 5 Model B Rev 1.0", "raspberrypi",
		"Debian GNU/Linux 12 (bookworm)", "WARN_UNDERVOLTAGE", "Fix: Use the official power supply",
		"Ready for EdgeMason",
	} {
		if !strings.Contains(text, want) {
			t.Errorf("plain text missing %q:\n%s", want, text)
		}
	}
	if strings.Contains(text, "\x1b[") || strings.Contains(text, "⚠️") {
		t.Fatalf("piped text must be plain:\n%s", text)
	}
	var coloured bytes.Buffer
	if err := Render(&coloured, f, v, ModeText, true); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(coloured.String(), "\x1b[") || !strings.Contains(coloured.String(), "⚠️") {
		t.Fatalf("terminal text should have colour and icons:\n%s", coloured.String())
	}
}

func TestRenderTextBlockerExitCode(t *testing.T) {
	f := sampleFacts()
	f.OS.UserlandArch = ptr("armhf")
	v := Evaluate(f)
	if ExitCode(v) != 1 {
		t.Fatalf("exit code = %d", ExitCode(v))
	}
	var out bytes.Buffer
	if err := Render(&out, f, v, ModeText, false); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "BLOCK_32BIT_USERLAND") || !strings.Contains(out.String(), "Not supported") {
		t.Fatalf("text = %s", out.String())
	}
	if ExitCode(Verdict{Status: StatusError}) != 2 {
		t.Fatal("error verdict should exit 2")
	}
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) { return 0, errors.New("broken pipe") }

func TestRenderWriterError(t *testing.T) {
	f := sampleFacts()
	if err := Render(failingWriter{}, f, Evaluate(f), ModeJSON, false); err == nil {
		t.Fatal("write error must be returned")
	}
	if err := Render(failingWriter{}, f, Evaluate(f), ModeText, false); err == nil {
		t.Fatal("write error must be returned for text too")
	}
}
