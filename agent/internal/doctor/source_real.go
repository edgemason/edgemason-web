package doctor

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"syscall"
)

// RealSource makes the actual Linux calls. It is the only implementation
// used by the shipped CLI; fixtures stay in the test/simulator layer.
type RealSource struct{}

func (RealSource) ReadFile(path string) ([]byte, error) {
	return os.ReadFile(path)
}

func (RealSource) Run(ctx context.Context, name string, args ...string) ([]byte, error) {
	return exec.CommandContext(ctx, name, args...).Output()
}

func (RealSource) Uname() (Uname, error) {
	var uts syscall.Utsname
	if err := syscall.Uname(&uts); err != nil {
		return Uname{}, err
	}
	return Uname{Machine: utsString(uts.Machine[:]), Release: utsString(uts.Release[:])}, nil
}

func (RealSource) Statfs(path string) (Statfs, error) {
	// Statfs the agent's own directory, not the current working directory:
	// the caller may have invoked doctor from anywhere.
	if exe, err := os.Executable(); err == nil {
		path = filepath.Dir(exe)
	}
	var stat syscall.Statfs_t
	if err := syscall.Statfs(path, &stat); err != nil {
		return Statfs{}, err
	}
	return Statfs{Bavail: uint64(stat.Bavail), Bsize: uint64(stat.Bsize)}, nil
}

func (RealSource) Hostname() (string, error) {
	return os.Hostname()
}

// utsString handles both []int8 (arm64/amd64) and []uint8 (arm) Utsname
// fields without build tags.
func utsString(chars any) string {
	value := reflect.ValueOf(chars)
	out := make([]byte, 0, value.Len())
	for i := 0; i < value.Len(); i++ {
		var b byte
		switch v := value.Index(i); v.Kind() {
		case reflect.Int8:
			b = byte(v.Int())
		case reflect.Uint8:
			b = byte(v.Uint())
		default:
			return ""
		}
		if b == 0 {
			break
		}
		out = append(out, b)
	}
	return string(out)
}
