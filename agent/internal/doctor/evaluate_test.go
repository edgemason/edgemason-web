package doctor

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"strings"
	"testing"
)

func TestCapabilityTableAndOrder(t *testing.T) {
	tests := []struct {
		name     string
		kernel   *string
		part     *string
		arch     *int
		expected capability
	}{
		{"kernel aarch64 wins", ptr("aarch64"), ptr("0xb76"), ptr(6), capable},
		{"A53 capable despite arch 7", ptr("armv7l"), ptr("0xd03"), ptr(7), capable},
		{"A7 not capable", ptr("armv7l"), ptr("0xc07"), ptr(8), notCapable},
		{"A72 capable", ptr("armv7l"), ptr("0xd08"), ptr(7), capable},
		{"A76 capable", nil, ptr("0xd0b"), nil, capable},
		{"ARM1176 not capable", ptr("armv6l"), ptr("0xb76"), ptr(6), notCapable},
		{"unknown part falls through to arch", ptr("armv7l"), ptr("0x999"), ptr(8), capable},
		{"unknown", nil, nil, ptr(7), unknownCapability},
		{"nothing known", nil, nil, nil, unknownCapability},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			f := Facts{OS: OSFacts{KernelArch: tt.kernel}, CPU: CPUFacts{Part: tt.part, Architecture: tt.arch}}
			if got := cpuCapability(f); got != tt.expected {
				t.Fatalf("capability = %v, want %v", got, tt.expected)
			}
		})
	}
}

func TestEvaluateWorstLevelWins(t *testing.T) {
	f := Facts{
		Device: DeviceFacts{Model: ptr("Other Board"), RamMB: ptr(512), DiskFreeMB: ptr(10)},
		OS:     OSFacts{ID: ptr("ubuntu"), UserlandArch: ptr("armhf"), KernelArch: ptr("aarch64")},
		CPU:    CPUFacts{Part: ptr("0xd0b"), Features: &[]string{"fp"}},
		Thermal: ThermalFacts{
			ThrottledRaw: ptr("0x10005"),
		},
		CheckErrors: []CheckError{{What: "hostname", Err: "unavailable"}},
	}
	v := Evaluate(f)
	if v.Status != "not_supported" {
		t.Fatalf("status = %q", v.Status)
	}
	codes := make([]string, 0, len(v.Findings))
	levels := map[string]string{}
	for _, finding := range v.Findings {
		codes = append(codes, finding.Code)
		levels[finding.Code] = finding.Level
	}
	want := []string{
		"BLOCK_32BIT_USERLAND", "BLOCK_LOW_DISK", "WARN_NOT_RASPBERRY_PI",
		"WARN_UNTESTED_OS", "WARN_NO_FAST_INT8", "WARN_LOW_RAM",
		"WARN_UNDERVOLTAGE", "WARN_THERMAL_THROTTLING", "WARN_CHECK_FAILED",
	}
	if !reflect.DeepEqual(codes, want) {
		t.Fatalf("codes = %v, want %v", codes, want)
	}
	for _, code := range want[:2] {
		if levels[code] != "blocker" {
			t.Errorf("%s level = %q", code, levels[code])
		}
	}
	for _, code := range want[2:] {
		if levels[code] != "warning" {
			t.Errorf("%s level = %q", code, levels[code])
		}
	}
}

func TestEvaluateUnknownCapabilityUserlandFix(t *testing.T) {
	f := Facts{OS: OSFacts{UserlandArch: ptr("armhf")}}
	v := Evaluate(f)
	if len(v.Findings) == 0 || v.Findings[0].Code != "BLOCK_32BIT_USERLAND" {
		t.Fatalf("findings = %+v", v.Findings)
	}
	fix := v.Findings[0].Fix
	if fix == nil || !strings.Contains(*fix, "if your board supports it") {
		t.Fatalf("fix = %v", fix)
	}
}

type contractCase struct {
	Name     string          `json:"name"`
	Facts    json.RawMessage `json:"facts"`
	Expected struct {
		Status string   `json:"status"`
		Codes  []string `json:"codes"`
	} `json:"expected"`
}

type contractFacts struct {
	Facts
	CheckErrors []CheckError `json:"check_errors"`
}

func uniqueCodeList(codes []string) []string {
	seen := map[string]bool{}
	result := make([]string, 0, len(codes))
	for _, code := range codes {
		if !seen[code] {
			seen[code] = true
			result = append(result, code)
		}
	}
	sort.Strings(result)
	return result
}

func uniqueCodes(findings []Finding) []string {
	codes := make([]string, 0, len(findings))
	for _, finding := range findings {
		codes = append(codes, finding.Code)
	}
	return uniqueCodeList(codes)
}

func readContractCases(t *testing.T) []contractCase {
	t.Helper()
	path := filepath.Join("..", "..", "..", "contracts", "verdict_cases.json")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var cases []contractCase
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	if len(cases) == 0 {
		t.Fatal("contract file has no cases")
	}
	return cases
}

func TestContractVerdictCases(t *testing.T) {
	seenCodes := map[string]bool{}
	verdictCases := 0
	for _, tc := range readContractCases(t) {
		for _, code := range tc.Expected.Codes {
			seenCodes[code] = true
		}
		if tc.Expected.Status == "error" {
			continue // CLI cases are checked in cmd/edgemason-agent/contract_test.go
		}
		t.Run(tc.Name, func(t *testing.T) {
			var wrapped contractFacts
			if err := json.Unmarshal(tc.Facts, &wrapped); err != nil {
				t.Fatal(err)
			}
			facts := wrapped.Facts
			facts.CheckErrors = wrapped.CheckErrors
			got := Evaluate(facts)
			if got.Status != tc.Expected.Status {
				t.Fatalf("status = %q, want %q", got.Status, tc.Expected.Status)
			}
			codes := uniqueCodes(got.Findings)
			want := uniqueCodeList(tc.Expected.Codes)
			if !reflect.DeepEqual(codes, want) {
				t.Fatalf("codes = %v, want %v", codes, want)
			}
		})
		verdictCases++
	}
	if verdictCases < 10 {
		t.Fatalf("only %d verdict cases", verdictCases)
	}
	allCodes := []string{
		"BLOCK_CPU_NOT_64BIT", "BLOCK_32BIT_USERLAND", "BLOCK_ARCH_UNKNOWN", "BLOCK_LOW_DISK",
		"WARN_NOT_RASPBERRY_PI", "WARN_UNTESTED_OS", "WARN_NO_FAST_INT8", "WARN_LOW_RAM",
		"WARN_UNDERVOLTAGE", "WARN_THERMAL_THROTTLING", "WARN_CHECK_FAILED",
		"ERR_USAGE", "ERR_INTERNAL",
	}
	for _, code := range allCodes {
		if !seenCodes[code] {
			t.Errorf("contract file never produces %s", code)
		}
	}
}
