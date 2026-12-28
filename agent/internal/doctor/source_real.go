package doctor

import (
	"context"
	"os"
	"os/exec"
)

// RealSource makes the actual operating system calls. It is the only
// implementation used by the shipped CLI; fixtures stay in the test/simulator
// layer. Uname and Statfs work only on Linux (see source_real_linux.go).
type RealSource struct{}

func (RealSource) ReadFile(path string) ([]byte, error) {
	return os.ReadFile(path)
}

func (RealSource) Run(ctx context.Context, name string, args ...string) ([]byte, error) {
	return exec.CommandContext(ctx, name, args...).Output()
}

func (RealSource) Hostname() (string, error) {
	return os.Hostname()
}

func (RealSource) Uname() (Uname, error) {
	return readUname()
}

func (RealSource) Statfs(path string) (Statfs, error) {
	return statfs(path)
}
