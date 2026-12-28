package main

import (
	"os"
	"time"
)

// writeAtomically replaces a file only the user can read.
func writeAtomically(path string, data []byte) error {
	if err := os.WriteFile(path+".tmp", data, 0o600); err != nil {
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
