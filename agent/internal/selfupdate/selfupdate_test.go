package selfupdate_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/selfupdate"
)

// The install folder is shared with other programs on Linux and macOS, so an
// update may only delete what an earlier update made there.
func TestAnUpdateDeletesOnlyItsOwnLeftovers(t *testing.T) {
	others := []string{
		"agy.1798123994930305742.old", "notes.old", "edgemason-agent.old",
		"edgemason-agent.new-notes.txt", "my-edgemason-agent.new-123",
	}
	for name, test := range map[string]struct {
		goos, target    string
		leftovers, kept []string
	}{
		"linux": {"linux", "edgemason-agent",
			[]string{"edgemason-agent.new-123456"},
			append([]string{"edgemason-agent.exe.dbkz3q1.old"}, others...)},
		"windows": {"windows", "edgemason-agent.exe",
			[]string{"edgemason-agent.new-123456.exe", "edgemason-agent.exe.dbkz3q1.old"},
			others},
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			for _, file := range append(append([]string{test.target}, test.leftovers...), test.kept...) {
				if err := os.WriteFile(filepath.Join(dir, file), nil, 0o600); err != nil {
					t.Fatal(err)
				}
			}
			// There is no release, so the update fails after it has tidied up.
			server := httptest.NewServer(http.NotFoundHandler())
			defer server.Close()
			release := selfupdate.Release{URL: server.URL, GOOS: test.goos, GOARCH: "amd64"}

			err := release.Install(context.Background(), "99.0.0", filepath.Join(dir, test.target),
				func(string) error { return nil })
			if err == nil {
				t.Fatal("installed a release that does not exist")
			}

			entries, err := os.ReadDir(dir)
			if err != nil {
				t.Fatal(err)
			}
			var got []string
			for _, entry := range entries {
				got = append(got, entry.Name())
			}
			want := append([]string{test.target}, test.kept...)
			slices.Sort(want)
			if !slices.Equal(got, want) {
				t.Fatalf("left %v, want %v", got, want)
			}
		})
	}
}
