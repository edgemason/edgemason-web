package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

const (
	newToken    = "st_new"
	newLink     = "edgemason-agent://scan?job=42&token=" + newToken
	otherLink   = "edgemason-agent://scan?job=43&token=" + testScanToken
	aliceEmail  = "alice@example.com"
	waitTimeout = 30 * time.Second
)

// waitFor gives another goroutine or process time to get somewhere.
func waitFor(t *testing.T, what string, done func() bool) {
	t.Helper()
	for start := time.Now(); !done(); time.Sleep(10 * time.Millisecond) {
		if time.Since(start) > waitTimeout {
			t.Fatalf("timed out waiting for %s", what)
		}
	}
}

type agentProcess struct {
	cmd    *exec.Cmd
	output bytes.Buffer
}

// startAgent runs a scan of job 42 in its own process, so that it can be killed.
func (s *scanner) startAgent(driver fakeDriver) *agentProcess {
	s.t.Helper()
	raw, err := json.Marshal(fakeAgent{Data: s.data, Driver: driver})
	if err != nil {
		s.t.Fatal(err)
	}
	p := &agentProcess{cmd: exec.Command(os.Args[0],
		"--model", s.model, "--dataset", s.dataset, "--approve-account", aliceEmail, testLink)}
	p.cmd.Env = append(os.Environ(), fakeAgentEnv+"="+string(raw))
	p.cmd.Stdout, p.cmd.Stderr = &p.output, &p.output
	p.cmd.WaitDelay = 10 * time.Second
	if err := p.cmd.Start(); err != nil {
		s.t.Fatal(err)
	}
	s.t.Cleanup(p.kill)
	return p
}

func (p *agentProcess) kill() {
	_ = p.cmd.Process.Kill()
	_ = p.cmd.Wait()
}

// uploaded is what the server has stored.
func (s *fakeServer) uploaded() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.done)
}

func (s *fakeServer) progressOf(job, step string) int {
	return len(s.all(func(c received) bool {
		return c.call == "POST progress" && c.job == job && c.fields["step"] == step
	}))
}

// runningHolder starts an agent that holds the lock in the middle of job 42.
func (s *scanner) runningHolder() *agentProcess {
	s.t.Helper()
	driver := s.driver
	driver.HangAt = "int8_k1"
	holder := s.startAgent(driver)
	waitFor(s.t, "the first scan", func() bool { return s.server.uploaded() == 2 })
	return holder
}

// G6: the same test is handed the new token and the second launch ends.
func TestASecondLaunchOfTheSameTestHandsOverTheToken(t *testing.T) {
	s := newScanner(t)
	s.server.tokens = []string{testScanToken, newToken}
	s.runningHolder()
	starts := len(s.starts())

	code, out := s.scan(newLink)

	if code != 0 || !strings.Contains(out, "already running") {
		t.Fatalf("exit %d: %s", code, out)
	}
	if len(s.dialogs.asked)+len(s.dialogs.titles) != 0 || len(s.starts()) != starts {
		t.Fatalf("asked %q, windows %q, driver starts %q", s.dialogs.asked, s.dialogs.titles, s.starts())
	}
	folders := s.jobFolders()
	if len(folders) != 1 {
		t.Fatalf("job folders: %v", folders)
	}
	saved, err := os.ReadFile(filepath.Join(s.data, "jobs", folders[0], "token"))
	if err != nil || string(saved) != newToken {
		t.Fatalf("saved token = %q, %v", saved, err)
	}
}

// G6 and G10: another test waits its turn, checking in, and gets the lock when
// its holder is killed.
func TestADifferentTestWaitsUntilTheLockIsFree(t *testing.T) {
	s := newScanner(t)
	s.checkIn = 20 * time.Millisecond
	holder := s.runningHolder()

	type result struct {
		code int
		out  string
	}
	second := make(chan result, 1)
	go func() {
		code, out := s.scan("--model", s.model, "--dataset", s.dataset, "--approve-account", aliceEmail, otherLink)
		second <- result{code, out}
	}()
	waitFor(t, "check-ins while waiting", func() bool { return s.server.progressOf("43", "waiting") >= 3 })
	if steps := s.server.progressOf("43", "validating"); steps != 0 {
		t.Fatalf("the second scan ran beside the first")
	}
	holder.kill()

	select {
	case got := <-second:
		if got.code != 0 {
			t.Fatalf("exit %d: %s", got.code, got.out)
		}
	case <-time.After(waitTimeout):
		t.Fatal("the second scan never got the lock")
	}
	sent := s.server.all(func(c received) bool { return c.job == "43" && strings.HasPrefix(c.call, "PUT") })
	var calls []string
	for _, c := range sent {
		calls = append(calls, c.call)
	}
	if len(calls) != 6 || !slices.Contains(calls, "PUT candidates/int8_full") {
		t.Fatalf("calls = %v", calls)
	}
}

// G5: a job cancelled during a long scan stops the pipeline and its workers.
func TestCancelDuringTheScanStopsEveryProcess(t *testing.T) {
	s := newScanner(t)
	s.checkIn = 20 * time.Millisecond
	s.driver.Forever = true
	s.driver.Workers = filepath.Join(t.TempDir(), "worker.log")
	size := func() int64 {
		info, err := os.Stat(s.driver.Workers)
		if err != nil {
			return 0
		}
		return info.Size()
	}
	// Cancelled once the worker is at work.
	s.server.hook = func(call string) {
		if call == "POST progress" && size() > 0 {
			s.server.mu.Lock()
			s.server.status[call] = http.StatusConflict
			s.server.mu.Unlock()
		}
	}

	code, out := s.approved()

	if code != 1 || !strings.Contains(out, "cancelled") || len(s.jobFolders()) != 0 {
		t.Fatalf("exit %d, folders %v: %s", code, s.jobFolders(), out)
	}
	time.Sleep(300 * time.Millisecond)
	before := size()
	time.Sleep(300 * time.Millisecond)
	if now := size(); now != before {
		t.Fatal("a worker of the pipeline is still running")
	}
}

// resume runs the scan again as a link does: no files and no approval given.
func (s *scanner) resume() (int, string) {
	s.t.Helper()
	return s.scan(testLink)
}

func (s *fakeServer) puts() []string {
	var out []string
	for _, c := range s.all(func(c received) bool { return strings.HasPrefix(c.call, "PUT") }) {
		out = append(out, c.call)
	}
	return out
}

func (s *fakeServer) forget() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.calls = nil
}

// failUploads makes every upload fail.
func (s *fakeServer) failUploads(recipes ...string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	clear(s.status)
	for _, recipe := range recipes {
		if recipe == "inputs" {
			s.status["PUT inputs"] = http.StatusBadGateway
		} else {
			s.status["PUT candidates/"+recipe] = http.StatusBadGateway
		}
	}
}

// G2: killed after 2 of 5, the next launch builds only 3 and does not scan again.
func TestAResumeBuildsOnlyWhatIsMissingAndDoesNotScanAgain(t *testing.T) {
	s := newScanner(t)
	driver := s.driver
	driver.HangAt = "int8_k2"
	first := s.startAgent(driver)
	waitFor(t, "two models", func() bool { return s.server.uploaded() == 3 })
	first.kill()
	starts := len(s.starts())
	s.server.forget()
	ranking, err := os.ReadFile(filepath.Join(s.data, "jobs", s.jobFolders()[0], "state.json"))
	if err != nil || !strings.Contains(string(ranking), "conv1") {
		t.Fatalf("state.json = %s, %v", ranking, err)
	}

	if code, out := s.resume(); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}

	again := s.starts()[starts:]
	if len(again) != 1 || !strings.Contains(again[0], "--only int8_k2,int8_k4,int8_full") ||
		!strings.Contains(again[0], "--ranking-file ") || !strings.Contains(again[0], "--model "+s.model) {
		t.Fatalf("driver starts = %q", again)
	}
	if s.scans() != 1 {
		t.Errorf("%d scans", s.scans())
	}
	want := []string{"PUT candidates/int8_k2", "PUT candidates/int8_k4", "PUT candidates/int8_full"}
	if got := s.server.puts(); !slices.Equal(got, want) {
		t.Errorf("uploads = %v", got)
	}
	if len(s.dialogs.titles)+len(s.dialogs.asked) != 0 || len(s.jobFolders()) != 0 {
		t.Errorf("windows %q %q, folders %v", s.dialogs.titles, s.dialogs.asked, s.jobFolders())
	}
}

// G3: everything built, only the uploads are left.
func TestAResumeWithEverythingBuiltUploadsWithoutStartingPython(t *testing.T) {
	for name, fail := range map[string][]string{
		"the models":     allRecipes,
		"and the images": append([]string{"inputs"}, allRecipes...),
	} {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			s.driver.Skipped = map[string]string{"int8_k2": "too_big"}
			s.server.failUploads(fail...)
			if code, out := s.approved(); code != 1 || len(s.jobFolders()) != 1 {
				t.Fatalf("exit %d: %s", code, out)
			}
			starts := len(s.starts())
			s.server.failUploads()
			s.server.forget()

			if code, out := s.resume(); code != 0 {
				t.Fatalf("exit %d: %s", code, out)
			}

			if now := s.starts(); len(now) != starts {
				t.Fatalf("Python was started: %q", now[starts:])
			}
			want := []string{
				"PUT candidates/fp32", "PUT candidates/int8_k1",
				"PUT candidates/int8_k4", "PUT candidates/int8_full",
			}
			if slices.Contains(fail, "inputs") {
				want = append([]string{"PUT inputs"}, want...)
			}
			if got := s.server.puts(); !slices.Equal(got, want) {
				t.Errorf("uploads = %v", got)
			}
			if len(s.jobFolders()) != 0 {
				t.Errorf("folders = %v", s.jobFolders())
			}
		})
	}
}

// changes are ways the chosen files can stop being the ones a test started with.
var fileChanges = map[string]func(s *scanner){
	"rewritten": func(s *scanner) { s.write(s.model, "another model") },
	"touched": func(s *scanner) {
		later := time.Now().Add(time.Hour)
		if err := os.Chtimes(s.dataset, later, later); err != nil {
			s.t.Fatal(err)
		}
	},
	"deleted": func(s *scanner) {
		if err := os.Remove(s.model); err != nil {
			s.t.Fatal(err)
		}
		s.model += ".new"
		s.write(s.model, "another model")
	},
}

// G9: with nothing uploaded, changed files mean starting over.
func TestChangedFilesStartOverWhileNothingIsUploaded(t *testing.T) {
	for name, change := range fileChanges {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			s.server.failUploads(append([]string{"inputs"}, allRecipes...)...)
			if code, out := s.approved(); code != 1 {
				t.Fatalf("exit %d: %s", code, out)
			}
			starts := len(s.starts())
			s.server.failUploads()
			change(s)
			s.dialogs.files = []string{s.model, s.dataset}

			if code, out := s.resume(); code != 0 {
				t.Fatalf("exit %d: %s", code, out)
			}

			again := s.starts()[starts:]
			if len(s.dialogs.titles) != 2 || len(again) != 2 || s.scans() != 2 ||
				strings.Contains(again[1], "--only") || strings.Contains(again[1], "--ranking-file") {
				t.Fatalf("windows %q, driver starts %q", s.dialogs.titles, again)
			}
		})
	}
}

// G9: once something is uploaded, models from other files must not join it.
func TestChangedFilesStopATestThatHasUploads(t *testing.T) {
	for name, change := range fileChanges {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			s.server.failUploads("int8_full")
			if code, out := s.approved(); code != 1 {
				t.Fatalf("exit %d: %s", code, out)
			}
			starts := len(s.starts())
			s.server.failUploads()
			s.server.forget()
			change(s)

			code, out := s.resume()

			if code != 1 || !strings.Contains(out, "changed") {
				t.Fatalf("exit %d: %s", code, out)
			}
			if len(s.starts()) != starts || len(s.server.changes()) != 0 || len(s.jobFolders()) != 1 {
				t.Fatalf("starts %q, sent %v, folders %v", s.starts()[starts:], s.server.changes(), s.jobFolders())
			}
		})
	}
}

// Other files named on the command line are a change too.
func TestOtherFilesOnTheCommandLineDoNotJoinAnUpload(t *testing.T) {
	s := newScanner(t)
	s.server.failUploads("int8_full")
	s.approved()
	s.server.forget()
	other := s.model + ".other"
	s.write(other, "a model")

	code, out := s.scan("--model", other, "--dataset", s.dataset, testLink)

	if code != 1 || len(s.server.changes()) != 0 {
		t.Fatalf("exit %d, sent %v: %s", code, s.server.changes(), out)
	}
}

// Start again on a test whose computer part is over asks for nothing.
func TestNothingLeftToDoAsksForNoFiles(t *testing.T) {
	s := newScanner(t)
	s.approved()
	starts := len(s.starts())

	code, out := s.resume()

	if code != 0 || len(s.starts()) != starts || len(s.dialogs.titles) != 0 || len(s.jobFolders()) != 0 {
		t.Fatalf("exit %d, windows %q, folders %v: %s", code, s.dialogs.titles, s.jobFolders(), out)
	}
}
