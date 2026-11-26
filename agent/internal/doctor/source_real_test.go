package doctor

import (
	"context"
	"os"
	"testing"
)

func TestRealSourceOnLinuxHost(t *testing.T) {
	src := RealSource{}
	if _, err := os.Stat("/proc/cpuinfo"); err != nil {
		t.Skip("not a Linux /proc host")
	}
	if raw, err := src.ReadFile("/proc/cpuinfo"); err != nil || len(raw) == 0 {
		t.Fatalf("ReadFile = %d bytes, %v", len(raw), err)
	}
	u, err := src.Uname()
	if err != nil || u.Machine == "" || u.Release == "" {
		t.Fatalf("Uname = %+v, %v", u, err)
	}
	if host, err := src.Hostname(); err != nil || host == "" {
		t.Fatalf("Hostname = %q, %v", host, err)
	}
	stat, err := src.Statfs("/")
	if err != nil || stat.Bavail == 0 || stat.Bsize == 0 {
		t.Fatalf("Statfs = %+v, %v", stat, err)
	}
	if _, err := src.Run(context.Background(), "true"); err != nil {
		t.Fatalf("Run(true): %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := src.Run(ctx, "true"); err == nil {
		t.Fatal("cancelled command must fail")
	}
}
