package main

import (
	"bytes"
	"os"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

// TestWriteFixtureReport is only a helper for the schema check:
//
//	EDGEMASON_REPORT_OUT=/tmp/report.json mise exec -- go test ./cmd/edgemason-agent -run TestWriteFixtureReport
//
// The shipped CLI never accepts a fake source.
func TestWriteFixtureReport(t *testing.T) {
	path := os.Getenv("EDGEMASON_REPORT_OUT")
	if path == "" {
		t.Skip("set EDGEMASON_REPORT_OUT to write a fixture-based JSON report")
	}
	src := fixtureSource("pi5-64-healthy")
	facts := doctor.Collect(src)
	verdict := doctor.Evaluate(facts)
	var out bytes.Buffer
	if err := doctor.Render(&out, facts, verdict, doctor.ModeJSON, false); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, out.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}
}
