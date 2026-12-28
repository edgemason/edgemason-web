// Tests install.sh and install.ps1 the way the website runs them, against a
// local copy of a release.
package agent_test

import (
	"crypto/sha256"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

const apiServer = "https://api.example.test"

// release is a local copy of a GitHub release.
type release struct {
	t    *testing.T
	dir  string
	url  string
	home string
}

func assetName() string {
	if runtime.GOOS == "windows" {
		return "edgemason-agent-windows-amd64.exe"
	}
	return "edgemason-agent-" + runtime.GOOS + "-" + runtime.GOARCH
}

func newRelease(t *testing.T) *release {
	t.Helper()
	r := &release{t: t, dir: t.TempDir(), home: t.TempDir()}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		// GitHub serves every release asset with this type.
		w.Header().Set("Content-Type", "application/octet-stream")
		http.ServeFile(w, req, filepath.Join(r.dir, filepath.Base(req.URL.Path)))
	}))
	t.Cleanup(server.Close)
	r.url = server.URL
	for _, script := range []string{"install.sh", "install.ps1"} {
		r.write(script, read(t, script))
	}
	return r
}

func (r *release) write(name string, data []byte) {
	r.t.Helper()
	if err := os.WriteFile(filepath.Join(r.dir, name), data, 0o644); err != nil {
		r.t.Fatal(err)
	}
}

// publish builds the stand-in agent, serves it and lists its checksum.
func (r *release) publish(build string) []byte {
	r.t.Helper()
	out := filepath.Join(r.t.TempDir(), assetName())
	cmd := exec.Command("go", "build", "-ldflags", "-X main.build="+build, "-o", out, "./scripts/linkstub")
	if log, err := cmd.CombinedOutput(); err != nil {
		r.t.Fatalf("build stub: %v: %s", err, log)
	}
	data := read(r.t, out)
	r.write(assetName(), data)
	r.write("SHA256SUMS", fmt.Appendf(nil, "%x  %s\n", sha256.Sum256(data), assetName()))
	return data
}

func (r *release) installDir() string {
	if runtime.GOOS == "windows" {
		return filepath.Join(r.home, "EdgeMason")
	}
	return filepath.Join(r.home, ".local", "bin")
}

func (r *release) installed() string {
	name := "edgemason-agent"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	return filepath.Join(r.installDir(), name)
}

// install runs the command the website prints.
func (r *release) install(server string, env ...string) (string, error) {
	r.t.Helper()
	var cmd *exec.Cmd
	if runtime.GOOS == "windows" {
		// Windows PowerShell 5.1, the one every Windows has.
		cmd = exec.Command("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
			fmt.Sprintf(`& ([scriptblock]::Create((irm %s/install.ps1))) -Server "%s"`, r.url, server))
	} else {
		cmd = exec.Command("sh", "-s", "--")
		if server != "" {
			cmd.Args = append(cmd.Args, server)
		}
		cmd.Stdin = strings.NewReader(string(read(r.t, "install.sh")))
	}
	cmd.Env = append(os.Environ(), "HOME="+r.home, "LOCALAPPDATA="+r.home, "EDGEMASON_RELEASE_URL="+r.url)
	cmd.Env = append(cmd.Env, env...)
	out, err := cmd.CombinedOutput()
	return string(out), err
}

func (r *release) assertNothingInstalled() {
	r.t.Helper()
	entries, err := os.ReadDir(r.installDir())
	if err == nil && len(entries) != 0 {
		r.t.Fatalf("installed %v, want nothing", entries)
	}
}

func read(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestInstallPlacesTheAgentAndRunsSetupScan(t *testing.T) {
	r := newRelease(t)
	want := r.publish("1")

	out, err := r.install(apiServer)
	if err != nil {
		t.Fatalf("install: %v: %s", err, out)
	}
	if string(read(t, r.installed())) != string(want) {
		t.Fatal("installed file differs from the release asset")
	}
	args := string(read(t, filepath.Join(r.installDir(), "argv.txt")))
	if args != "setup-scan\n--server\n"+apiServer+"\n" {
		t.Fatalf("agent ran with %q", args)
	}
}

func TestRunningTheInstallAgainUpgrades(t *testing.T) {
	r := newRelease(t)
	r.publish("1")
	if out, err := r.install(apiServer); err != nil {
		t.Fatalf("install: %v: %s", err, out)
	}
	want := r.publish("2")
	if out, err := r.install(apiServer); err != nil {
		t.Fatalf("upgrade: %v: %s", err, out)
	}
	if string(read(t, r.installed())) != string(want) {
		t.Fatal("the agent was not upgraded")
	}
}

func TestInstallRefusesAWrongChecksum(t *testing.T) {
	r := newRelease(t)
	r.publish("1")
	r.write(assetName(), []byte("tampered"))

	out, err := r.install(apiServer)
	if err == nil || !strings.Contains(out, "checksum") {
		t.Fatalf("err = %v, output = %s", err, out)
	}
	r.assertNothingInstalled()
}

func TestABadUpgradeKeepsTheOldAgent(t *testing.T) {
	r := newRelease(t)
	want := r.publish("1")
	if out, err := r.install(apiServer); err != nil {
		t.Fatalf("install: %v: %s", err, out)
	}
	r.write(assetName(), []byte("tampered"))
	if out, err := r.install(apiServer); err == nil {
		t.Fatalf("upgrade succeeded: %s", out)
	}
	if string(read(t, r.installed())) != string(want) {
		t.Fatal("the working agent was replaced")
	}
}

func TestInstallNeedsAServerAddress(t *testing.T) {
	r := newRelease(t)
	r.publish("1")

	out, err := r.install("")
	if err == nil || !strings.Contains(out, "server address") {
		t.Fatalf("err = %v, output = %s", err, out)
	}
	r.assertNothingInstalled()
}

// shim puts fake system commands first on PATH.
func shim(t *testing.T, commands map[string]string) string {
	t.Helper()
	dir := t.TempDir()
	for name, body := range commands {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("#!/bin/sh\n"+body+"\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return "PATH=" + dir + string(os.PathListSeparator) + os.Getenv("PATH")
}

func TestInstallRefusesUnsupportedComputers(t *testing.T) {
	uname := func(os, arch string) string {
		return fmt.Sprintf(`case "$1" in -s) echo %s ;; -m) echo %s ;; esac`, os, arch)
	}
	cases := map[string]struct {
		want     string
		commands map[string]string
	}{
		"Intel Mac":      {"Intel Mac", map[string]string{"uname": uname("Darwin", "x86_64"), "sysctl": "exit 1"}},
		"old macOS":      {"macOS 13.6", map[string]string{"uname": uname("Darwin", "arm64"), "sw_vers": "echo 13.6"}},
		"Pi Zero":        {"armv6l", map[string]string{"uname": uname("Linux", "armv6l"), "getconf": `[ "$1" = LONG_BIT ] && echo 32 || echo glibc 2.36`}},
		"32-bit OS":      {"32-bit", map[string]string{"uname": uname("Linux", "aarch64"), "getconf": `[ "$1" = LONG_BIT ] && echo 32 || echo glibc 2.36`}},
		"musl":           {"glibc", map[string]string{"uname": uname("Linux", "x86_64"), "getconf": "exit 1"}},
		"old glibc":      {"glibc 2.27", map[string]string{"uname": uname("Linux", "x86_64"), "getconf": `[ "$1" = LONG_BIT ] && echo 64 || echo glibc 2.27`}},
		"FreeBSD":        {"FreeBSD", map[string]string{"uname": uname("FreeBSD", "amd64")}},
		"Windows on ARM": {"ARM64", nil},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			onWindows := tc.commands == nil
			if onWindows != (runtime.GOOS == "windows") {
				t.Skip("for the other install script")
			}
			r := newRelease(t)
			r.publish("1")
			env := []string{"PROCESSOR_ARCHITECTURE=ARM64"}
			if !onWindows {
				env = []string{shim(t, tc.commands)}
			}
			out, err := r.install(apiServer, env...)
			if err == nil || !strings.Contains(out, tc.want) || !strings.Contains(out, "not supported") {
				t.Fatalf("err = %v, output = %s", err, out)
			}
			r.assertNothingInstalled()
		})
	}
}

// The website prints commands for one release; the scripts and the agent must
// name the same one.
func TestEveryCopyOfTheVersionAgrees(t *testing.T) {
	for path, pattern := range map[string]string{
		"install.sh":                     `(?m)^VERSION="([^"]+)"`,
		"install.ps1":                    `(?m)^\$version = '([^']+)'`,
		"../web/src/lib/agent.ts":        `AGENT_VERSION = "([^"]+)"`,
		"../README.md":                   `releases/download/agent-v([^/]+)/`,
		"../server/app/agent_version.py": `(?m)^EXPECTED_AGENT_VERSION = "([^"]+)"`,
	} {
		matches := regexp.MustCompile(pattern).FindAllSubmatch(read(t, path), -1)
		if len(matches) == 0 {
			t.Fatalf("%s: no version found", path)
		}
		for _, match := range matches {
			if got := string(match[1]); got != doctor.AgentVersion {
				t.Errorf("%s has version %s, the agent is %s", path, got, doctor.AgentVersion)
			}
		}
	}
}
