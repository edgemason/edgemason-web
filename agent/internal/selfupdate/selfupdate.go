// Package selfupdate replaces the installed computer agent with a newer signed
// release. Nothing is replaced until the release's signature, the checksums of
// its files and the caller's own preparation of the new version have all passed.
package selfupdate

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/agentfile"
	"github.com/MayankDew08/edgemason-web/agent/internal/signing"
)

// A release is far smaller; these only stop a download that would fill the disk.
const (
	maxListSize  = 64 << 10
	maxAgentSize = 200 << 20
)

// newPrefix starts the name of a download that is not yet in place.
const newPrefix = "edgemason-agent.new-"

// The expected version comes from the server and goes into a download address,
// so nothing but numbers and dots is accepted.
var versionForm = regexp.MustCompile(`\A[0-9]{1,6}(\.[0-9]{1,6}){0,3}\z`)

func numbers(version string) (parts [4]int, ok bool) {
	if !versionForm.MatchString(version) {
		return parts, false
	}
	for i, part := range strings.Split(version, ".") {
		parts[i], _ = strconv.Atoi(part)
	}
	return parts, true
}

// Older reports whether version is below than. It is false if either of them is
// not a version, so that nothing unreadable ever leads to an update.
func Older(version, than string) bool {
	a, okA := numbers(version)
	b, okB := numbers(than)
	if !okA || !okB {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return a[i] < b[i]
		}
	}
	return false
}

// InstalledPath is where the install scripts put the computer agent.
func InstalledPath(goos string) (string, error) {
	if goos == "windows" {
		local := os.Getenv("LOCALAPPDATA")
		if local == "" {
			return "", errors.New("LOCALAPPDATA is not set")
		}
		return filepath.Join(local, "EdgeMason", agentfile.Name(goos)), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".local", "bin", agentfile.Name(goos)), nil
}

// IsInstalled reports whether exe, the running program, is the installed one. A
// link at the install path, such as one into a developer's checkout, is not.
func IsInstalled(goos, exe string) bool {
	path, err := InstalledPath(goos)
	if err != nil {
		return false
	}
	at, err := os.Lstat(path)
	if err != nil || !at.Mode().IsRegular() {
		return false
	}
	running, err := os.Stat(exe)
	return err == nil && os.SameFile(at, running)
}

// Version asks the agent at path what it is.
func Version(ctx context.Context, path string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, path, "--version").Output()
	if err != nil {
		return "", fmt.Errorf("run %s: %w", path, err)
	}
	return strings.TrimSpace(strings.TrimPrefix(string(out), "edgemason-agent ")), nil
}

// Release says where releases are and which key must have signed them.
type Release struct {
	URL       string // releases are in <URL>/agent-v<version>/
	PublicKey string
	GOOS      string
	GOARCH    string
}

func (r Release) asset() string {
	arch, ext := r.GOARCH, ""
	if arch == "arm" {
		arch = "armv6"
	}
	if r.GOOS == "windows" {
		ext = ".exe"
	}
	return "edgemason-agent-" + r.GOOS + "-" + arch + ext
}

func newClient() *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.DialContext = (&net.Dialer{Timeout: 30 * time.Second}).DialContext
	transport.ResponseHeaderTimeout = time.Minute
	return &http.Client{Transport: transport}
}

// download copies the release file at url into out, and returns its SHA-256.
func download(ctx context.Context, client *http.Client, url string, out io.Writer, limit int64) (string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return "", err
	}
	resp, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("download: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("download %s: %s", url, resp.Status)
	}
	sum := sha256.New()
	n, err := io.Copy(io.MultiWriter(out, sum), io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return "", fmt.Errorf("download %s: %w", url, err)
	}
	if n > limit {
		return "", fmt.Errorf("download %s: the file is too large", url)
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}

// checksums reads the lines of a SHA256SUMS file into name -> hash.
func checksums(list []byte) map[string]string {
	sums := map[string]string{}
	for line := range strings.Lines(string(list)) {
		if fields := strings.Fields(line); len(fields) == 2 {
			sums[strings.TrimPrefix(fields[1], "*")] = fields[0]
		}
	}
	return sums
}

// fetch writes the agent of one release into out, once the signature and both
// the agent's and the version file's checksums have been verified. The version
// file is signed too, so an old release under a newer tag is refused.
func (r Release) fetch(ctx context.Context, version string, out io.Writer) error {
	client := newClient()
	base := r.URL + "/agent-v" + version + "/"
	get := func(name string) ([]byte, string, error) {
		var data strings.Builder
		sum, err := download(ctx, client, base+name, &data, maxListSize)
		return []byte(data.String()), sum, err
	}
	list, _, err := get("SHA256SUMS")
	if err != nil {
		return err
	}
	signature, _, err := get("SHA256SUMS.sig")
	if err != nil {
		return err
	}
	if err := signing.Verify(r.PublicKey, list, signature); err != nil {
		return err
	}
	sums := checksums(list)
	named, sum, err := get("VERSION")
	if err != nil {
		return err
	}
	if sum != sums["VERSION"] || strings.TrimSpace(string(named)) != version {
		return fmt.Errorf("the release tagged %s is not version %s", version, version)
	}
	sum, err = download(ctx, client, base+r.asset(), out, maxAgentSize)
	if err != nil {
		return err
	}
	if sum != sums[r.asset()] {
		return fmt.Errorf("the checksum of %s does not match", r.asset())
	}
	return nil
}

// Install puts the agent of release version in place of the one at target.
// prepare runs the downloaded agent's setup before the old one is replaced, so
// that a setup that fails leaves the old version working.
func (r Release) Install(ctx context.Context, version, target string, prepare func(agent string) error) error {
	if !versionForm.MatchString(version) {
		return fmt.Errorf("%q is not a version", version)
	}
	dir := filepath.Dir(target)
	removeLeftovers(r.GOOS, target)
	ext := filepath.Ext(target) // Windows only runs a file named .exe
	file, err := os.CreateTemp(dir, newPrefix+"*"+ext)
	if err != nil {
		return err
	}
	defer os.Remove(file.Name()) // gone already once it is in place
	err = r.fetch(ctx, version, file)
	if err := errors.Join(err, file.Close()); err != nil {
		return err
	}
	if err := os.Chmod(file.Name(), 0o755); err != nil {
		return err
	}
	got, err := Version(ctx, file.Name())
	if err != nil {
		return err
	}
	if got != version {
		return fmt.Errorf("the downloaded agent says it is %q, not %s", got, version)
	}
	if err := prepare(file.Name()); err != nil {
		return fmt.Errorf("set up version %s: %w", version, err)
	}
	return replace(r.GOOS, file.Name(), target)
}

// replace moves the new agent over the old one. Windows cannot overwrite a
// running program, but it can rename it.
func replace(goos, from, target string) error {
	if goos != "windows" {
		return os.Rename(from, target)
	}
	old := target + "." + strconv.FormatInt(time.Now().UnixNano(), 36) + ".old"
	if err := os.Rename(target, old); err != nil {
		return err
	}
	if err := os.Rename(from, target); err != nil {
		return errors.Join(err, os.Rename(old, target))
	}
	return nil
}

// removeLeftovers deletes what earlier updates of target could not. Its folder
// can be shared with other programs, so only names this file makes are matched:
// a download that never finished and, on Windows, a replaced program.
func removeLeftovers(goos, target string) {
	names := regexp.QuoteMeta(newPrefix) + `[0-9]+` + regexp.QuoteMeta(filepath.Ext(target))
	if goos == "windows" {
		names += "|" + regexp.QuoteMeta(filepath.Base(target)) + `\.[0-9a-z]+\.old`
	}
	leftover := regexp.MustCompile(`\A(?:` + names + `)\z`)
	dir := filepath.Dir(target)
	entries, _ := os.ReadDir(dir)
	for _, entry := range entries {
		if leftover.MatchString(entry.Name()) {
			_ = os.Remove(filepath.Join(dir, entry.Name())) // a program still running on Windows stays
		}
	}
}
