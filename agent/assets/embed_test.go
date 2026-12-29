package assets

import (
	"io/fs"
	"path/filepath"
	"testing"
)

// go:embed lists the pipeline files by name, so a new module is easy to forget.
func TestPipelineFSHasEveryPipelineFile(t *testing.T) {
	want, err := filepath.Glob("pipeline/edgemason_pipeline/*.py")
	if err != nil || len(want) == 0 {
		t.Fatalf("no pipeline sources found: %v", err)
	}
	want = append(want, "pipeline/pyproject.toml", "pipeline/uv.lock")

	for _, name := range want {
		if _, err := fs.Stat(PipelineFS, filepath.ToSlash(name)); err != nil {
			t.Errorf("%s is not embedded: %v", name, err)
		}
	}
}
