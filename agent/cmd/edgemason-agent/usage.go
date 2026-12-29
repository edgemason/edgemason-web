package main

import (
	"fmt"
	"io"
)

type usageError struct {
	msg string
}

func (e *usageError) Error() string {
	return e.msg
}

func usage(w io.Writer) {
	fmt.Fprint(w, "Usage: edgemason-agent doctor [--json] [--no-color]\n       edgemason-agent pair --server <url>\n       edgemason-agent report [--server <url>]\n       edgemason-agent setup\n       edgemason-agent setup-scan --server <url>\n       edgemason-agent work\n       edgemason-agent scan [--model <file>] [--dataset <zip>] [--approve-account <email>] <link>\n       edgemason-agent --version\n")
}
