package main

import (
	"errors"
	"io"
	"os"
)

func run(args []string, out io.Writer) error { return errors.New("not implemented") }

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		os.Exit(1)
	}
}
