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
