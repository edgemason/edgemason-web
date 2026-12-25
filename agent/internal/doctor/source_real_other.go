//go:build !linux

package doctor

import "errors"

// The doctor only runs on a Raspberry Pi. These exist so that the agent builds
// for the computers that prepare models.
var errNotLinux = errors.New("only available on Linux")

func (RealSource) Uname() (Uname, error) {
	return Uname{}, errNotLinux
}

func (RealSource) Statfs(string) (Statfs, error) {
	return Statfs{}, errNotLinux
}
