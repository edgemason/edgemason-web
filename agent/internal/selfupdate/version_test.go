package selfupdate_test

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/selfupdate"
)

// The server compares versions too, so both read these cases.
func TestOlderFollowsTheSharedCases(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "contracts", "agent_version_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var cases struct {
		Comparisons []struct {
			Version, Than string
			Older         bool
		}
		NotVersions []string `json:"not_versions"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	if len(cases.Comparisons) == 0 || len(cases.NotVersions) == 0 {
		t.Fatal("no cases")
	}
	for _, c := range cases.Comparisons {
		if got := selfupdate.Older(c.Version, c.Than); got != c.Older {
			t.Errorf("Older(%q, %q) = %v", c.Version, c.Than, got)
		}
	}
	// Nothing unreadable ever counts as older or newer.
	for _, version := range cases.NotVersions {
		if selfupdate.Older(version, "999999") || selfupdate.Older("0", version) {
			t.Errorf("%q was compared as a version", version)
		}
	}
}
