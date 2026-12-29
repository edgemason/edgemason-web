// Tests the computer agent updating itself, with real builds of an old and a
// newer agent, a signed release served locally and a fake EdgeMason server.
// Only uv and the Python pipeline are stand-ins (testdata/fakecomputer).
package agent_test

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

const newVersion = "99.0.0"

const agentLink = "edgemason-agent://scan?job=7&token=st_abc"

// builds are made once: the old agent, the newer one and the stand-ins.
var builds struct {
	sync.Once
	err                    error
	dir, old, newer, stand string
	key                    ed25519.PrivateKey
	// releases is what the release address built into the agents serves.
	releases http.Handler
}

func exeName(name string) string {
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	return name
}

func buildAgents(t *testing.T) {
	t.Helper()
	builds.Do(func() {
		if builds.dir, builds.err = os.MkdirTemp("", "edgemason-update-"); builds.err != nil {
			return
		}
		var public ed25519.PublicKey
		if public, builds.key, builds.err = ed25519.GenerateKey(nil); builds.err != nil {
			return
		}
		releases := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			builds.releases.ServeHTTP(w, r)
		}))
		module := "github.com/MayankDew08/edgemason-web/agent/"
		flags := fmt.Sprintf("-X main.releaseURL=%s -X %sinternal/signing.PublicKey=%s",
			releases.URL, module, base64.StdEncoding.EncodeToString(public))
		build := func(name, ldflags, pkg string) string {
			out := filepath.Join(builds.dir, exeName(name))
			log, err := exec.Command("go", "build", "-ldflags", ldflags, "-o", out, pkg).CombinedOutput()
			if err != nil && builds.err == nil {
				builds.err = fmt.Errorf("build %s: %v: %s", name, err, log)
			}
			return out
		}
		builds.old = build("old", flags, "./cmd/edgemason-agent")
		builds.newer = build("newer", flags+" -X "+module+"internal/doctor.AgentVersion="+newVersion,
			"./cmd/edgemason-agent")
		builds.stand = build("stand", "", "./testdata/fakecomputer")
	})
	if builds.err != nil {
		t.Fatal(builds.err)
	}
}

// computer is one user's account with the old agent installed, a server that
// expects a certain version and the releases it can download.
type computer struct {
	t         *testing.T
	home      string
	installed string
	release   string // the folder of the newer release
	bin       string // holds the stand-in for uv
	env       []string

	mu        sync.Mutex
	expected  string
	calls     []string // "METHOD path version"
	uploaded  map[string]bool
	failing   string // a call that is refused
	downloads []string
	cutShort  string // a release file sent only in part
	token     string // the only one the server accepts
	during    func() // runs once, while the new agent downloads
	server    *httptest.Server
}

func newComputer(t *testing.T) *computer {
	t.Helper()
	buildAgents(t)
	// A space in the home folder, as Windows accounts often have.
	root := filepath.Join(t.TempDir(), "Ada Lovelace")
	c := &computer{t: t, home: root, release: t.TempDir(), bin: t.TempDir(), expected: newVersion,
		uploaded: map[string]bool{}, token: "st_abc"}
	local := filepath.Join(c.home, "AppData", "Local")
	c.installed = filepath.Join(c.home, ".local", "bin", "edgemason-agent")
	if runtime.GOOS == "windows" {
		c.installed = filepath.Join(local, "EdgeMason", "edgemason-agent.exe")
	}
	c.server = httptest.NewServer(http.HandlerFunc(c.serveJob))
	t.Cleanup(c.server.Close)
	builds.releases = http.HandlerFunc(c.serveRelease)

	c.copy(builds.stand, filepath.Join(c.bin, exeName("uv")))
	c.env = append(os.Environ(),
		"HOME="+c.home, "USERPROFILE="+c.home, "LOCALAPPDATA="+local,
		"XDG_CONFIG_HOME=", "XDG_DATA_HOME=",
		"PATH="+c.bin+string(os.PathListSeparator)+os.Getenv("PATH"),
		"FAKE_TRACE="+filepath.Join(c.bin, "trace"), "FAKE_UV_FAIL=")

	c.file(filepath.Join(c.home, ".config", "edgemason", "scan.json"),
		fmt.Sprintf(`{"server_url": %q}`, c.server.URL))
	c.file(filepath.Join(c.home, "model.onnx"), "a model")
	c.file(filepath.Join(c.home, "data set.zip"), "images")

	// As the installer does it: put the agent in place and let it set itself up.
	c.copy(builds.old, c.installed)
	if out, err := c.run(c.installed, "setup-scan", "--prepare"); err != nil {
		t.Fatalf("set up the old agent: %v: %s", err, out)
	}
	c.publish()
	return c
}

func (c *computer) file(path, text string) {
	c.t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		c.t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		c.t.Fatal(err)
	}
}

func (c *computer) copy(from, to string) {
	c.t.Helper()
	data := read(c.t, from)
	if err := os.MkdirAll(filepath.Dir(to), 0o755); err != nil {
		c.t.Fatal(err)
	}
	// Renamed into place as the installer does, never written over a program.
	if err := os.WriteFile(to+".copy", data, 0o755); err != nil {
		c.t.Fatal(err)
	}
	if err := os.Rename(to+".copy", to); err != nil {
		c.t.Fatal(err)
	}
}

// publish signs a release of the newer agent.
func (c *computer) publish() {
	c.t.Helper()
	c.copy(builds.newer, filepath.Join(c.release, assetName()))
	c.file(filepath.Join(c.release, "VERSION"), newVersion+"\n")
	c.sign()
}

func (c *computer) sign() {
	c.t.Helper()
	var sums []byte
	for _, name := range []string{"VERSION", assetName()} {
		sums = fmt.Appendf(sums, "%x  %s\n", sha256.Sum256(read(c.t, filepath.Join(c.release, name))), name)
	}
	c.file(filepath.Join(c.release, "SHA256SUMS"), string(sums))
	c.file(filepath.Join(c.release, "SHA256SUMS.sig"), string(signing.Sign(builds.key, sums)))
}

func (c *computer) serveRelease(w http.ResponseWriter, r *http.Request) {
	c.mu.Lock()
	c.downloads = append(c.downloads, r.URL.Path)
	cut, during := c.cutShort, c.during
	if strings.HasSuffix(r.URL.Path, "/"+assetName()) {
		c.during = nil
	} else {
		during = nil
	}
	c.mu.Unlock()
	if during != nil {
		during()
	}
	name, ok := strings.CutPrefix(r.URL.Path, "/agent-v"+newVersion+"/")
	data, err := os.ReadFile(filepath.Join(c.release, filepath.Base(name)))
	if !ok || err != nil {
		http.NotFound(w, r)
		return
	}
	if name == cut {
		// The connection drops in the middle.
		w.Header().Set("Content-Length", fmt.Sprint(len(data)))
		_, _ = w.Write(data[:len(data)/2])
		panic(http.ErrAbortHandler)
	}
	_, _ = w.Write(data)
}

func (c *computer) serveJob(w http.ResponseWriter, r *http.Request) {
	_, _ = io.Copy(io.Discard, r.Body)
	path := strings.TrimPrefix(r.URL.Path, "/api/v1/agent/jobs/7")
	call := r.Method + " " + strings.TrimPrefix(path, "/")
	c.mu.Lock()
	defer c.mu.Unlock()
	c.calls = append(c.calls, call+" "+r.Header.Get(doctor.VersionHeader))
	switch {
	case r.Header.Get("Authorization") != "Bearer "+c.token:
		w.WriteHeader(http.StatusUnauthorized)
		return
	case call == c.failing:
		// Not worth a retry, so the agent gives up at once.
		w.WriteHeader(http.StatusBadRequest)
		return
	case r.Method == http.MethodPut:
		c.uploaded[filepath.Base(path)] = true
	}
	if r.Method != http.MethodGet {
		_, _ = w.Write([]byte(`{}`))
		return
	}
	var candidates []map[string]any
	for _, recipe := range []string{"fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"} {
		candidates = append(candidates, map[string]any{"recipe": recipe, "status": "pending", "uploaded": c.uploaded[recipe]})
	}
	_ = json.NewEncoder(w).Encode(map[string]any{
		"account_email": "ada@example.com", "device_name": "pi", "preprocess_mode": "imagenet_meanstd",
		"expected_agent_version": c.expected, "inputs_uploaded": c.uploaded["inputs"], "candidates": candidates,
	})
}

func (c *computer) run(exe string, args ...string) (string, error) {
	cmd := exec.Command(exe, args...)
	cmd.Env = c.env
	out, err := cmd.CombinedOutput()
	return string(out), err
}

// scan runs a test with the agent at exe, without any window.
func (c *computer) scan(exe string) (string, error) {
	return c.open(exe, agentLink)
}

// open gives the agent at exe a link and both files, so that it opens no window
// that would wait for someone to close it.
func (c *computer) open(exe, link string) (string, error) {
	return c.run(exe, "scan", "--model", filepath.Join(c.home, "model.onnx"),
		"--dataset", filepath.Join(c.home, "data set.zip"), "--approve-account", "ada@example.com", link)
}

func (c *computer) version() string {
	c.t.Helper()
	out, err := c.run(c.installed, "--version")
	if err != nil {
		c.t.Fatalf("the installed agent does not run: %v: %s", err, out)
	}
	return strings.TrimSpace(strings.TrimPrefix(out, "edgemason-agent "))
}

// uploadedBy are the versions that sent results.
func (c *computer) uploadedBy() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	var versions []string
	for _, call := range c.calls {
		if fields := strings.Fields(call); fields[0] == http.MethodPut {
			versions = append(versions, fields[len(fields)-1])
		}
	}
	slices.Sort(versions)
	return slices.Compact(versions)
}

// pipelines are the versions whose Python environment each scan ran in.
func (c *computer) pipelines() []string {
	data, _ := os.ReadFile(filepath.Join(c.bin, "trace"))
	var versions []string
	for _, dir := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		if dir != "" {
			versions = append(versions, filepath.Base(filepath.Dir(dir)))
		}
	}
	return versions
}

// ranOn checks that a test ran completely, on one version.
func (c *computer) ranOn(version, out string, err error) {
	c.t.Helper()
	if err != nil {
		c.t.Fatalf("scan: %v: %s", err, out)
	}
	if got := c.uploadedBy(); !slices.Equal(got, []string{version}) {
		c.t.Fatalf("uploaded by %v, want %s: %s", got, version, out)
	}
	if got := c.pipelines(); !slices.Equal(got, []string{version}) {
		c.t.Fatalf("the pipeline of %v ran, want %s: %s", got, version, out)
	}
}

func TestAnOldAgentUpdatesItselfAndRunsTheTest(t *testing.T) {
	c := newComputer(t)

	out, err := c.scan(c.installed)

	c.ranOn(newVersion, out, err)
	if got := c.version(); got != newVersion {
		t.Fatalf("installed version %s", got)
	}
}

func TestAFailedUpdateLeavesTheOldAgentWorking(t *testing.T) {
	for name, spoil := range map[string]func(*computer){
		"a bad signature": func(c *computer) {
			_, stranger, _ := ed25519.GenerateKey(nil)
			sums := read(c.t, filepath.Join(c.release, "SHA256SUMS"))
			c.file(filepath.Join(c.release, "SHA256SUMS.sig"), string(signing.Sign(stranger, sums)))
		},
		"no signature": func(c *computer) {
			if err := os.Remove(filepath.Join(c.release, "SHA256SUMS.sig")); err != nil {
				c.t.Fatal(err)
			}
		},
		"a bad checksum": func(c *computer) {
			c.file(filepath.Join(c.release, assetName()), "something else")
		},
		// The release of an older version, uploaded again under the new tag.
		"an old release under a new tag": func(c *computer) {
			c.copy(builds.old, filepath.Join(c.release, assetName()))
			c.file(filepath.Join(c.release, "VERSION"), doctor.AgentVersion+"\n")
			c.sign()
		},
		"a signed program that is not the expected agent": func(c *computer) {
			c.copy(builds.old, filepath.Join(c.release, assetName()))
			c.sign()
		},
		"a broken download":     func(c *computer) { c.cutShort = assetName() },
		"no release":            func(c *computer) { c.release = c.t.TempDir() },
		"a failed Python setup": func(c *computer) { c.env = append(c.env, "FAKE_UV_FAIL=1") },
	} {
		t.Run(name, func(t *testing.T) {
			c := newComputer(t)
			spoil(c)

			out, err := c.scan(c.installed)

			c.ranOn(doctor.AgentVersion, out, err)
			if got := c.version(); got != doctor.AgentVersion {
				t.Fatalf("installed version %s", got)
			}
			told := "EdgeMason could not update itself, so this test runs on version " + doctor.AgentVersion + "."
			if !strings.Contains(out, told) {
				t.Fatalf("not told: %s", out)
			}
			c.noLeftovers()
		})
	}
}

// noLeftovers checks that an update that failed left no half of the new version.
func (c *computer) noLeftovers() {
	c.t.Helper()
	entries, err := os.ReadDir(filepath.Dir(c.installed))
	if err != nil {
		c.t.Fatal(err)
	}
	for _, entry := range entries {
		if strings.Contains(entry.Name(), ".new-") {
			c.t.Errorf("left behind: %s", entry.Name())
		}
	}
	if _, err := os.Stat(c.data("versions", newVersion)); !os.IsNotExist(err) {
		c.t.Errorf("half a setup of the new version is left: %v", err)
	}
}

func (c *computer) data(elem ...string) string {
	root := filepath.Join(c.home, ".local", "share", "edgemason")
	if runtime.GOOS == "windows" {
		root = filepath.Join(c.home, "AppData", "Local", "edgemason")
	}
	return filepath.Join(append([]string{root}, elem...)...)
}

func (c *computer) assertNothingDownloaded() {
	c.t.Helper()
	if len(c.downloads) != 0 {
		c.t.Fatalf("downloaded %v", c.downloads)
	}
}

func TestAServerNamingAnOlderOrNoVersionChangesNothing(t *testing.T) {
	for _, expected := range []string{"0.0.9", doctor.AgentVersion, "", "99.0.0/../../evil"} {
		t.Run(expected, func(t *testing.T) {
			c := newComputer(t)
			c.expected = expected

			out, err := c.scan(c.installed)

			c.ranOn(doctor.AgentVersion, out, err)
			c.assertNothingDownloaded()
		})
	}
}

func TestABuildThatWasNotInstalledIsLeftAlone(t *testing.T) {
	c := newComputer(t)
	checkout := filepath.Join(t.TempDir(), exeName("edgemason-agent"))
	c.copy(builds.old, checkout)

	out, err := c.scan(checkout)

	c.ranOn(doctor.AgentVersion, out, err)
	c.assertNothingDownloaded()
}

// interrupt runs a test on the old agent that stops with one model not uploaded.
func (c *computer) interrupt() {
	c.t.Helper()
	c.expected, c.failing = doctor.AgentVersion, "PUT candidates/int8_full"
	if out, err := c.scan(c.installed); err == nil {
		c.t.Fatalf("the test was not interrupted: %s", out)
	}
	c.expected, c.failing = newVersion, ""
}

func TestAResumedTestDoesNotUpdate(t *testing.T) {
	c := newComputer(t)
	c.interrupt()

	out, err := c.scan(c.installed)

	c.ranOn(doctor.AgentVersion, out, err)
	c.assertNothingDownloaded()
}

func TestAResumedTestFinishesOnTheVersionItStartedWith(t *testing.T) {
	for name, upgrade := range map[string]func(*computer){
		// Another test updated the agent in the meantime.
		"after a self-update": func(c *computer) {
			if err := os.RemoveAll(c.data("jobs")); err != nil {
				c.t.Fatal(err)
			}
			c.uploaded, c.calls = map[string]bool{}, nil
			if out, err := c.scan(c.installed); err != nil || c.version() != newVersion {
				c.t.Fatalf("update: %v: %s", err, out)
			}
		},
		// The user ran the install command again.
		"after the install command": func(c *computer) {
			c.copy(builds.newer, c.installed)
			if out, err := c.run(c.installed, "setup-scan", "--prepare"); err != nil {
				c.t.Fatalf("install: %v: %s", err, out)
			}
		},
	} {
		t.Run(name, func(t *testing.T) {
			c := newComputer(t)
			c.interrupt()
			started := c.data("jobs")
			saved := c.t.TempDir()
			if err := os.CopyFS(saved, os.DirFS(started)); err != nil {
				c.t.Fatal(err)
			}
			upgrade(c)
			// Put the interrupted test back, as it was.
			if err := os.RemoveAll(started); err != nil {
				c.t.Fatal(err)
			}
			if err := os.CopyFS(started, os.DirFS(saved)); err != nil {
				c.t.Fatal(err)
			}
			c.uploaded = map[string]bool{"inputs": true, "fp32": true, "int8_k1": true, "int8_k2": true, "int8_k4": true}
			c.calls = nil

			out, err := c.scan(c.installed)

			if err != nil {
				t.Fatalf("scan: %v: %s", err, out)
			}
			if got := c.uploadedBy(); !slices.Equal(got, []string{doctor.AgentVersion}) {
				t.Fatalf("uploaded by %v: %s", got, out)
			}
			if got := c.version(); got != newVersion {
				t.Fatalf("installed version %s", got)
			}
		})
	}
}

// The browser can open the link again while the update is downloading; that ends
// the token the first launch was started with.
func TestASecondLinkDuringAnUpdateHandsItsTokenOn(t *testing.T) {
	c := newComputer(t)
	c.during = func() {
		c.mu.Lock()
		c.token = "st_new"
		c.mu.Unlock()
		out, err := c.open(c.installed, strings.Replace(agentLink, "st_abc", "st_new", 1))
		if err != nil || !strings.Contains(out, "already running") {
			t.Errorf("second link: %v: %s", err, out)
		}
	}

	out, err := c.scan(c.installed)

	c.ranOn(newVersion, out, err)
}

// Models from two versions must never meet in one test, so without the version
// that started it a test with work done cannot go on.
func TestAResumedTestWithoutItsVersionStops(t *testing.T) {
	for name, spoil := range map[string]func(c *computer, kept string){
		"the copy is gone": func(c *computer, kept string) {
			if err := os.Remove(kept); err != nil {
				c.t.Fatal(err)
			}
		},
		"the copy does not run": func(c *computer, kept string) {
			c.file(kept, "not a program")
		},
		"the copy is another version": func(c *computer, kept string) {
			c.copy(builds.newer, kept)
		},
	} {
		t.Run(name, func(t *testing.T) {
			c := newComputer(t)
			c.interrupt()
			c.copy(builds.newer, c.installed)
			spoil(c, c.data("versions", doctor.AgentVersion, exeName("edgemason-agent")))

			c.stops(c.installed)
		})
	}
	// A build that was not installed hands nothing on to the kept copy.
	t.Run("another build that was not installed", func(t *testing.T) {
		c := newComputer(t)
		c.interrupt()
		checkout := filepath.Join(t.TempDir(), exeName("edgemason-agent"))
		c.copy(builds.newer, checkout)

		c.stops(checkout)
	})
}

// stops checks that the agent at exe refuses the interrupted test and says what
// to do, without sending anything.
func (c *computer) stops(exe string) {
	c.t.Helper()
	c.calls = nil

	out, err := c.scan(exe)

	told := "this test was started with EdgeMason " + doctor.AgentVersion +
		", which cannot run on this computer now; cancel the test and create a new one"
	if err == nil || !strings.Contains(out, told) {
		c.t.Fatalf("not stopped: %v: %s", err, out)
	}
	for _, call := range c.calls {
		if !strings.HasPrefix(call, http.MethodGet+" ") {
			c.t.Errorf("sent %s: %s", call, out)
		}
	}
}
