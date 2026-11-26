package doctor

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// FakeSource answers from a fixture folder that mirrors OS paths
// (proc/cpuinfo, etc/os-release, ...) and holds commands.json, uname.json and
// statfs.json at its root. All fixtures are synthetic unless a SOURCE.md says
// otherwise. The Phase-1b simulator can reuse this implementation.
type FakeSource struct {
	Dir string
}

type fakeCommand struct {
	Stdout string `json:"stdout"`
	Error  string `json:"error"`
}

type fakeUname struct {
	Machine       string `json:"machine"`
	Release       string `json:"release"`
	Hostname      string `json:"hostname"`
	HostnameError string `json:"hostname_error"`
	Error         string `json:"error"`
}

type fakeStatfs struct {
	Bavail uint64 `json:"bavail"`
	Bsize  uint64 `json:"bsize"`
	Error  string `json:"error"`
}

func readFixtureJSON(dir, name string, dst any) error {
	raw, err := os.ReadFile(filepath.Join(dir, name))
	if err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	if err := json.Unmarshal(raw, dst); err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	return nil
}

func (f FakeSource) ReadFile(path string) ([]byte, error) {
	if !strings.HasPrefix(path, "/") {
		return nil, fmt.Errorf("fixture path %q must be absolute", path)
	}
	for _, part := range strings.Split(path, "/") {
		if part == ".." {
			return nil, fmt.Errorf("fixture path %q escapes the fixture folder", path)
		}
	}
	rel := filepath.FromSlash(strings.TrimPrefix(filepath.Clean(path), "/"))
	return os.ReadFile(filepath.Join(f.Dir, rel))
}

func (f FakeSource) Run(ctx context.Context, name string, args ...string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	var commands map[string]fakeCommand
	if err := readFixtureJSON(f.Dir, "commands.json", &commands); err != nil {
		return nil, err
	}
	key := strings.Join(append([]string{name}, args...), " ")
	cmd, ok := commands[key]
	if !ok {
		return nil, fmt.Errorf("command %q is not in the fixture", key)
	}
	if cmd.Error != "" {
		return nil, errors.New(cmd.Error)
	}
	return []byte(cmd.Stdout), nil
}

func (f FakeSource) Uname() (Uname, error) {
	var cfg fakeUname
	if err := readFixtureJSON(f.Dir, "uname.json", &cfg); err != nil {
		return Uname{}, err
	}
	if cfg.Error != "" {
		return Uname{}, errors.New(cfg.Error)
	}
	return Uname{Machine: cfg.Machine, Release: cfg.Release}, nil
}

func (f FakeSource) Statfs(path string) (Statfs, error) {
	var cfg fakeStatfs
	if err := readFixtureJSON(f.Dir, "statfs.json", &cfg); err != nil {
		return Statfs{}, err
	}
	if cfg.Error != "" {
		return Statfs{}, errors.New(cfg.Error)
	}
	return Statfs{Bavail: cfg.Bavail, Bsize: cfg.Bsize}, nil
}

func (f FakeSource) Hostname() (string, error) {
	var cfg fakeUname
	if err := readFixtureJSON(f.Dir, "uname.json", &cfg); err != nil {
		return "", err
	}
	if cfg.HostnameError != "" {
		return "", errors.New(cfg.HostnameError)
	}
	if cfg.Hostname == "" {
		return "", errors.New("hostname is missing from uname.json")
	}
	return cfg.Hostname, nil
}
