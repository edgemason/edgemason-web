// Package agentfile holds what the packages that put files on a computer share:
// the name of the agent's program and how a file is replaced.
package agentfile

import (
	"os"
	"time"
)

// Name is the file name of the agent's program on goos.
func Name(goos string) string {
	if goos == "windows" {
		return "edgemason-agent.exe"
	}
	return "edgemason-agent"
}

// WriteAtomically replaces the file at path, so that nobody reads half of it.
func WriteAtomically(path string, data []byte, perm os.FileMode) error {
	if err := os.WriteFile(path+".tmp", data, perm); err != nil {
		return err
	}
	// Windows refuses while another process is reading the old file, which the
	// token file's readers do for a moment.
	err := os.Rename(path+".tmp", path)
	for tries := 0; err != nil && tries < 50; tries++ {
		time.Sleep(20 * time.Millisecond)
		err = os.Rename(path+".tmp", path)
	}
	return err
}
