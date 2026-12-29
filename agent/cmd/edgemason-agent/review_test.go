package main

import (
	"errors"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// halfDone leaves a test on this computer with fp32 uploaded and four models
// still to build.
func (s *scanner) halfDone() {
	s.t.Helper()
	driver := s.driver
	driver.HangAt = "int8_k1"
	first := s.startAgent(driver)
	waitFor(s.t, "the first model", func() bool { return s.server.uploaded() == 2 })
	first.kill()
	s.server.forget()
}

// A pipeline that never ran says nothing about the test, so hours of work stay.
func TestAPipelineThatCannotStartKeepsTheTest(t *testing.T) {
	for name, c := range map[string]struct {
		driver pipelineDriver
		want   string
	}{
		"not set up": {func(...string) (*exec.Cmd, error) {
			return nil, errors.New("Python is not set up on this computer; run the install command again")
		}, "Python is not set up"},
		"cannot be started": {func(...string) (*exec.Cmd, error) {
			return exec.Command(filepath.Join(os.TempDir(), "no-such-python")), nil
		}, "start the pipeline"},
	} {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			s.halfDone()
			s.broken = c.driver

			code, out := s.resume()

			if code != 1 || !strings.Contains(out, c.want) || !strings.Contains(out, "install command") ||
				!strings.Contains(out, "Start again") {
				t.Fatalf("exit %d: %s", code, out)
			}
			if slices.Contains(s.server.changes(), "POST fail") {
				t.Fatalf("the test was failed: %v", s.server.changes())
			}
			if len(s.jobFolders()) != 1 {
				t.Fatalf("job folders: %v", s.jobFolders())
			}
		})
	}
}

// waitingScan runs a scan while another test holds the computer, and calls
// meanwhile once the scan is waiting for its turn.
func (s *scanner) waitingScan(meanwhile func(), scan func() (int, string)) (int, string) {
	s.t.Helper()
	release, err := tryLock(filepath.Join(s.data, "scan.lock"))
	if err != nil {
		s.t.Fatal(err)
	}
	type result struct {
		code int
		out  string
	}
	done := make(chan result, 1)
	go func() {
		code, out := scan()
		done <- result{code, out}
	}()
	waitFor(s.t, "the scan to wait", func() bool { return s.server.progress("waiting") > 0 })
	meanwhile()
	release()
	select {
	case got := <-done:
		return got.code, got.out
	case <-time.After(waitTimeout):
		s.t.Fatal("the scan never ended")
		return 0, ""
	}
}

// Files can change while a test waits its turn, which can take hours.
func TestFilesChangedWhileWaitingAreNotMixedIntoUploads(t *testing.T) {
	for name, change := range fileChanges {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			if err := os.MkdirAll(s.data, 0o700); err != nil {
				t.Fatal(err)
			}
			s.halfDone()
			starts := len(s.starts())

			code, out := s.waitingScan(func() { change(s) }, s.resume)

			if code != 1 || !strings.Contains(out, "changed") {
				t.Fatalf("exit %d: %s", code, out)
			}
			if len(s.starts()) != starts || len(s.server.puts()) != 0 || len(s.jobFolders()) != 1 {
				t.Fatalf("starts %q, uploads %v, folders %v", s.starts()[starts:], s.server.puts(), s.jobFolders())
			}
		})
	}
}

func TestFilesChangedWhileWaitingStartOverWhileNothingIsUploaded(t *testing.T) {
	s := newScanner(t)
	if err := os.MkdirAll(s.data, 0o700); err != nil {
		t.Fatal(err)
	}
	s.dialogs.confirmed = []bool{true}
	s.dialogs.files = []string{s.model, s.dataset, s.model, s.dataset}

	code, out := s.waitingScan(
		func() { s.write(s.model, "another model") },
		func() (int, string) { return s.scan(testLink) })

	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	checks := 0
	for _, start := range s.starts() {
		if strings.Contains(start, "--check-only") {
			checks++
		}
	}
	if len(s.dialogs.titles) != 4 || checks != 2 {
		t.Fatalf("file windows %q, driver starts %q", s.dialogs.titles, s.starts())
	}
}

// A test the server has closed leaves nothing behind, however late that is learnt.
func TestAFinishedTestsFolderIsDeletedAtTheNextLaunch(t *testing.T) {
	s := newScanner(t)
	s.server.failUploads("int8_full")
	if code, out := s.approved(); code != 1 || len(s.jobFolders()) != 1 {
		t.Fatalf("exit %d: %s", code, out)
	}
	s.server.status["GET "] = http.StatusConflict

	code, out := s.resume()

	if code != 1 || !strings.Contains(out, "cancelled") || len(s.jobFolders()) != 0 {
		t.Fatalf("exit %d, folders %v: %s", code, s.jobFolders(), out)
	}
}

// Inputs that only arrive at the last try must not leave the models, which were
// held back for them, with a single try each.
func TestModelsHeldBackForTheImagesGetEveryRetry(t *testing.T) {
	s := newScanner(t)
	s.server.fails["PUT inputs"] = 6
	s.server.fails["PUT candidates/fp32"] = 5

	code, out := s.approved()

	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	if n := len(s.server.callsOf("PUT candidates/fp32")); n != 6 {
		t.Fatalf("%d attempts", n)
	}
}

// Old copies go at any later launch, also one that ends early.
func TestOldCopiesAreRemovedByLaunchesThatEndEarly(t *testing.T) {
	for name, setUp := range map[string]func(s *scanner) []string{
		"nothing left to do": func(s *scanner) []string {
			s.server.done["42/inputs"] = "uploaded"
			for _, recipe := range allRecipes {
				s.server.done["42/"+recipe] = "uploaded"
			}
			return []string{testLink}
		},
		"account declined":   func(*scanner) []string { return []string{testLink} },
		"file window closed": func(s *scanner) []string { s.dialogs.confirmed = []bool{true}; return []string{testLink} },
		"finished test": func(s *scanner) []string {
			s.server.status["GET "] = http.StatusConflict
			return []string{testLink}
		},
	} {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			dir := filepath.Join(s.data, "jobs", "old")
			if err := os.MkdirAll(dir, 0o700); err != nil {
				t.Fatal(err)
			}
			week := time.Now().Add(-8 * 24 * time.Hour)
			if err := os.Chtimes(dir, week, week); err != nil {
				t.Fatal(err)
			}

			s.scan(setUp(s)...)

			if left := s.jobFolders(); slices.Contains(left, "old") {
				t.Fatalf("job folders = %v", left)
			}
		})
	}
}
