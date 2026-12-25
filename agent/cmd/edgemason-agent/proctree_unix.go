//go:build !windows

package main

import (
	"os/exec"
	"syscall"
)

// startTree starts cmd as the leader of a new process group. kill ends it and
// every process it has started, its workers too.
func startTree(cmd *exec.Cmd) (kill func(), err error) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	group := cmd.Process.Pid
	return func() { _ = syscall.Kill(-group, syscall.SIGKILL) }, nil
}
