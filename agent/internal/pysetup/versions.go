package pysetup

import (
	"os"
	"path/filepath"

	"github.com/MayankDew08/edgemason-web/agent/internal/agentfile"
	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

// VersionsDir holds one folder for each agent version set up here.
func VersionsDir(goos string) (string, error) {
	data, err := dataDirFor(goos)
	if err != nil {
		return "", err
	}
	return filepath.Join(data, "versions"), nil
}

// VersionDir holds one version's agent, pipeline and Python environment.
func VersionDir(goos, version string) (string, error) {
	dir, err := VersionsDir(goos)
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, version), nil
}

// KeptAgent is the copy of one version's agent, which finishes the tests that
// version started.
func KeptAgent(goos, version string) (string, error) {
	dir, err := VersionDir(goos, version)
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, agentfile.Name(goos)), nil
}

// KeepAgent stores a copy of the running program, this version's agent.
func KeepAgent(goos string) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	kept, err := KeptAgent(goos, doctor.AgentVersion)
	if err != nil {
		return err
	}
	// The kept copy itself is running.
	if a, err := os.Stat(exe); err == nil {
		if b, err := os.Stat(kept); err == nil && os.SameFile(a, b) {
			return nil
		}
	}
	data, err := os.ReadFile(exe)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(kept), 0o755); err != nil {
		return err
	}
	return agentfile.WriteAtomically(kept, data, 0o755)
}
