package pysetup_test

import (
	"path/filepath"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
)

func TestTheKeptAgentIsNamedForTheSystemAskedFor(t *testing.T) {
	t.Setenv("LOCALAPPDATA", t.TempDir())
	t.Setenv("XDG_DATA_HOME", "")
	t.Setenv("HOME", t.TempDir())
	for goos, want := range map[string]string{"windows": "edgemason-agent.exe", "linux": "edgemason-agent", "darwin": "edgemason-agent"} {
		path, err := pysetup.KeptAgent(goos, "1.2.3")
		if err != nil {
			t.Fatal(err)
		}
		if got := filepath.Base(path); got != want {
			t.Errorf("%s: %s, want %s", goos, got, want)
		}
	}
}
