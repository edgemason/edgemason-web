package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

func fixtureSource(name string) doctor.FakeSource {
	return doctor.FakeSource{Dir: filepath.Join("..", "..", "internal", "doctor", "testdata", "fixtures", name)}
}

func TestVersionFlag(t *testing.T) {
	var out, errOut bytes.Buffer
	if code := runWithSource([]string{"--version"}, nil, &out, &errOut); code != 0 {
		t.Fatalf("exit = %d, stderr = %q", code, errOut.String())
	}
	if !strings.Contains(out.String(), doctor.AgentVersion) || errOut.Len() != 0 {
		t.Fatalf("stdout = %q, stderr = %q", out.String(), errOut.String())
	}
}

func TestDoctorJSONExitCodesAndCleanStdout(t *testing.T) {
	tests := []struct {
		fixture string
		status  string
		code    int
	}{
		{"pi5-64-healthy", "ready", 0},
		{"pi5-32bit-os", "not_supported", 1},
	}
	for _, tt := range tests {
		t.Run(tt.fixture, func(t *testing.T) {
			var out, errOut bytes.Buffer
			code := runWithSource([]string{"doctor", "--json"}, fixtureSource(tt.fixture), &out, &errOut)
			if code != tt.code {
				t.Fatalf("exit = %d, want %d", code, tt.code)
			}
			if errOut.Len() != 0 {
				t.Fatalf("stderr = %q", errOut.String())
			}
			var report struct {
				Verdict struct {
					Status string `json:"status"`
				} `json:"verdict"`
			}
			if err := json.Unmarshal(out.Bytes(), &report); err != nil {
				t.Fatalf("stdout is not JSON: %q: %v", out.String(), err)
			}
			if report.Verdict.Status != tt.status {
				t.Fatalf("status = %q, want %q", report.Verdict.Status, tt.status)
			}
		})
	}
}

func TestDoctorTextAndNoColor(t *testing.T) {
	t.Setenv("NO_COLOR", "1")
	var out, errOut bytes.Buffer
	code := runWithSource([]string{"doctor"}, fixtureSource("pi5-64-healthy"), &out, &errOut)
	if code != 0 || errOut.Len() != 0 {
		t.Fatalf("exit = %d, stderr = %q", code, errOut.String())
	}
	if !strings.Contains(out.String(), "Ready for EdgeMason") || strings.Contains(out.String(), "\x1b[") {
		t.Fatalf("text = %q", out.String())
	}
}

func TestUsageAndInternalErrors(t *testing.T) {
	var out, errOut bytes.Buffer
	if code := runWithSource([]string{"doctor", "--bogus"}, fixtureSource("pi5-64-healthy"), &out, &errOut); code != 2 {
		t.Fatalf("exit = %d", code)
	}
	if !strings.Contains(errOut.String(), "ERR_USAGE") || !strings.Contains(errOut.String(), "Usage:") {
		t.Fatalf("stderr = %q", errOut.String())
	}
	if out.Len() != 0 {
		t.Fatalf("usage must not print to stdout: %q", out.String())
	}

	errOut.Reset()
	if code := runWithSource([]string{"doctor", "--json"}, fixtureSource("pi5-64-healthy"), brokenWriter{}, &errOut); code != 2 {
		t.Fatalf("exit = %d", code)
	}
	if !strings.Contains(errOut.String(), "ERR_INTERNAL") {
		t.Fatalf("stderr = %q", errOut.String())
	}
}

type brokenWriter struct{}

func (brokenWriter) Write([]byte) (int, error) { return 0, errors.New("closed stdout") }

type panickingSource struct{ doctor.FakeSource }

func (panickingSource) ReadFile(string) ([]byte, error) { panic("source exploded") }

func TestPanicBecomesInternalError(t *testing.T) {
	var out, errOut bytes.Buffer
	code := runWithSource([]string{"doctor", "--json"}, panickingSource{fixtureSource("pi5-64-healthy")}, &out, &errOut)
	if code != 2 || !strings.Contains(errOut.String(), "ERR_INTERNAL") {
		t.Fatalf("exit = %d, stderr = %q", code, errOut.String())
	}
}

// The two ERR_* cases in the shared contract file exercise the CLI, because
// doctor failures never appear in the JSON capability report.
type cliContractCase struct {
	Name     string          `json:"name"`
	Facts    json.RawMessage `json:"facts"`
	Expected struct {
		Status string   `json:"status"`
		Codes  []string `json:"codes"`
	} `json:"expected"`
}

type cliContractFacts struct {
	Argv          []string `json:"argv"`
	InternalError bool     `json:"internal_error"`
}

func TestCLIContractCases(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "contracts", "verdict_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var cases []cliContractCase
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	checked := 0
	for _, tc := range cases {
		if tc.Expected.Status != doctor.StatusError {
			continue
		}
		t.Run(tc.Name, func(t *testing.T) {
			var facts cliContractFacts
			if err := json.Unmarshal(tc.Facts, &facts); err != nil {
				t.Fatal(err)
			}
			var out, errOut bytes.Buffer
			var stdout io.Writer = &out
			if facts.InternalError {
				stdout = brokenWriter{}
			}
			code := runWithSource(facts.Argv, fixtureSource("pi5-64-healthy"), stdout, &errOut)
			if code != 2 {
				t.Fatalf("exit = %d, want 2", code)
			}
			for _, code := range tc.Expected.Codes {
				if !strings.Contains(errOut.String(), code) {
					t.Fatalf("stderr %q has no %s", errOut.String(), code)
				}
			}
		})
		checked++
	}
	if checked != 2 {
		t.Fatalf("checked %d CLI contract cases, want 2", checked)
	}
}

func TestFakeSourceNotReachableFromRunWithNilSource(t *testing.T) {
	var out, errOut bytes.Buffer
	if code := runWithSource([]string{"doctor", "--json"}, nil, &out, &errOut); code != 2 {
		t.Fatalf("exit = %d, want 2", code)
	}
	if out.Len() != 0 || !strings.Contains(errOut.String(), "ERR_INTERNAL") {
		t.Fatalf("stdout = %q, stderr = %q", out.String(), errOut.String())
	}
}
