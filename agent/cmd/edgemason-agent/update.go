package main

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
	"github.com/MayankDew08/edgemason-web/agent/internal/selfupdate"
)

// releaseURL is where the releases are. The server cannot change it; it is a
// variable only so that tests of the self-update can build an agent that
// downloads from them.
var releaseURL = "https://github.com/edgemason/edgemason-web/releases/download"

// handOff means that this test goes on in another agent program.
type handOff struct{ agent string }

func (h *handOff) Error() string { return "the test goes on in " + h.agent }

// continueIn runs the scan again with another agent, and ends with its result.
// flags are the arguments before the link.
func (r *scanRun) continueIn(agent string, flags []string) (int, error) {
	// A second launch may have saved a newer token than this link's, and the
	// other agent forgets saved ones, so its link has to carry it.
	token := r.link.token
	if data, err := os.ReadFile(r.tokenFile()); err == nil && scanTokenPattern.Match(data) {
		token = string(data)
	}
	link := "edgemason-agent://scan?job=" + strconv.FormatInt(r.link.jobID, 10) + "&token=" + token
	cmd := exec.Command(agent, append(append([]string{"scan"}, flags...), link)...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, r.stdout, r.stderr
	err := cmd.Run()
	var exit *exec.ExitError
	switch {
	case err == nil:
		return 0, nil
	case errors.As(err, &exit):
		return exit.ExitCode(), nil
	}
	r.tell("EdgeMason could not start %s: %v", agent, err)
	return 1, nil
}

// workDone reports whether this test has results already. They all have to come
// from one version of the agent, so such a test is never updated.
func (r *scanRun) workDone() bool {
	return r.uploadedSomething() || r.state != nil && r.state.hasResults()
}

// startedWith returns the kept copy of the older or newer agent that started
// this test and has to finish it, or "" if this one carries on.
func (r *scanRun) startedWith() string {
	if r.state == nil || r.state.AgentVersion == "" || r.state.AgentVersion == doctor.AgentVersion ||
		!r.workDone() || !selfupdate.IsInstalled(r.deps.goos, r.deps.exe) {
		return ""
	}
	kept, err := pysetup.KeptAgent(r.deps.goos, r.state.AgentVersion)
	if err != nil {
		return ""
	}
	if _, err := os.Stat(kept); err != nil {
		return ""
	}
	return kept
}

// update installs the release the server expects, if it is newer than this
// agent, and returns the agent that should run the test instead. It returns ""
// if this one should, which after a failed update it still can.
func (r *scanRun) update(ctx context.Context) string {
	want := r.job.ExpectedAgentVersion
	if !selfupdate.Older(doctor.AgentVersion, want) || !selfupdate.IsInstalled(r.deps.goos, r.deps.exe) {
		return ""
	}
	installed, err := selfupdate.InstalledPath(r.deps.goos)
	if err == nil {
		// Another test may have updated it while this one waited.
		if version, err := selfupdate.Version(ctx, installed); err == nil && !selfupdate.Older(version, want) {
			return installed
		}
		err = r.install(ctx, want, installed)
	}
	if err == nil {
		return installed
	}
	if ctx.Err() == nil {
		r.updateFailed(err)
	}
	return ""
}

func (r *scanRun) install(ctx context.Context, version, installed string) error {
	ctx, cancel := context.WithTimeout(ctx, setupScanTimeout)
	defer cancel()
	dir, err := pysetup.VersionDir(r.deps.goos, version)
	if err != nil {
		return err
	}
	_, statErr := os.Stat(dir)
	fresh := errors.Is(statErr, fs.ErrNotExist)
	fmt.Fprintf(r.stdout, "Updating EdgeMason to version %s.\n", version)
	err = r.deps.release.Install(ctx, version, installed, func(agent string) error {
		// The new agent carries its own pipeline, so it sets that up itself.
		cmd := exec.CommandContext(ctx, agent, "setup-scan", "--prepare")
		cmd.Stdout, cmd.Stderr = r.stdout, r.stderr
		cmd.WaitDelay = setupScanTimeout / 100
		return cmd.Run()
	})
	if err != nil {
		if fresh {
			_ = os.RemoveAll(dir) // half a setup only takes space
		}
		return err
	}
	r.removeOldVersions(doctor.AgentVersion, version)
	return nil
}

// updateFailed tells the user without holding up the test.
func (r *scanRun) updateFailed(cause error) {
	text := "EdgeMason could not update itself, so this test runs on version " + doctor.AgentVersion + "."
	fmt.Fprintf(r.stderr, "%s\nThe reason: %v\n", text, cause)
	if r.attended() {
		r.windows.Add(1)
		go func() {
			defer r.windows.Done()
			r.deps.dialogs.show(windowTitle, text)
		}()
	}
}

// removeOldVersions keeps the versions in keep, and those that unfinished tests
// on this computer were started with.
func (r *scanRun) removeOldVersions(keep ...string) {
	jobs, _ := os.ReadDir(filepath.Join(r.deps.dataDir, "jobs"))
	for _, job := range jobs {
		if state, err := loadState(filepath.Join(r.deps.dataDir, "jobs", job.Name())); err == nil && state != nil {
			keep = append(keep, state.AgentVersion)
		}
	}
	versions, err := pysetup.VersionsDir(r.deps.goos)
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
