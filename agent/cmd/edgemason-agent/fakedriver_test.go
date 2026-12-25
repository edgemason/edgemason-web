package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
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
}

func TestMain(m *testing.M) {
	if raw := os.Getenv(fakeDriverEnv); raw != "" {
		var f fakeDriver
		if err := json.Unmarshal([]byte(raw), &f); err != nil {
			panic(err)
		}
		f.run(os.Args[1:])
		os.Exit(0)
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

func (f fakeDriver) trace(line string) {
	out, err := os.OpenFile(f.Trace, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		panic(err)
	}
	defer out.Close()
	fmt.Fprintln(out, line)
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
		os.Exit(3)
	case f.Forever:
		time.Sleep(time.Hour)
	}
	time.Sleep(time.Duration(f.ScanMs) * time.Millisecond)

	for _, recipe := range []string{"fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"} {
		ask(map[string]any{"type": "breakpoint", "step": "building", "recipe": recipe, "inputs_path": inputs, "ranking": []string{}})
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
