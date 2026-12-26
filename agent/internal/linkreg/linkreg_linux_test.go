package linkreg

import (
	"context"
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const testLink = "edgemason-agent://scan?job=42&token=st_AbC-123_xyz"

// desktop is a throwaway Linux account. Nothing it runs sees the real one: it
// gets its own environment, with no system applications and no session bus.
type desktop struct {
	t       *testing.T
	root    string
	home    string
	browser string // stands in for the web browser, the fallback of xdg-open
}

func newDesktop(t *testing.T, homeName string) *desktop {
	t.Helper()
	for _, program := range []string{"xdg-open", "xdg-mime", "gio"} {
		if _, err := exec.LookPath(program); err != nil {
			if os.Getenv("CI") != "" {
				t.Fatal(err)
			}
			t.Skip(err)
		}
	}
	root := t.TempDir()
	d := &desktop{t: t, root: root, home: filepath.Join(root, homeName)}
	d.browser = d.program(filepath.Join(root, "browser"))
	for name, value := range map[string]string{
		"HOME":            d.home,
		"XDG_DATA_HOME":   "",
		"XDG_CONFIG_HOME": "",
		"XDG_CACHE_HOME":  filepath.Join(root, "cache"),
		"XDG_DATA_DIRS":   filepath.Join(root, "share"),
		"XDG_CONFIG_DIRS": filepath.Join(root, "etc"),
		"XDG_RUNTIME_DIR": filepath.Join(root, "run"),
	} {
		t.Setenv(name, value)
	}
	return d
}

// program makes an executable that records its arguments.
func (d *desktop) program(path string) string {
	d.t.Helper()
	script := "#!/bin/sh\nprintf '%s\\n' \"$@\" >\"$0.tmp\" && mv \"$0.tmp\" \"$0.args\"\n"
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		d.t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(script), 0o755); err != nil {
		d.t.Fatal(err)
	}
	return path
}

func (d *desktop) run(name string, args ...string) error {
	cmd := exec.Command(name, args...)
	cmd.Env = []string{
		"PATH=/usr/bin:/bin",
		// Without a desktop, xdg-open reads the desktop entry itself. It only
		// does so with a display, so this names one that does not exist.
		"XDG_CURRENT_DESKTOP=X-Generic",
		"WAYLAND_DISPLAY=edgemason-test-none",
		"DBUS_SESSION_BUS_ADDRESS=unix:path=" + filepath.Join(d.root, "no-bus"),
		"GIO_USE_VFS=local",
		"BROWSER=" + d.browser,
	}
	for _, name := range []string{"HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
		"XDG_CACHE_HOME", "XDG_DATA_DIRS", "XDG_CONFIG_DIRS", "XDG_RUNTIME_DIR"} {
		cmd.Env = append(cmd.Env, name+"="+os.Getenv(name))
	}
	out, err := cmd.CombinedOutput()
	if err != nil {
		d.t.Logf("%s %q: %s", name, args, out)
	}
	return err
}

func (d *desktop) register(exe string) {
	d.t.Helper()
	err := Register(context.Background(), "linux", exe,
		func(_ context.Context, _ []string, name string, args ...string) error {
			return d.run(name, args...)
		})
	if err != nil {
		d.t.Fatal(err)
	}
}

// expectLaunch opens the test link with a command and checks that the program at
// exe got it, and the web browser did not.
func (d *desktop) expectLaunch(exe string, opener ...string) {
	d.t.Helper()
	if opener[0] == "xdg-open" && strings.Contains(d.home, " ") && xdgOpenSplitsHomeFolders() {
		d.t.Log("not opened with xdg-open: 1.1 cannot find an entry under a home folder with a space")
		return
	}
	_ = os.Remove(exe + ".args")
	if err := d.run(opener[0], append(opener[1:], testLink)...); err != nil {
		d.t.Fatal(err)
	}
	if _, err := os.Stat(d.browser + ".args"); !errors.Is(err, fs.ErrNotExist) {
		d.t.Fatal("the link went to the web browser")
	}
	// gio does not wait for the program it starts.
	var args []byte
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		var err error
		if args, err = os.ReadFile(exe + ".args"); err == nil {
			break
		}
		if time.Now().After(deadline) {
			d.t.Fatal("the agent was not started")
		}
	}
	if want := "scan\n" + testLink + "\n"; string(args) != want {
		d.t.Fatalf("the agent got %q, want %q", args, want)
	}
}

// xdg-utils 1.1 (Ubuntu 24.04) splits the folders it searches at spaces, so
// without a desktop it never reads a user's entry there, whatever is in it.
// gio and the desktops do.
func xdgOpenSplitsHomeFolders() bool {
	out, err := exec.Command("xdg-open", "--version").Output()
	return err == nil && strings.Contains(string(out), "xdg-open 1.1.")
}

var installs = []struct {
	name, home, exe string // exe is relative to the home folder
}{
	{"plain path", "home", ".local/bin/edgemason-agent"},
	{"space in the agent's path", "home", "my programs/edgemason-agent"},
	{"spaces in the home folder", "Jane Q Doe", ".local/bin/edgemason-agent"},
	{"other special characters", "home", `it's "a" (b) $c; d&e #f ~g *?<>| ` + "`h`/edgemason-agent"},
	{"percent, backslash, comma and equals", "home", `100% a\b, c=d ^/edgemason-agent`},
}

func TestXdgOpenWithoutADesktopStartsTheAgent(t *testing.T) {
	for _, install := range installs {
		t.Run(install.name, func(t *testing.T) {
			d := newDesktop(t, install.home)
			exe := d.program(filepath.Join(d.home, install.exe))
			d.register(exe)
			d.expectLaunch(exe, "xdg-open")
		})
	}
}

func TestGioStartsTheAgent(t *testing.T) {
	for _, install := range installs {
		t.Run(install.name, func(t *testing.T) {
			d := newDesktop(t, install.home)
			exe := d.program(filepath.Join(d.home, install.exe))
			d.register(exe)
			d.expectLaunch(exe, "gio", "open")
		})
	}
}

func TestRegisteringAgainReplacesTheEarlierRegistration(t *testing.T) {
	// The hand-made launcher may have used our file name or one of its own.
	for _, name := range []string{"edgemason-agent.desktop", "edgemason-local.desktop"} {
		t.Run(name, func(t *testing.T) {
			d := newDesktop(t, "Jane Doe")
			old := d.program(filepath.Join(d.home, ".local", "bin", "edgemason-scan-local"))
			apps := filepath.Join(d.home, ".local", "share", "applications")
			if err := os.MkdirAll(apps, 0o755); err != nil {
				t.Fatal(err)
			}
			entry := "[Desktop Entry]\nType=Application\nName=EdgeMason local\n" +
				"Exec=\"" + old + "\" scan %u\nMimeType=x-scheme-handler/edgemason-agent;\n"
			if err := os.WriteFile(filepath.Join(apps, name), []byte(entry), 0o644); err != nil {
				t.Fatal(err)
			}
			if err := d.run("xdg-mime", "default", name, "x-scheme-handler/edgemason-agent"); err != nil {
				t.Fatal(err)
			}

			exe := d.program(filepath.Join(d.home, ".local", "bin", "edgemason-agent"))
			d.register(exe)

			for _, opener := range [][]string{{"xdg-open"}, {"gio", "open"}} {
				d.expectLaunch(exe, opener...)
			}
			if _, err := os.Stat(old + ".args"); !errors.Is(err, fs.ErrNotExist) {
				t.Fatal("the earlier launcher was started")
			}
		})
	}
}
