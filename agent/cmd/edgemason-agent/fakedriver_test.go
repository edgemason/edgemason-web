package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

// The test binary also stands in for the pipeline driver: a real child process
// that speaks the driver's messages and builds nothing.
const fakeDriverEnv = "EDGEMASON_FAKE_DRIVER"

type fakeDriver struct {
	Trace   string            // every start's arguments and answers are appended here
	ScanMs  int               // how long the layer scan takes
	Error   string            // reported instead of scanning
	Die     bool              // exit without a word instead of scanning
	Forever bool              // never finish the layer scan
	Skipped map[string]string // recipe -> reason
	Failed  map[string]string
	HangAt  string // stop for good before building this recipe
	Workers string // start a worker process that keeps writing to this file
	Pid     string // write the driver's process number here, then never finish
	Stderr  string // printed just before dying
}

// It can also stand in for a whole agent, so that one can be killed, and for a
// worker process of the pipeline.
const (
	fakeAgentEnv  = "EDGEMASON_FAKE_AGENT"
	fakeWorkerEnv = "EDGEMASON_FAKE_WORKER"
)

func TestMain(m *testing.M) {
	if file := os.Getenv(fakeWorkerEnv); file != "" {
		for start := time.Now(); time.Since(start) < time.Minute; time.Sleep(20 * time.Millisecond) {
			appendLine(file, "working")
		}
		os.Exit(0)
	}
	if raw := os.Getenv(fakeDriverEnv); raw != "" {
		var f fakeDriver
		if err := json.Unmarshal([]byte(raw), &f); err != nil {
			panic(err)
		}
		f.run(os.Args[1:])
		os.Exit(0)
	}
	if raw := os.Getenv(fakeAgentEnv); raw != "" {
		var agent fakeAgent
		if err := json.Unmarshal([]byte(raw), &agent); err != nil {
			panic(err)
		}
		deps := scanDeps{
			installation: installation{goos: "linux"}, dialogs: &fakeDialogs{}, driver: agent.Driver.command,
			dataDir: agent.Data, client: newScanHTTPClient(),
			checkIn: 20 * time.Millisecond, stall: time.Minute, lockPoll: 10 * time.Millisecond,
			retryWait: time.Millisecond, tokenWait: 100 * time.Millisecond,
		}
		code, err := runScan(os.Args[1:], os.Stdout, os.Stderr, deps)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
		}
		os.Exit(code)
	}
	os.Exit(m.Run())
}

func flagValue(args []string, name string) string {
	for i, arg := range args {
		if arg == name && i+1 < len(args) {
			return args[i+1]
		}
	}
	return ""
}

type fakeAgent struct {
	Data   string
	Driver fakeDriver
}

func (f fakeDriver) command(args ...string) (*exec.Cmd, error) {
	raw, err := json.Marshal(f)
	if err != nil {
		return nil, err
	}
	cmd := exec.Command(os.Args[0], args...)
	cmd.Env = append(os.Environ(), fakeDriverEnv+"="+string(raw))
	return cmd, nil
}

func appendLine(path, line string) {
	out, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		panic(err)
	}
	defer out.Close()
	fmt.Fprintln(out, line)
}

func (f fakeDriver) trace(line string) { appendLine(f.Trace, line) }

// hang waits to be killed. Like the real driver it also ends when the agent
// that started it is gone.
func hang() {
	parent := os.Getppid()
	for start := time.Now(); time.Since(start) < time.Minute && os.Getppid() == parent; {
		time.Sleep(20 * time.Millisecond)
	}
	os.Exit(3)
}

func (f fakeDriver) run(args []string) {
	f.trace(strings.Join(args, " "))
	say := func(message map[string]any) {
		line, _ := json.Marshal(message)
		fmt.Println(string(line))
	}
	answers := bufio.NewScanner(os.Stdin)
	ask := func(message map[string]any) {
		say(message)
		if !answers.Scan() || !strings.Contains(answers.Text(), `"continue"`) {
			say(map[string]any{"type": "stopped"})
			os.Exit(0)
		}
	}

	// A file starting with "bad" fails the checks.
	for _, name := range []string{"--model", "--dataset"} {
		data, err := os.ReadFile(flagValue(args, name))
		if err != nil || strings.HasPrefix(string(data), "bad") {
			say(map[string]any{"type": "error", "reason": name[2:] + " is not valid"})
			os.Exit(1)
		}
	}
	for _, arg := range args {
		if arg == "--check-only" {
			say(map[string]any{"type": "done", "eval_warnings": []string{}})
			return
		}
	}

	work := flagValue(args, "--work-dir")
	ask(map[string]any{"type": "breakpoint", "step": "validating"})
	ask(map[string]any{"type": "breakpoint", "step": "baseline"})
	ask(map[string]any{"type": "breakpoint", "step": "scanning", "baseline_accuracy": 0.9, "baseline_accuracy_top5": 0.99})
	inputs := filepath.Join(work, "inputs.npy")
	os.WriteFile(inputs, []byte("the images"), 0o600)
	switch {
	case f.Error != "":
		say(map[string]any{"type": "error", "reason": f.Error})
		os.Exit(1)
	case f.Die:
		fmt.Fprint(os.Stderr, f.Stderr)
		os.Exit(3)
	case f.Pid != "":
		os.WriteFile(f.Pid+".tmp", []byte(strconv.Itoa(os.Getpid())), 0o600)
		os.Rename(f.Pid+".tmp", f.Pid)
		hang()
	case f.Forever:
		if f.Workers != "" {
			worker := exec.Command(os.Args[0])
			worker.Env = append(os.Environ(), fakeWorkerEnv+"="+f.Workers)
			if err := worker.Start(); err != nil {
				panic(err)
			}
		}
		hang()
	}
	time.Sleep(time.Duration(f.ScanMs) * time.Millisecond)

	// As in the real driver, a saved ranking replaces the scan.
	ranking := json.RawMessage(`[{"node":"conv1","sensitivity":0.5}]`)
	if file := flagValue(args, "--ranking-file"); file != "" {
		data, err := os.ReadFile(file)
		if err != nil {
			panic(err)
		}
		ranking = data
	} else {
		f.trace("scanned")
	}
	only := allRecipes
	for i, arg := range args {
		if arg == "--only" {
			only = strings.Split(args[i+1], ",")
		}
	}
	if slices.Equal(only, []string{""}) {
		only = nil
		ask(map[string]any{"type": "breakpoint", "step": "building", "inputs_path": inputs, "ranking": ranking})
	}
	for _, recipe := range allRecipes {
		if !slices.Contains(only, recipe) {
			continue
		}
		if recipe == f.HangAt {
			hang()
		}
		ask(map[string]any{"type": "breakpoint", "step": "building", "recipe": recipe, "inputs_path": inputs, "ranking": ranking})
		result := map[string]any{"type": "candidate", "recipe": recipe}
		if reason := f.Skipped[recipe]; reason != "" {
			result["status"], result["reason"] = "skipped", reason
		} else if reason := f.Failed[recipe]; reason != "" {
			result["status"], result["reason"] = "failed", reason
		} else {
			path := filepath.Join(work, recipe+".onnx")
			os.WriteFile(path, []byte("model "+recipe), 0o600)
			result["status"], result["path"] = "built", path
			result["accuracy"], result["accuracy_top5"], result["accuracy_drop"] = 0.89, 0.98, 0.01
		}
		ask(result)
	}
	say(map[string]any{"type": "done", "eval_warnings": []string{}})
}
