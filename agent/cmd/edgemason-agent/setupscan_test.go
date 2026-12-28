package main

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

type ranCommand struct {
	env      []string
	name     string
	args     []string
	deadline time.Time
}

func (c ranCommand) line() string { return c.name + " " + strings.Join(c.args, " ") }

// computer is a fake user account that setup-scan runs on.
type computer struct {
	t    *testing.T
	goos string
	home string
	path string // the only folder on PATH
	exe  string
	ran  []ranCommand
	fail string // commands containing this fail
}

func newComputer(t *testing.T, goos string, programs ...string) *computer {
	t.Helper()
	c := &computer{t: t, goos: goos, home: t.TempDir(), path: t.TempDir()}
	c.exe = filepath.Join(c.home, ".local", "bin", "edgemason-agent")
	for _, name := range []string{"HOME", "USERPROFILE"} {
		t.Setenv(name, c.home)
	}
	t.Setenv("LOCALAPPDATA", filepath.Join(c.home, "AppData", "Local"))
	for _, name := range []string{"XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_BIN_HOME", "UV_INSTALL_DIR", "XDG_CURRENT_DESKTOP"} {
		t.Setenv(name, "")
	}
	t.Setenv("PATH", c.path)
	for _, program := range programs {
		c.addProgram(filepath.Join(c.path, program))
	}
	return c
}

// addProgram makes an empty program that PATH lookups find on this host.
func (c *computer) addProgram(path string) {
	c.t.Helper()
	if os.PathSeparator == '\\' {
		path += ".exe"
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		c.t.Fatal(err)
	}
	if err := os.WriteFile(path, nil, 0o755); err != nil {
		c.t.Fatal(err)
	}
}

func (c *computer) setupScan(args ...string) (int, string) {
	var out bytes.Buffer
	code, err := runSetupScan(args, &out, &out, setupScanDeps{
		goos: c.goos,
		exe:  func() (string, error) { return c.exe, nil },
		command: func(ctx context.Context, env []string, name string, args ...string) error {
			deadline, _ := ctx.Deadline()
			command := ranCommand{env, name, args, deadline}
			c.ran = append(c.ran, command)
			if c.fail != "" && strings.Contains(command.line(), c.fail) {
				return errors.New("it failed")
			}
			return nil
		},
	})
	if err != nil {
		out.WriteString(err.Error())
	}
	return code, out.String()
}

func (c *computer) command(containing string) ranCommand {
	c.t.Helper()
	for _, command := range c.ran {
		if strings.Contains(command.line(), containing) {
			return command
		}
	}
	c.t.Fatalf("no command containing %q was run: %v", containing, c.lines())
	return ranCommand{}
}

func (c *computer) lines() []string {
	var lines []string
	for _, command := range c.ran {
		lines = append(lines, command.line())
	}
	return lines
}

func (c *computer) file(elem ...string) string {
	c.t.Helper()
	data, err := os.ReadFile(filepath.Join(append([]string{c.home}, elem...)...))
	if err != nil {
		c.t.Fatal(err)
	}
	return string(data)
}

func TestSetupScanSavesTheServerApartFromThePairing(t *testing.T) {
	c := newComputer(t, "linux", "uv", "zenity")
	pairing := filepath.Join(c.home, ".config", "edgemason", "config.json")
	if err := os.MkdirAll(filepath.Dir(pairing), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(pairing, []byte("pairing"), 0o600); err != nil {
		t.Fatal(err)
	}

	if code, out := c.setupScan("--server", "https://api.example.test/"); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	server, err := loadScanServer(c.goos)
	if err != nil || server != "https://api.example.test" {
		t.Fatalf("server = %q, %v", server, err)
	}
	if c.file(".config", "edgemason", "config.json") != "pairing" {
		t.Fatal("the Pi's config.json was changed")
	}
}

func TestSetupScanRefusesABadServerAddress(t *testing.T) {
	for _, server := range []string{
		"", "api.example.test", "file:///etc/passwd", "https://", "https://a b",
		"https://user:pass@example.test", "https://example.test?x=1", "https://example.test#x",
	} {
		c := newComputer(t, "linux", "uv")
		if code, out := c.setupScan("--server", server); code != 2 {
			t.Errorf("%q: exit %d: %s", server, code, out)
		}
		if len(c.ran) != 0 {
			t.Errorf("%q: ran %v", server, c.lines())
		}
	}
}

func TestSetupScanBuildsThePipelineEnvironment(t *testing.T) {
	for _, goos := range []string{"linux", "darwin", "windows"} {
		t.Run(goos, func(t *testing.T) {
			c := newComputer(t, goos, "uv")
			started := time.Now()
			if code, out := c.setupScan("--server", "https://api.example.test"); code != 0 {
				t.Fatalf("exit %d: %s", code, out)
			}
			data := []string{".local", "share", "edgemason"}
			if goos == "windows" {
				data = []string{"AppData", "Local", "edgemason"}
			}
			data = append(data, "versions", doctor.AgentVersion)
			dir := filepath.Join(append([]string{c.home}, data...)...)

			c.file(append(data, "pipeline", "uv.lock")...)
			c.file(append(data, "pipeline", "edgemason_pipeline", "__init__.py")...)
			sync := c.command("sync")
			want := []string{"sync", "--locked", "--directory", filepath.Join(dir, "pipeline")}
			if !slices.Equal(sync.args, want) {
				t.Errorf("uv %v, want %v", sync.args, want)
			}
			env := "UV_PROJECT_ENVIRONMENT=" + filepath.Join(dir, "venv")
			if !slices.Contains(sync.env, env) {
				t.Errorf("env = %v, want %s", sync.env, env)
			}
			if budget := sync.deadline.Sub(started); budget < 14*time.Minute || budget > 16*time.Minute {
				t.Errorf("time allowed = %v, want 15 minutes", budget)
			}
		})
	}
}

func TestSetupScanInstallsUvWhenItIsMissing(t *testing.T) {
	for goos, want := range map[string]string{
		"linux":   "sh -c curl -LsSf https://astral.sh/uv/install.sh | sh",
		"darwin":  "sh -c curl -LsSf https://astral.sh/uv/install.sh | sh",
		"windows": "powershell -NoProfile -ExecutionPolicy ByPass -Command irm https://astral.sh/uv/install.ps1 | iex",
	} {
		t.Run(goos, func(t *testing.T) {
			c := newComputer(t, goos)
			c.setupScan("--server", "https://api.example.test")
			if len(c.ran) == 0 || c.ran[0].line() != want {
				t.Fatalf("ran %v, want %q first", c.lines(), want)
			}
		})
	}
}

// The uv installer puts uv where this process's PATH does not yet look.
func TestSetupScanFindsUvOutsidePath(t *testing.T) {
	// The host's own system, so that the file has the name a real one would.
	c := newComputer(t, runtime.GOOS)
	uv := filepath.Join(c.home, ".local", "bin", "uv")
	c.addProgram(uv)
	if code, out := c.setupScan("--server", "https://api.example.test"); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	if got := c.command("sync").name; strings.TrimSuffix(got, ".exe") != uv {
		t.Fatalf("uv = %q, want %q", got, uv)
	}
}

func TestSetupScanRegistersTheLinkOnLinux(t *testing.T) {
	c := newComputer(t, "linux", "uv", "zenity")
	c.exe = "/home/u/.local/bin/edgemason-agent"
	if code, out := c.setupScan("--server", "https://api.example.test"); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	entry := c.file(".local", "share", "applications", "edgemason-agent.desktop")
	for _, line := range []string{
		"[Desktop Entry]", "Type=Application",
		"Exec=/home/u/.local/bin/edgemason-agent scan %u",
		"Terminal=false",
		"MimeType=x-scheme-handler/edgemason-agent;",
	} {
		if !slices.Contains(strings.Split(entry, "\n"), line) {
			t.Errorf("desktop file lacks %q:\n%s", line, entry)
		}
	}
	c.command("xdg-mime default edgemason-agent.desktop x-scheme-handler/edgemason-agent")
}

func TestSetupScanQuotesAnAwkwardPathInTheDesktopFileOnKDE(t *testing.T) {
	c := newComputer(t, "linux", "uv", "zenity")
	t.Setenv("XDG_CURRENT_DESKTOP", "KDE")
	c.exe = `/home/a b/$x%y/edgemason-agent`
	c.setupScan("--server", "https://api.example.test")
	entry := c.file(".local", "share", "applications", "edgemason-agent-kde.desktop")
	// Desktop Entry rules: quote, escape "$" for the Exec key (written "\\$" in
	// the file), and double "%".
	want := `Exec="/home/a b/\\$x%%y/edgemason-agent" scan %u`
	if !strings.Contains(entry, want+"\n") {
		t.Fatalf("want %s in:\n%s", want, entry)
	}
}

func TestSetupScanSaysWhichFileWindowProgramToInstall(t *testing.T) {
	for _, program := range []string{"zenity", "matedialog", "qarma", "kdialog", ""} {
		programs := []string{"uv"}
		if program != "" {
			programs = append(programs, program)
		}
		c := newComputer(t, "linux", programs...)
		code, out := c.setupScan("--server", "https://api.example.test")
		if code != 0 {
			t.Fatalf("%q: exit %d: %s", program, code, out)
		}
		warned := strings.Contains(out, "install zenity")
		if warned != (program == "") {
			t.Errorf("%q: output = %s", program, out)
		}
	}
}

func TestSetupScanRegistersTheLinkOnWindows(t *testing.T) {
	c := newComputer(t, "windows", "uv")
	c.exe = `C:\Users\A B\AppData\Local\EdgeMason\edgemason-agent.exe`
	if code, out := c.setupScan("--server", "https://api.example.test"); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	key := `HKCU\Software\Classes\edgemason-agent`
	for _, want := range [][]string{
		{"add", key, "/ve", "/d", "URL:EdgeMason", "/f"},
		{"add", key, "/v", "URL Protocol", "/d", "", "/f"},
		{"add", key + `\shell\open\command`, "/ve", "/d", `"` + c.exe + `" scan "%1"`, "/f"},
	} {
		if !slices.ContainsFunc(c.ran, func(r ranCommand) bool {
			return r.name == "reg" && slices.Equal(r.args, want)
		}) {
			t.Errorf("no reg %q in %v", want, c.lines())
		}
	}
}

func TestSetupScanRegistersTheLinkOnMacOS(t *testing.T) {
	c := newComputer(t, "darwin", "uv")
	c.exe = `/Users/a "b"/.local/bin/edgemason-agent`
	if code, out := c.setupScan("--server", "https://api.example.test"); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	app := filepath.Join(c.home, "Applications", "EdgeMason.app")
	compile := c.command("osacompile")
	script := []string{
		"-o", app,
		"-e", "on open location theURL",
		"-e", `do shell script quoted form of "/Users/a \"b\"/.local/bin/edgemason-agent" & " scan " & quoted form of theURL & " > /dev/null 2>&1 &"`,
		"-e", "end open location",
	}
	if !slices.Equal(compile.args, script) {
		t.Errorf("osacompile %q, want %q", compile.args, script)
	}
	c.command("CFBundleURLSchemes:0 string edgemason-agent")
	c.command("LSUIElement bool true")
	// Signing comes after the Info.plist edits, which break the signature.
	order := []string{"osacompile", "PlistBuddy", "codesign --force --sign - " + app, "lsregister -f " + app}
	last := -1
	for _, want := range order {
		at := slices.IndexFunc(c.lines(), func(l string) bool { return strings.Contains(l, want) })
		if at <= last {
			t.Fatalf("%q is out of order in %v", want, c.lines())
		}
		last = at
	}
}

func TestSetupScanNeverTouchesSystemd(t *testing.T) {
	for _, goos := range []string{"linux", "darwin", "windows"} {
		c := newComputer(t, goos)
		c.setupScan("--server", "https://api.example.test")
		for _, line := range c.lines() {
			if strings.Contains(line, "systemctl") || strings.Contains(line, "sudo") {
				t.Errorf("%s ran %q", goos, line)
			}
		}
	}
}

func TestSetupScanReportsAFailedStep(t *testing.T) {
	c := newComputer(t, "linux", "uv")
	c.fail = "sync"
	code, out := c.setupScan("--server", "https://api.example.test")
	if code != 1 || !strings.Contains(out, "it failed") {
		t.Fatalf("exit %d: %s", code, out)
	}
	if slices.ContainsFunc(c.lines(), func(l string) bool { return strings.Contains(l, "xdg-mime") }) {
		t.Fatal("the link was registered although there is no environment")
	}
}
