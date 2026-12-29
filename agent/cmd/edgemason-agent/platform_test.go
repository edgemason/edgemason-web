package main

import (
	"bytes"
	"strings"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

func TestPiCommandsOnWindowsAndMacSayPiOnly(t *testing.T) {
	// No config and an empty HOME: if a command ran anyway, it could not
	// reach a server or change this machine.
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	for _, goos := range []string{"windows", "darwin"} {
		for _, command := range []string{"doctor", "pair", "report", "setup", "work"} {
			t.Run(goos+" "+command, func(t *testing.T) {
				var out, errOut bytes.Buffer
				code := runOn(goos, []string{command}, &out, &errOut)
				if code != 2 {
					t.Fatalf("exit = %d, want 2", code)
				}
				if got := errOut.String(); got != "This command only runs on a Raspberry Pi.\n" {
					t.Fatalf("stderr = %q", got)
				}
				if out.Len() != 0 {
					t.Fatalf("stdout = %q", out.String())
				}
			})
		}
	}
}

func TestOtherCommandsWorkOnEveryPlatform(t *testing.T) {
	for _, goos := range []string{"linux", "windows", "darwin"} {
		var out, errOut bytes.Buffer
		if code := runOn(goos, []string{"--version"}, &out, &errOut); code != 0 {
			t.Fatalf("%s: exit = %d, stderr = %q", goos, code, errOut.String())
		}
		if !strings.Contains(out.String(), doctor.AgentVersion) {
			t.Fatalf("%s: stdout = %q", goos, out.String())
		}
	}
}

func TestLinuxStillRunsPiCommands(t *testing.T) {
	var out, errOut bytes.Buffer
	if code := runOn("linux", []string{"pair", "--bogus"}, &out, &errOut); code != 2 {
		t.Fatalf("exit = %d", code)
	}
	if !strings.Contains(errOut.String(), "ERR_USAGE") {
		t.Fatalf("stderr = %q", errOut.String())
	}
}
