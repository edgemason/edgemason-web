package main

import (
	"errors"
	"os"
	"path/filepath"
)

var errLockHeld = errors.New("the lock is held")

// tryLock takes an operating system lock on a file, or returns errLockHeld. The
// system releases it when the process dies, so it can never be left behind.
func tryLock(path string) (release func(), err error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	if err := lockFile(f); err != nil {
		f.Close()
		return nil, err
	}
	return func() { f.Close() }, nil
}
