package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

const testScanToken = "st_abc"

const testLink = "edgemason-agent://scan?job=42&token=" + testScanToken

var allRecipes = []string{"fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full"}

type received struct {
	call   string // "PUT inputs", "PUT candidates/fp32", "POST progress", ...
	fields map[string]string
	file   string
}

// fakeServer plays the agent endpoints of one job.
type fakeServer struct {
	t      *testing.T
	url    string
	mu     sync.Mutex
	calls  []received
	email  string
	status map[string]int // call -> status it is answered with instead of 200
	delay  map[string]time.Duration
}

func newFakeServer(t *testing.T) *fakeServer {
	s := &fakeServer{t: t, email: "alice@example.com", status: map[string]int{}, delay: map[string]time.Duration{}}
	srv := httptest.NewServer(s)
	t.Cleanup(srv.Close)
	s.url = srv.URL
	return s
}

func (s *fakeServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	call := r.Method + " " + strings.TrimPrefix(strings.TrimPrefix(r.URL.Path, "/api/v1/agent/jobs/42"), "/")
	if r.Header.Get("Authorization") != "Bearer "+testScanToken {
		s.t.Errorf("%s: wrong Authorization %q", call, r.Header.Get("Authorization"))
	}
	got := received{call: call, fields: map[string]string{}}
	switch {
	case r.Method == http.MethodPut:
		if r.ContentLength <= 0 {
			s.t.Errorf("%s: no Content-Length", call)
		}
		if err := r.ParseMultipartForm(1 << 20); err != nil {
			s.t.Errorf("%s: %v", call, err)
			return
		}
		for name, values := range r.MultipartForm.Value {
			got.fields[name] = values[0]
		}
		file, _, err := r.FormFile("file")
		if err != nil {
			s.t.Errorf("%s: %v", call, err)
			return
		}
		data, _ := io.ReadAll(file)
		got.file = string(data)
	case r.Method == http.MethodPost:
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			s.t.Errorf("%s: %v", call, err)
		}
		for name, value := range body {
			got.fields[name] = fmt.Sprint(value)
		}
	}

	s.mu.Lock()
	s.calls = append(s.calls, got)
	status, delay := s.status[call], s.delay[call]
	s.mu.Unlock()
	time.Sleep(delay)

	if status != 0 {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(`{"error":"job_not_active","message":"This test has already finished"}`))
		return
	}
	if call != "GET " {
		_, _ = w.Write([]byte(`{"stored":true}`))
		return
	}
	var candidates []map[string]any
	for _, recipe := range allRecipes {
		candidates = append(candidates, map[string]any{"recipe": recipe, "status": "pending", "uploaded": false})
	}
	s.mu.Lock()
	email := s.email
	s.mu.Unlock()
	_ = json.NewEncoder(w).Encode(map[string]any{
		"account_email": email, "device_name": "kitchen pi", "preprocess_mode": "imagenet_meanstd",
		"ram_available_mb": 512.5, "max_model_bytes": 1000, "max_inputs_bytes": 1000,
		"inputs_uploaded": false, "candidates": candidates,
	})
}

// all returns the calls received, without the check-ins and progress.
func (s *fakeServer) all(keep func(received) bool) []received {
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []received
	for _, c := range s.calls {
		if keep(c) {
			out = append(out, c)
		}
	}
	return out
}

func (s *fakeServer) changes() []string {
	var out []string
	for _, c := range s.all(func(c received) bool { return c.call != "GET " }) {
		out = append(out, c.call)
	}
	return out
}

func (s *fakeServer) progress(step string) int {
	return len(s.all(func(c received) bool { return c.call == "POST progress" && c.fields["step"] == step }))
}

type fakeDialogs struct {
	confirmed []bool     // answers, in order; none left means No
	files     []string   // chosen in order; none left means the window is closed
	asked     []string   // confirm texts
	titles    []string   // file window titles
	shown     []string   // messages
}

func (d *fakeDialogs) confirm(title, text string) bool {
	d.asked = append(d.asked, text)
	if len(d.confirmed) == 0 {
		return false
	}
	answer := d.confirmed[0]
	d.confirmed = d.confirmed[1:]
	return answer
}

func (d *fakeDialogs) chooseFile(title string, _ fileKind) (string, error) {
	d.titles = append(d.titles, title)
	if len(d.files) == 0 {
		return "", errDialogCanceled
	}
	file := d.files[0]
	d.files = d.files[1:]
	return file, nil
}

func (d *fakeDialogs) show(title, text string) { d.shown = append(d.shown, text) }

// scanner is a computer set up to scan against a fake server.
type scanner struct {
	t              *testing.T
	server         *fakeServer
	dialogs        *fakeDialogs
	driver         fakeDriver
	data           string
	model, dataset string
	checkIn        time.Duration
}

func newScanner(t *testing.T) *scanner {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("HOME", dir)
	t.Setenv("USERPROFILE", dir)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(dir, "config"))
	s := &scanner{
		t:       t,
		server:  newFakeServer(t),
		dialogs: &fakeDialogs{},
		driver:  fakeDriver{Trace: filepath.Join(dir, "driver.trace")},
		data:    filepath.Join(dir, "data"),
		model:   filepath.Join(dir, "my model.onnx"),
		dataset: filepath.Join(dir, "my images.zip"),
		checkIn: time.Hour,
	}
	s.write(s.model, "a model")
	s.write(s.dataset, "images")
	if err := saveScanServer("linux", s.server.url); err != nil {
		t.Fatal(err)
	}
	return s
}

func (s *scanner) write(path, text string) {
	s.t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		s.t.Fatal(err)
	}
}

func (s *scanner) deps() scanDeps {
	raw, err := json.Marshal(s.driver)
	if err != nil {
		s.t.Fatal(err)
	}
	return scanDeps{
		goos:    "linux",
		dialogs: s.dialogs,
		driver: func(args ...string) (*exec.Cmd, error) {
			cmd := exec.Command(os.Args[0], args...)
			cmd.Env = append(os.Environ(), fakeDriverEnv+"="+string(raw))
			return cmd, nil
		},
		dataDir: s.data,
		client:  newScanHTTPClient(),
		checkIn: s.checkIn,
		stall:   time.Minute,
	}
}

func (s *scanner) scan(args ...string) (int, string) {
	s.t.Helper()
	var out bytes.Buffer
	code, err := runScan(args, &out, &out, s.deps())
	if err != nil {
		out.WriteString(err.Error())
	}
	return code, out.String()
}

// approved runs a scan of an approved account with both files given.
func (s *scanner) approved() (int, string) {
	s.t.Helper()
	return s.scan("--model", s.model, "--dataset", s.dataset, "--approve-account", "alice@example.com", testLink)
}

// jobFolders are the job folders left on this computer.
func (s *scanner) jobFolders() []string {
	s.t.Helper()
	entries, err := os.ReadDir(filepath.Join(s.data, "jobs"))
	if err != nil && !os.IsNotExist(err) {
		s.t.Fatal(err)
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

// starts are the driver's argument lines, one per start.
func (s *scanner) starts() []string {
	data, _ := os.ReadFile(s.driver.Trace)
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

func TestScanUploadsTheTestImagesThenEveryResult(t *testing.T) {
	s := newScanner(t)
	s.driver.Skipped = map[string]string{"int8_k2": "too_big"}
	s.driver.Failed = map[string]string{"int8_k4": "quantizer crashed"}

	if code, out := s.approved(); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}

	sent := s.server.all(func(c received) bool { return c.call != "GET " && c.call != "POST progress" })
	var calls []string
	for _, c := range sent {
		calls = append(calls, c.call)
	}
	want := []string{
		"PUT inputs", "PUT candidates/fp32", "PUT candidates/int8_k1",
		"POST candidates/int8_k2/outcome", "POST candidates/int8_k4/outcome", "PUT candidates/int8_full",
	}
	if !slices.Equal(calls, want) {
		t.Fatalf("calls = %v, want %v", calls, want)
	}
	if sent[0].file != "the images" || sent[1].file != "model fp32" {
		t.Fatalf("files = %q, %q", sent[0].file, sent[1].file)
	}
	wantFields := map[string]string{"accuracy": "0.89", "accuracy_top5": "0.98", "accuracy_drop": "0.01"}
	for name, value := range wantFields {
		if sent[1].fields[name] != value {
			t.Errorf("%s = %q, want %q", name, sent[1].fields[name], value)
		}
	}
	if sent[3].fields["status"] != "skipped" || sent[3].fields["reason"] != "too_big" {
		t.Errorf("outcome = %v", sent[3].fields)
	}
	if sent[4].fields["status"] != "failed" || sent[4].fields["reason"] != "quantizer crashed" {
		t.Errorf("outcome = %v", sent[4].fields)
	}

	// Every step is reported in order.
	var steps []string
	for _, c := range s.server.all(func(c received) bool { return c.call == "POST progress" }) {
		steps = append(steps, strings.TrimSpace(c.fields["step"]+" "+c.fields["recipe"]))
	}
	wantSteps := []string{
		"validating", "baseline", "scanning", "building fp32", "building int8_k1",
		"building int8_k2", "building int8_k4", "building int8_full",
	}
	if !slices.Equal(steps, wantSteps) {
		t.Fatalf("steps = %v, want %v", steps, wantSteps)
	}

	// The driver: checked once, then run, with the Pi's free memory.
	starts := s.starts()
	if len(starts) != 2 || !strings.Contains(starts[0], "--check-only") {
		t.Fatalf("starts = %q", starts)
	}
	for _, part := range []string{
		"--model " + s.model, "--dataset " + s.dataset, "--preprocess-mode imagenet_meanstd",
		"--ram-available-mb 512.5", "--work-dir ", "--log-file ",
	} {
		if !strings.Contains(starts[1], part) {
			t.Errorf("driver arguments lack %q: %s", part, starts[1])
		}
	}
}

// G8: the local folder goes only once the server has everything.
func TestLocalFolderIsDeletedOnceEveryResultIsConfirmed(t *testing.T) {
	s := newScanner(t)

	if code, out := s.approved(); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	if left := s.jobFolders(); len(left) != 0 {
		t.Fatalf("job folders left: %v", left)
	}
	for _, mine := range []string{s.model, s.dataset} {
		if _, err := os.Stat(mine); err != nil {
			t.Fatalf("the user's own file is gone: %v", err)
		}
	}
}

func TestLocalFolderIsKeptWhileAResultIsUnconfirmed(t *testing.T) {
	for _, call := range []string{"PUT inputs", "PUT candidates/int8_full", "POST candidates/int8_k1/outcome"} {
		t.Run(call, func(t *testing.T) {
			s := newScanner(t)
			s.driver.Skipped = map[string]string{"int8_k1": "too_big"}
			s.server.status[call] = http.StatusBadGateway

			code, out := s.approved()

			if code != 1 || !strings.Contains(out, "Start again") {
				t.Fatalf("exit %d: %s", code, out)
			}
			if left := s.jobFolders(); len(left) != 1 {
				t.Fatalf("job folders left: %v", left)
			}
			folder := filepath.Join(s.data, "jobs", s.jobFolders()[0])
			if _, err := os.Stat(filepath.Join(folder, "int8_full.onnx")); err != nil {
				t.Fatalf("the built model is gone: %v", err)
			}
		})
	}
}

// G10: check-ins continue while the agent works, and stop when it exits.
func TestCheckInsContinueUntilTheAgentExits(t *testing.T) {
	s := newScanner(t)
	s.checkIn = 20 * time.Millisecond
	s.driver.ScanMs = 400
	s.server.delay["PUT candidates/int8_full"] = 400 * time.Millisecond

	if code, out := s.approved(); code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}

	// Each step is reported once; anything more is a check-in.
	if n := s.server.progress("scanning"); n < 3 {
		t.Errorf("check-ins during the scan: %d", n-1)
	}
	if n := s.server.progress("building"); n < 8 {
		t.Errorf("check-ins during the last upload: %d", n-5)
	}
	after := len(s.server.changes())
	time.Sleep(100 * time.Millisecond)
	if now := len(s.server.changes()); now != after {
		t.Errorf("%d requests after the agent exited", now-after)
	}
}
