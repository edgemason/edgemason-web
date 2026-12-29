package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"syscall"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
)

// pipelineDriver builds the command that runs the pipeline driver with args.
type pipelineDriver func(args ...string) (*exec.Cmd, error)

func installedDriver(goos string) pipelineDriver {
	return func(args ...string) (*exec.Cmd, error) {
		p, err := pysetup.PipelineFor(goos)
		if err != nil {
			return nil, err
		}
		if _, err := os.Stat(p.Python); err != nil {
			return nil, errors.New("Python is not set up on this computer; run the install command again")
		}
		cmd := exec.Command(p.Python, append([]string{"-m", "edgemason_pipeline.driver"}, args...)...)
		cmd.Dir = p.Dir
		return cmd, nil
	}
}

// driverMessage is one line from the driver; see driver.py.
type driverMessage struct {
	Type             string          `json:"type"`
	Step             string          `json:"step,omitempty"`
	Recipe           string          `json:"recipe,omitempty"`
	InputsPath       string          `json:"inputs_path,omitempty"`
	BaselineAccuracy *float64        `json:"baseline_accuracy,omitempty"`
	BaselineTop5     *float64        `json:"baseline_accuracy_top5,omitempty"`
	Ranking          json.RawMessage `json:"ranking,omitempty"`
	Status           string          `json:"status,omitempty"`
	Path             string          `json:"path,omitempty"`
	Accuracy         float64         `json:"accuracy"`
	AccuracyTop5     *float64        `json:"accuracy_top5,omitempty"`
	AccuracyDrop     float64         `json:"accuracy_drop"`
	Reason           string          `json:"reason,omitempty"`
}

// notStartedError means the pipeline never ran, so it says nothing about the test.
type notStartedError struct{ err error }

func (e *notStartedError) Error() string { return e.err.Error() }
func (e *notStartedError) Unwrap() error { return e.err }

// runDriver runs the driver until it ends, calling handle for every message and
// answering "continue" to those that wait. Cancelling ctx kills it and its
// workers. The result
// is nil only after "done"; a problem the driver reported is a driverError, and
// a driver that could not be started gives a notStartedError.
func runDriver(ctx context.Context, driver pipelineDriver, args []string, handle func(driverMessage)) error {
	cmd, err := driver(args...)
	if err != nil {
		return &notStartedError{err}
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	// Only failures to start reach stderr; the driver sends the rest to its log.
	stderr := &tail{}
	cmd.Stderr = stderr
	cmd.WaitDelay = 10 * time.Second
	kill, err := startTree(cmd)
	if err != nil {
		return &notStartedError{fmt.Errorf("start the pipeline: %w; run the install command again", err)}
	}
	// Also when the driver ends by itself: a crashed one leaves workers behind.
	defer kill()
	stopKill := context.AfterFunc(ctx, kill)
	defer stopKill()

	var done bool
	var reported error
	lines := bufio.NewScanner(stdout)
	lines.Buffer(nil, 16<<20) // a layer ranking can be long
	for lines.Scan() {
		var m driverMessage
		if json.Unmarshal(lines.Bytes(), &m) != nil {
			continue
		}
		switch m.Type {
		case "done":
			done = true
		case "error":
			reported = &driverError{m.Reason}
		default:
			handle(m)
			if ctx.Err() == nil && (m.Type == "breakpoint" || m.Type == "candidate") {
				// A driver that is gone shows up as the end of its output.
				_, _ = io.WriteString(stdin, `{"action": "continue"}`+"\n")
			}
		}
	}
	_ = stdin.Close()
	_, _ = io.Copy(io.Discard, stdout)
	waitErr := cmd.Wait()
	switch {
	case ctx.Err() != nil:
		return context.Cause(ctx)
	case reported != nil:
		return reported
	case done:
		return nil
	case killedBySystem(cmd.ProcessState):
		return errOutOfMemory
	}
	return fmt.Errorf("the pipeline stopped unexpectedly (%v) %s", waitErr, strings.TrimSpace(stderr.String()))
}

var errOutOfMemory = errors.New("the computer probably ran out of memory, so the system stopped the preparation." +
	" Close other programs, then start the test again")

// killedBySystem reports a SIGKILL, which Linux and macOS send to take memory
// back. The agent's own kills follow a cancelled context or the driver's end, so
// they are not judged here. Windows has no such signal and this is never true
// there: a program that gets no memory fails by itself, with its own error.
func killedBySystem(state *os.ProcessState) bool {
	if state == nil {
		return false
	}
	status, ok := state.Sys().(syscall.WaitStatus)
	return ok && status.Signaled() && status.Signal() == syscall.SIGKILL
}

type driverError struct{ reason string }

func (e *driverError) Error() string { return e.reason }

// tail keeps the last few kilobytes written to it.
type tail struct{ data []byte }

func (t *tail) Write(p []byte) (int, error) {
	t.data = append(t.data, p...)
	if extra := len(t.data) - 2048; extra > 0 {
		t.data = t.data[extra:]
	}
	return len(p), nil
}

func (t *tail) String() string { return string(t.data) }
