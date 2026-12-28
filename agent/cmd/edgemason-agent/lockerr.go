package main

import "errors"

var errLockHeld = errors.New("the lock is held")
