// Package doctor implements the offline capability checker for EdgeMason.
// Source is the only abstraction that touches the operating system; all
// parsing, evaluation and rendering are pure functions of the facts it reads.
package doctor

import "context"

// Source is the only code in doctor allowed to touch the OS.
type Source interface {
	ReadFile(path string) ([]byte, error)
	Run(ctx context.Context, name string, args ...string) ([]byte, error) // ctx carries the 2 s timeout
	Uname() (Uname, error)
	Statfs(path string) (Statfs, error)
	Hostname() (string, error)
}

// Uname is the subset of the uname(2) result doctor needs.
type Uname struct {
	Machine string
	Release string
}

// Statfs is the subset of statfs(2) used to count free disk space.
type Statfs struct {
	Bavail uint64
	Bsize  uint64
}
