package pysetup

import (
	"context"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"

	"github.com/MayankDew08/edgemason-web/agent/assets"
)

type CmdRunner func(ctx context.Context, env []string, name string, args ...string) error

func defaultRunner(ctx context.Context, env []string, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	if len(env) > 0 {
		cmd.Env = append(os.Environ(), env...)
	}
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("%s %v failed: %w: %s", name, args, err, string(out))
	}
	return nil
}

func DataDir() (string, error) {
	return dataDirFor(runtime.GOOS)
}

func dataDirFor(goos string) (string, error) {
	if goos == "windows" {
		if local := os.Getenv("LOCALAPPDATA"); local != "" {
			return filepath.Join(local, "edgemason"), nil
		}
	}
	// A program started by a link on macOS does not get the shell's variables,
	// so they must not decide where the environment is.
	if xdg := os.Getenv("XDG_DATA_HOME"); xdg != "" && goos != "darwin" {
		return filepath.Join(xdg, "edgemason"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".local", "share", "edgemason"), nil
}

func BenchDir() (string, error) {
	d, err := DataDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "bench"), nil
}

func VenvDir() (string, error) {
	d, err := DataDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "venv"), nil
}

func VenvPython() (string, error) {
	v, err := VenvDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(v, "bin", "python3"), nil
}

func findUV() (string, bool) {
	if p, err := exec.LookPath("uv"); err == nil {
		return p, true
	}
	home, err := os.UserHomeDir()
	if err == nil {
		candidate := filepath.Join(home, ".local", "bin", "uv")
		if info, statErr := os.Stat(candidate); statErr == nil && !info.IsDir() {
			return candidate, true
		}
	}
	return "", false
}

func EnsureBenchEnv(ctx context.Context, runner CmdRunner) error {
	if runner == nil {
		runner = defaultRunner
	}

	uvBin, ok := findUV()
	if !ok {
		if err := runner(ctx, nil, "sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"); err != nil {
			return fmt.Errorf("install uv: %w", err)
		}
		uvBin, ok = findUV()
		if !ok {
			uvBin = "uv"
		}
	}

	benchDir, err := BenchDir()
	if err != nil {
		return err
	}
	venvDir, err := VenvDir()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(benchDir, 0o755); err != nil {
		return err
	}

	for _, name := range []string{"pyproject.toml", "bench.py"} {
		data, err := fs.ReadFile(assets.BenchFS, name)
		if err != nil {
			return fmt.Errorf("read embedded %s: %w", name, err)
		}
		if err := os.WriteFile(filepath.Join(benchDir, name), data, 0o644); err != nil {
			return fmt.Errorf("write %s: %w", name, err)
		}
	}

	env := []string{"UV_PROJECT_ENVIRONMENT=" + venvDir}
	if err := runner(ctx, env, uvBin, "sync", "--directory", benchDir); err != nil {
		return fmt.Errorf("uv sync: %w", err)
	}
	return nil
}

func RemoveVenv() error {
	v, err := VenvDir()
	if err != nil {
		return err
	}
	return os.RemoveAll(v)
}
