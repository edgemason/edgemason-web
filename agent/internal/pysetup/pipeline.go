package pysetup

import (
	"context"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"

	"github.com/MayankDew08/edgemason-web/agent/assets"
	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

// Pipeline says where the scan pipeline lives. It has its own Python
// environment, apart from the Pi's benchmark one, and each agent version has
// its own, so that an update never changes what an older one runs.
type Pipeline struct {
	Dir    string // the project, and the folder to run it from
	Venv   string
	Python string
}

func PipelineFor(goos string) (Pipeline, error) {
	dir, err := VersionDir(goos, doctor.AgentVersion)
	if err != nil {
		return Pipeline{}, err
	}
	p := Pipeline{Dir: filepath.Join(dir, "pipeline"), Venv: filepath.Join(dir, "venv")}
	p.Python = filepath.Join(p.Venv, "bin", "python3")
	if goos == "windows" {
		p.Python = filepath.Join(p.Venv, "Scripts", "python.exe")
	}
	return p, nil
}

// EnsurePipelineEnv writes the pipeline and installs exactly its locked
// packages, installing uv first if the computer has none.
func EnsurePipelineEnv(ctx context.Context, goos string, run CmdRunner) error {
	p, err := PipelineFor(goos)
	if err != nil {
		return err
	}
	uv, ok := findUVFor(goos)
	if !ok {
		if goos == "windows" {
			err = run(ctx, nil, "powershell", "-NoProfile", "-ExecutionPolicy", "ByPass",
				"-Command", "irm https://astral.sh/uv/install.ps1 | iex")
		} else {
			err = run(ctx, nil, "sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh")
		}
		if err != nil {
			return fmt.Errorf("install uv: %w", err)
		}
		if uv, ok = findUVFor(goos); !ok {
			uv = "uv"
		}
	}
	if err := writePipeline(p.Dir); err != nil {
		return fmt.Errorf("write the pipeline: %w", err)
	}
	env := []string{"UV_PROJECT_ENVIRONMENT=" + p.Venv}
	if err := run(ctx, env, uv, "sync", "--locked", "--directory", p.Dir); err != nil {
		return fmt.Errorf("uv sync: %w", err)
	}
	return nil
}

func writePipeline(dir string) error {
	source, err := fs.Sub(assets.PipelineFS, "pipeline")
	if err != nil {
		return err
	}
	return fs.WalkDir(source, ".", func(name string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		target := filepath.Join(dir, filepath.FromSlash(name))
		if entry.IsDir() {
			return os.MkdirAll(target, 0o755)
		}
		data, err := fs.ReadFile(source, name)
		if err != nil {
			return err
		}
		return os.WriteFile(target, data, 0o644)
	})
}

// findUVFor also looks where uv's own installer puts it, which is not on the
// PATH of a process that was already running.
func findUVFor(goos string) (string, bool) {
	if p, err := exec.LookPath("uv"); err == nil {
		return p, true
	}
	name := "uv"
	if goos == "windows" {
		name = "uv.exe"
	}
	dirs := []string{os.Getenv("UV_INSTALL_DIR"), os.Getenv("XDG_BIN_HOME")}
	if home, err := os.UserHomeDir(); err == nil {
		dirs = append(dirs, filepath.Join(home, ".local", "bin"), filepath.Join(home, ".cargo", "bin"))
	}
	for _, dir := range dirs {
		if dir == "" {
			continue
		}
		candidate := filepath.Join(dir, name)
		if info, err := os.Stat(candidate); err == nil && !info.IsDir() {
			return candidate, true
		}
	}
	return "", false
}
