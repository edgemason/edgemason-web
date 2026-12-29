// Linkstub stands in for edgemason-agent in the install tests: it records its
// arguments, one per line, in argv.txt next to itself.
package main

import (
	"os"
	"path/filepath"
	"strings"
)

// build tells two builds apart in upgrade tests.
var build = "1"

func main() {
	exe, err := os.Executable()
	if err != nil {
		panic(err)
	}
	out := filepath.Join(filepath.Dir(exe), "argv.txt")
	text := strings.Join(os.Args[1:], "\n") + "\n"
	if err := os.WriteFile(out+".tmp", []byte(text), 0o600); err != nil {
		panic(err)
	}
	if err := os.Rename(out+".tmp", out); err != nil {
		panic(err)
	}
	_ = build
}
