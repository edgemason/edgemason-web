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
	failing   string // a call answered with 502
	downloads []string
	cutShort  string // a release file sent only in part
	server    *httptest.Server
}

func newComputer(t *testing.T) *computer {
	t.Helper()
	buildAgents(t)
	// A space in the home folder, as Windows accounts often have.
	root := filepath.Join(t.TempDir(), "Ada Lovelace")
	c := &computer{t: t, home: root, release: t.TempDir(), bin: t.TempDir(), expected: newVersion,
		uploaded: map[string]bool{}}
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
	if err := os.WriteFile(to, data, 0o755); err != nil {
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
	cut := c.cutShort
	c.mu.Unlock()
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
	case call == c.failing:
		w.WriteHeader(http.StatusBadGateway)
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
	return c.run(exe, "scan", "--model", filepath.Join(c.home, "model.onnx"),
		"--dataset", filepath.Join(c.home, "data set.zip"), "--approve-account", "ada@example.com", agentLink)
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
