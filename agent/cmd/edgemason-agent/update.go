package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
	"github.com/MayankDew08/edgemason-web/agent/internal/selfupdate"
)

// releaseURL is where the releases are. The server cannot change it; it is a
// variable only so that tests of the self-update can build an agent that
// downloads from them.
var releaseURL = "https://github.com/edgemason/edgemason-web/releases/download"

// handOff means that a test goes on in another agent program.
type handOff struct{ agent string }

func (h *handOff) Error() string { return "the test goes on in " + h.agent }

// installation is the running agent and where newer ones come from.
type installation struct {
	goos string
	// The running program; it updates itself only if the installer put it there.
	exe     string
	release selfupdate.Release
}

// updater moves this computer's agent between versions. Only the agent the
// installer put in place does so.
type updater struct {
	installation
	stdout, stderr io.Writer
}

// runAgent runs another agent in this one's place and returns its exit code.
func (u updater) runAgent(agent string, args []string) (int, error) {
	cmd := exec.Command(agent, args...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, u.stdout, u.stderr
	err := cmd.Run()
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return exit.ExitCode(), nil
	}
	return 0, err
}

// keptAgent returns the copy of the agent that has to finish a test of another
// version, or "" if this one carries on. A test is never finished by a version
// other than the one that started it.
func (u updater) keptAgent(ctx context.Context, version string) (string, error) {
	if version == "" || version == doctor.AgentVersion {
		return "", nil
	}
	if selfupdate.IsInstalled(u.goos, u.exe) {
		if path, err := pysetup.KeptAgent(u.goos, version); err == nil {
			// Running it also finds a copy that is gone or broken.
			if got, err := selfupdate.Version(ctx, path); err == nil && got == version {
				return path, nil
			}
		}
	}
	return "", fmt.Errorf("this test was started with EdgeMason %s, which cannot run on this computer now;"+
		" cancel the test and create a new one", version)
}

// updateTo installs release version if it is newer than this agent, and returns the
// agent that should run the test instead; "" means this one. used are the
// versions whose copies must stay.
func (u updater) updateTo(ctx context.Context, version string, used []string) (string, error) {
	if !selfupdate.Older(doctor.AgentVersion, version) || !selfupdate.IsInstalled(u.goos, u.exe) {
		return "", nil
	}
	installed, err := selfupdate.InstalledPath(u.goos)
	if err != nil {
		return "", err
	}
	// Another test may have updated it while this one waited.
	if got, err := selfupdate.Version(ctx, installed); err == nil && !selfupdate.Older(got, version) {
		return installed, nil
	}
	if err := u.install(ctx, version, installed); err != nil {
		return "", err
	}
	u.removeVersions(append(used, doctor.AgentVersion, version))
	return installed, nil
}

func (u updater) install(ctx context.Context, version, installed string) error {
	ctx, cancel := context.WithTimeout(ctx, setupScanTimeout)
	defer cancel()
	dir, err := pysetup.VersionDir(u.goos, version)
	if err != nil {
		return err
	}
	_, statErr := os.Stat(dir)
	fresh := errors.Is(statErr, fs.ErrNotExist)
	fmt.Fprintf(u.stdout, "Updating EdgeMason to version %s.\n", version)
	err = u.release.Install(ctx, version, installed, func(agent string) error {
		// The new agent carries its own pipeline, so it sets that up itself.
		cmd := exec.CommandContext(ctx, agent, "setup-scan", "--prepare")
		cmd.Stdout, cmd.Stderr = u.stdout, u.stderr
		cmd.WaitDelay = setupScanTimeout / 100
		return cmd.Run()
	})
	if err != nil && fresh {
		_ = os.RemoveAll(dir) // half a setup only takes space
	}
	return err
}

// removeVersions deletes the copies of every version that is not in keep.
func (u updater) removeVersions(keep []string) {
	versions, err := pysetup.VersionsDir(u.goos)
	if err != nil {
		return
	}
	entries, _ := os.ReadDir(versions)
	for _, entry := range entries {
		if !slices.Contains(keep, entry.Name()) {
			_ = os.RemoveAll(filepath.Join(versions, entry.Name()))
		}
	}
}
