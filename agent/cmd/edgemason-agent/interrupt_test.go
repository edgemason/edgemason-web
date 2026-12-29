package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/agentfile"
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

	if code != 1 || !strings.Contains(out, "cancelled") || strings.Contains(out, "memory") || len(s.jobFolders()) != 0 {
		t.Fatalf("exit %d, folders %v: %s", code, s.jobFolders(), out)
	}
	time.Sleep(300 * time.Millisecond)
	before := size()
	time.Sleep(300 * time.Millisecond)
	if now := size(); now != before {
		t.Fatal("a worker of the pipeline is still running")
	}
}

// stoppedFromOutside runs a scan and sends sig to the pipeline process from
// outside, as the system does when it wants the memory back. It returns what the
// scan printed and the reason the server was given.
func (s *scanner) stoppedFromOutside(sig os.Signal) (out, reason string) {
	s.t.Helper()
	if runtime.GOOS == "windows" {
		s.t.Skip("Windows has no signals")
	}
	s.driver.Pid = filepath.Join(s.t.TempDir(), "driver.pid")
	s.dialogs.files = []string{s.model, s.dataset}
	sent := make(chan error, 1)
	go func() {
		for start := time.Now(); time.Since(start) < waitTimeout; time.Sleep(10 * time.Millisecond) {
			data, err := os.ReadFile(s.driver.Pid)
			if err != nil {
				continue
			}
			// The fake driver that this scan started, and nothing else.
			pid, err := strconv.Atoi(string(data))
			if err == nil {
				var process *os.Process
				if process, err = os.FindProcess(pid); err == nil {
					err = process.Signal(sig)
				}
			}
			sent <- err
			return
		}
		sent <- errors.New("the pipeline did not start")
	}()

	code, out := s.scan("--approve-account", aliceEmail, testLink)

	if err := <-sent; err != nil {
		s.t.Fatal(err)
	}
	failed := s.server.all(func(c received) bool { return c.call == "POST fail" })
	if code != 1 || len(failed) != 1 || len(s.jobFolders()) != 0 {
		s.t.Fatalf("exit %d, calls %v, folders %v: %s", code, s.server.changes(), s.jobFolders(), out)
	}
	return out, failed[0].fields["reason"]
}

func TestAPipelineKilledByTheSystemSaysMemoryRanOut(t *testing.T) {
	s := newScanner(t)

	_, reason := s.stoppedFromOutside(os.Kill)

	want := "the computer probably ran out of memory, so the system stopped the preparation." +
		" Close other programs, then start the test again"
	if reason != want {
		t.Errorf("the website got %q", reason)
	}
	if n := len(s.dialogs.shown); n == 0 || s.dialogs.shown[n-1] != "this test failed: "+want {
		t.Errorf("windows: %q", s.dialogs.shown)
	}
}

func TestAPipelineEndedByAnotherSignalKeepsItsDetail(t *testing.T) {
	s := newScanner(t)

	_, reason := s.stoppedFromOutside(syscall.SIGTERM)

	if reason != "the pipeline stopped unexpectedly (signal: terminated) " {
		t.Errorf("reason = %q", reason)
	}
}

func TestAPipelineThatCrashesReportsItsExitStatusAndOutput(t *testing.T) {
	s := newScanner(t)
	s.driver.Die, s.driver.Stderr = true, "Traceback: boom\n"

	s.approved()

	failed := s.server.all(func(c received) bool { return c.call == "POST fail" })
	if len(failed) != 1 || failed[0].fields["reason"] != "the pipeline stopped unexpectedly (exit status 3) Traceback: boom" {
		t.Errorf("sent %v", failed)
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

// G9: uploads made elsewhere, or before this computer's copy was lost, came from
// files and a ranking it does not know, so nothing may be built to join them.
func TestUploadsWithoutLocalStateStopTheTest(t *testing.T) {
	for name, delivered := range map[string][2]string{
		"the images":          {"inputs", "uploaded"},
		"a model":             {"fp32", "uploaded"},
		"a skipped candidate": {"int8_k2", "skipped"},
		"a failed candidate":  {"int8_k4", "failed"},
	} {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			s.server.done["42/"+delivered[0]] = delivered[1]
			s.dialogs.files = []string{s.model, s.dataset}

			code, out := s.approved()

			if code != 1 || !strings.Contains(out, "parts of it are already uploaded") {
				t.Fatalf("exit %d: %s", code, out)
			}
			// Files named on the command line must not get round it, nor be asked for.
			if code, out := s.resume(); code != 1 || len(s.dialogs.shown) != 1 {
				t.Fatalf("exit %d, shown %q: %s", code, s.dialogs.shown, out)
			}
			if len(s.dialogs.titles) != 0 || strings.Join(s.starts(), "") != "" || len(s.server.changes()) != 0 ||
				len(s.jobFolders()) != 0 {
				t.Fatalf("windows %q, starts %q, sent %v, folders %v",
					s.dialogs.titles, s.starts(), s.server.changes(), s.jobFolders())
			}
		})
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

func (s *fakeServer) callsOf(call string) []received {
	return s.all(func(c received) bool { return c.call == call })
}

// accept makes the server take only this token, as after Start again.
func (s *fakeServer) accept(token string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.tokens = []string{token}
}

// G4: after a 401 the saved token is read again, once.
func TestARefusedTokenIsReplacedByANewerSavedOne(t *testing.T) {
	for _, refused := range []string{"POST progress", "PUT inputs", "PUT candidates/int8_k1"} {
		t.Run(refused, func(t *testing.T) {
			s := newScanner(t)
			var once sync.Once
			s.server.hook = func(call string) {
				if call != refused {
					return
				}
				once.Do(func() {
					// What a second launch does.
					s.server.accept(newToken)
					s.write(filepath.Join(s.data, "jobs", s.jobFolders()[0], "token"), newToken)
				})
			}

			if code, out := s.approved(); code != 0 {
				t.Fatalf("exit %d: %s", code, out)
			}
			if len(s.jobFolders()) != 0 {
				t.Fatalf("folders = %v", s.jobFolders())
			}
		})
	}
}

// The server ends the old token before the second launch has saved the new one.
func TestARefusedTokenWaitsAMomentForTheNewerOne(t *testing.T) {
	s := newScanner(t)
	var once sync.Once
	s.server.hook = func(call string) {
		if call != "PUT candidates/fp32" {
			return
		}
		once.Do(func() {
			s.server.accept(newToken)
			file := filepath.Join(s.data, "jobs", s.jobFolders()[0], "token")
			time.AfterFunc(30*time.Millisecond, func() { _ = agentfile.WriteAtomically(file, []byte(newToken), 0o600) })
		})
	}

	if code, out := s.approved(); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
}

func TestASecondRefusalStopsAndKeepsTheFiles(t *testing.T) {
	s := newScanner(t)
	// Only the upload is refused, so that no check-in beside it can be the one to
	// stop the scan first.
	s.server.status["PUT inputs"] = http.StatusUnauthorized
	var once sync.Once
	s.server.hook = func(call string) {
		if call != "PUT inputs" {
			return
		}
		once.Do(func() {
			s.write(filepath.Join(s.data, "jobs", s.jobFolders()[0], "token"), newToken)
		})
	}

	code, out := s.approved()

	if code != 1 || !strings.Contains(out, "Start again") || len(s.jobFolders()) != 1 {
		t.Fatalf("exit %d, folders %v: %s", code, s.jobFolders(), out)
	}
	tried := s.server.callsOf("PUT inputs")
	if len(tried) != 2 || tried[0].token != testScanToken || tried[1].token != newToken {
		t.Fatalf("attempts = %v", tried)
	}
	if slices.Contains(s.server.changes(), "POST fail") {
		t.Fatalf("the test was failed: %v", s.server.changes())
	}
}

// G7: losing the connection does not stop a scan, and uploads work later.
func TestALostConnectionDuringTheScanIsSurvived(t *testing.T) {
	s := newScanner(t)
	s.checkIn = 20 * time.Millisecond
	s.driver.ScanMs = 300
	setDown := func(down bool) {
		s.server.mu.Lock()
		defer s.server.mu.Unlock()
		s.server.down = down
	}
	var once sync.Once
	s.server.hook = func(call string) {
		if s.server.progressOf("42", "scanning") > 0 {
			once.Do(func() {
				setDown(true)
				time.AfterFunc(200*time.Millisecond, func() { setDown(false) })
			})
		}
	}

	if code, out := s.approved(); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	if got := s.server.puts(); len(got) != 6 {
		t.Fatalf("uploads = %v", got)
	}
}

func TestAnUploadIsTriedAgainWithGrowingWaitsAndOnceMoreAtTheEnd(t *testing.T) {
	for _, c := range []struct {
		name            string
		fails, attempts int
		code            int
	}{
		{"the fifth retry works", 5, 6, 0},
		{"the pass at the end works", 6, 7, 0},
		{"nothing works", 100, 7, 1},
	} {
		for _, call := range []string{"PUT candidates/fp32", "PUT inputs", "POST candidates/int8_k1/outcome"} {
			t.Run(c.name+", "+call, func(t *testing.T) {
				s := newScanner(t)
				s.driver.Skipped = map[string]string{"int8_k1": "too_big"}
				s.server.fails[call] = c.fails

				code, out := s.approved()

				if code != c.code {
					t.Fatalf("exit %d: %s", code, out)
				}
				tried := s.server.callsOf(call)
				if len(tried) != c.attempts {
					t.Fatalf("%d attempts", len(tried))
				}
				for i, wait := 1, time.Millisecond; i < 6; i, wait = i+1, wait*2 {
					if gap := tried[i].at.Sub(tried[i-1].at); gap < wait {
						t.Errorf("retry %d came after %v, not %v", i, gap, wait)
					}
				}
				// Building carried on, and everything else still arrived. Without
				// the images the server takes no model, but all are built.
				if c.code != 0 && call == "PUT inputs" {
					built := filepath.Join(s.data, "jobs", s.jobFolders()[0], "int8_full.onnx")
					if _, err := os.Stat(built); err != nil {
						t.Error("int8_full was not built")
					}
				} else if len(s.server.callsOf("PUT candidates/int8_full")) == 0 {
					t.Error("int8_full was never sent")
				}
				if kept := len(s.jobFolders()) != 0; kept != (c.code != 0) {
					t.Errorf("folders = %v", s.jobFolders())
				}
				if c.code != 0 && !strings.Contains(out, "Start again") {
					t.Errorf("output: %s", out)
				}
			})
		}
	}
}

func TestARefusedUploadIsNotRetriedAtOnce(t *testing.T) {
	s := newScanner(t)
	s.server.status["PUT candidates/fp32"] = http.StatusBadRequest

	s.approved()

	// Once, and once more at the end.
	if n := len(s.server.callsOf("PUT candidates/fp32")); n != 2 {
		t.Fatalf("%d attempts", n)
	}
}
