// Fakecomputer stands in for the two programs an update runs, telling them apart
// by its own file name. As "uv" it "installs" a Python environment, which is a
// copy of itself. As that Python it plays the pipeline driver, and records in
// $FAKE_TRACE the folder each scan ran from.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
)

func main() {
	exe, err := os.Executable()
	if err != nil {
		panic(err)
	}
	if strings.HasPrefix(filepath.Base(exe), "uv") {
		uv(exe)
		return
	}
	driver(os.Args[1:])
}

func uv(exe string) {
	if os.Getenv("FAKE_UV_FAIL") != "" {
		fmt.Fprintln(os.Stderr, "error: Request failed: the network is unreachable")
		os.Exit(2)
	}
	python := filepath.Join(os.Getenv("UV_PROJECT_ENVIRONMENT"), "bin", "python3")
	if runtime.GOOS == "windows" {
		python = filepath.Join(os.Getenv("UV_PROJECT_ENVIRONMENT"), "Scripts", "python.exe")
	}
	data, err := os.ReadFile(exe)
	if err != nil {
		panic(err)
	}
	if err := os.MkdirAll(filepath.Dir(python), 0o755); err != nil {
		panic(err)
	}
	if err := os.WriteFile(python, data, 0o755); err != nil {
		panic(err)
	}
}

func driver(args []string) {
	say := func(message map[string]any) {
		line, _ := json.Marshal(message)
		fmt.Println(string(line))
	}
	if slices.Contains(args, "--check-only") {
		say(map[string]any{"type": "done"})
		return
	}
	dir, err := os.Getwd()
	if err != nil {
		panic(err)
	}
	trace, err := os.OpenFile(os.Getenv("FAKE_TRACE"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		panic(err)
	}
	fmt.Fprintln(trace, dir)
	trace.Close()

	answers := bufio.NewScanner(os.Stdin)
	ask := func(message map[string]any) {
		say(message)
		if !answers.Scan() {
			os.Exit(0)
		}
	}
	work := args[slices.Index(args, "--work-dir")+1]
	only := []string{"fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"}
	if i := slices.Index(args, "--only"); i >= 0 {
		only = strings.Split(args[i+1], ",")
	}
	inputs := filepath.Join(work, "inputs.npy")
	if err := os.WriteFile(inputs, []byte("images"), 0o600); err != nil {
		panic(err)
	}
	for _, recipe := range only {
		if recipe == "" {
			continue
		}
		ask(map[string]any{"type": "breakpoint", "step": "building", "recipe": recipe, "inputs_path": inputs})
		path := filepath.Join(work, recipe+".onnx")
		if err := os.WriteFile(path, []byte("model"), 0o600); err != nil {
			panic(err)
		}
		ask(map[string]any{"type": "candidate", "recipe": recipe, "status": "built", "path": path,
			"accuracy": 0.9, "accuracy_drop": 0.01})
	}
	say(map[string]any{"type": "done"})
}
