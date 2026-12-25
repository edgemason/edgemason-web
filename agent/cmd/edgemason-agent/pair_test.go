package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestPairAndReportEndToEnd(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())

	var tokenCalls atomic.Int32
	var uploadedBody []byte
	var uploadedAuth string

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/device/code":
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"user_code":        "ABCD-1234",
				"device_code":      "devcode-secret-12345678901234567890",
				"verification_uri": "http://localhost:8000/pair",
				"interval":         1,
				"expires_in":       60,
			})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/device/token":
			n := tokenCalls.Add(1)
			w.Header().Set("Content-Type", "application/json")
			if n == 1 {
				w.WriteHeader(http.StatusBadRequest)
				_ = json.NewEncoder(w).Encode(map[string]string{"error": "authorization_pending"})
				return
			}
			if n == 2 {
				w.WriteHeader(http.StatusBadRequest)
				_ = json.NewEncoder(w).Encode(map[string]string{"error": "slow_down"})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"device_token": "tk_test_token_123456789012345678901234",
				"device_id":    42,
				"token_type":   "Bearer",
			})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/devices/42/reports":
			uploadedAuth = r.Header.Get("Authorization")
			uploadedBody, _ = io.ReadAll(r.Body)
			w.WriteHeader(http.StatusAccepted)
			_, _ = w.Write([]byte(`{"stored":true}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	var sleeps []time.Duration
	deps := pairDeps{
		httpClient: srv.Client(),
		sleep:      func(d time.Duration) { sleeps = append(sleeps, d) },
		now:        time.Now,
	}

	var stdout, stderr bytes.Buffer
	code, err := runPair([]string{"--server", srv.URL}, &stdout, &stderr, deps)
	if code != 0 || err != nil {
		t.Fatalf("pair exit = %d, err = %v, stderr = %q", code, err, stderr.String())
	}
	if !strings.Contains(stderr.String(), "Enter code: ABCD-1234") {
		t.Fatalf("stderr = %q, want Enter code prompt", stderr.String())
	}
	if !strings.Contains(stdout.String(), "Paired as device 42.") {
		t.Fatalf("stdout = %q, want Paired as device 42.", stdout.String())
	}
	if len(sleeps) != 3 || sleeps[0] != 1*time.Second || sleeps[2] != 2*time.Second {
		t.Fatalf("sleeps = %v, want slow_down to double interval", sleeps)
	}

	cfgPath, err := configPath()
	if err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	// Windows has no Unix permission bits, and pair only runs on a Pi.
	if runtime.GOOS != "windows" && info.Mode().Perm() != 0o600 {
		t.Fatalf("config mode = %o, want 0600", info.Mode().Perm())
	}

	stdout.Reset()
	stderr.Reset()
	code, err = runReport([]string{"--server", srv.URL}, fixtureSource("pi5-64-healthy"), &stderr, deps)
	if code != 0 || err != nil {
		t.Fatalf("report exit = %d, err = %v, stderr = %q", code, err, stderr.String())
	}
	if uploadedAuth != "Bearer tk_test_token_123456789012345678901234" {
		t.Fatalf("Authorization = %q", uploadedAuth)
	}
	var report map[string]any
	if err := json.Unmarshal(uploadedBody, &report); err != nil {
		t.Fatalf("uploaded body is not JSON: %v", err)
	}
	if report["schema_version"] != float64(1) {
		t.Fatalf("schema_version = %v", report["schema_version"])
	}
}

func TestReportMissingConfig(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	var stderr bytes.Buffer
	code, err := runReport([]string{"--server", "http://localhost:8000"}, fixtureSource("pi5-64-healthy"), &stderr, defaultPairDeps())
	if code != 1 || err != nil || !strings.Contains(stderr.String(), "run 'pair' first") {
		t.Fatalf("exit = %d, err = %v, stderr = %q", code, err, stderr.String())
	}
}

func TestReport401DeletesConfig(t *testing.T) {
	cfgDir := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", cfgDir)
	if err := saveConfig(agentConfig{
		ServerURL:   "http://localhost:8000",
		DeviceToken: "tk_revoked",
		DeviceID:    7,
	}); err != nil {
		t.Fatal(err)
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
	}))
	defer srv.Close()

	var stderr bytes.Buffer
	deps := defaultPairDeps()
	deps.httpClient = srv.Client()
	code, err := runReport([]string{"--server", srv.URL}, fixtureSource("pi5-64-healthy"), &stderr, deps)
	if code != 1 || err != nil || !strings.Contains(stderr.String(), "device revoked, re-run pair") {
		t.Fatalf("exit = %d, err = %v, stderr = %q", code, err, stderr.String())
	}
	if _, err := os.Stat(filepath.Join(cfgDir, "edgemason", "config.json")); !os.IsNotExist(err) {
		t.Fatalf("expected config.json to be deleted, err = %v", err)
	}
}

func TestPairExpired(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/device/code" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"user_code":        "WXYZ-5678",
				"device_code":      "devcode-expired-12345678901234567890",
				"verification_uri": "http://localhost:8000/pair",
				"interval":         1,
				"expires_in":       10,
			})
			return
		}
		w.WriteHeader(http.StatusBadRequest)
		_ = json.NewEncoder(w).Encode(map[string]string{"error": "expired_token"})
	}))
	defer srv.Close()

	deps := pairDeps{
		httpClient: srv.Client(),
		sleep:      func(time.Duration) {},
		now:        time.Now,
	}
	var stdout, stderr bytes.Buffer
	code, err := runPair([]string{"--server", srv.URL}, &stdout, &stderr, deps)
	if code != 1 || err != nil || !strings.Contains(stderr.String(), "expired") {
		t.Fatalf("exit = %d, err = %v, stderr = %q", code, err, stderr.String())
	}
}

func TestPairMissingServerPrintsUsage(t *testing.T) {
	var stdout, stderr bytes.Buffer
	code := runWithSource([]string{"pair"}, fixtureSource("pi5-64-healthy"), &stdout, &stderr)
	if code != 2 || !strings.Contains(stderr.String(), "ERR_USAGE") || !strings.Contains(stderr.String(), "Usage:") {
		t.Fatalf("exit = %d, stderr = %q", code, stderr.String())
	}
}

func TestA1DeviceCode429RetryAfter(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())

	var codeCalls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/device/code":
			if codeCalls.Add(1) == 1 {
				w.Header().Set("Retry-After", "2")
				w.WriteHeader(http.StatusTooManyRequests)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"user_code":        "ABCD-1234",
				"device_code":      "devcode-secret-12345678901234567890",
				"verification_uri": "http://localhost:8000/pair",
				"interval":         1,
				"expires_in":       60,
			})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/device/token":
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"device_token": "tk_test_token_123456789012345678901234",
				"device_id":    42,
				"token_type":   "Bearer",
			})
		}
	}))
	defer srv.Close()

	var sleeps []time.Duration
	now := time.Unix(1000, 0)
	deps := pairDeps{
		httpClient: srv.Client(),
		sleep: func(d time.Duration) {
			sleeps = append(sleeps, d)
			now = now.Add(d)
		},
		now: func() time.Time { return now },
	}
	var out, errOut bytes.Buffer
	code, err := runPair([]string{"--server", srv.URL}, &out, &errOut, deps)
	if err != nil || code != 0 {
		t.Fatalf("expected pair success, got code=%d err=%v stderr=%s", code, err, errOut.String())
	}
	if len(sleeps) < 1 || sleeps[0] != 2*time.Second {
		t.Fatalf("expected first sleep to be 2s for Retry-After, got %v", sleeps)
	}
}

func TestA2DeviceCode429ExhaustsRetries(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())

	var codeCalls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		codeCalls.Add(1)
		w.Header().Set("Retry-After", "1")
		w.WriteHeader(http.StatusTooManyRequests)
	}))
	defer srv.Close()

	var sleeps []time.Duration
	deps := pairDeps{
		httpClient: srv.Client(),
		sleep:      func(d time.Duration) { sleeps = append(sleeps, d) },
		now:        time.Now,
	}
	var out, errOut bytes.Buffer
	code, _ := runPair([]string{"--server", srv.URL}, &out, &errOut, deps)
	if code == 0 {
		t.Fatalf("expected non-zero exit after 429 retries exhausted")
	}
	if codeCalls.Load() != 4 {
		t.Fatalf("expected 1 initial + 3 retries = 4 calls, got %d", codeCalls.Load())
	}
	if !strings.Contains(strings.ToLower(errOut.String()), "rate limit") {
		t.Fatalf("expected clear rate-limit error on stderr, got %q", errOut.String())
	}
}

func TestA3DeviceTokenBare429AndRetryAfter(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())

	var tokenCalls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/device/code":
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"user_code":        "ABCD-1234",
				"device_code":      "devcode-secret-12345678901234567890",
				"verification_uri": "http://localhost:8000/pair",
				"interval":         1,
				"expires_in":       600,
			})
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/device/token":
			n := tokenCalls.Add(1)
			w.Header().Set("Content-Type", "application/json")
			if n == 1 {
				w.WriteHeader(http.StatusTooManyRequests)
				return
			}
			if n == 2 {
				w.Header().Set("Retry-After", "20")
				w.WriteHeader(http.StatusBadRequest)
				_ = json.NewEncoder(w).Encode(map[string]string{"error": "slow_down"})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"device_token": "tk_test_token_123456789012345678901234",
				"device_id":    42,
				"token_type":   "Bearer",
			})
		}
	}))
	defer srv.Close()

	var sleeps []time.Duration
	now := time.Unix(1000, 0)
	deps := pairDeps{
		httpClient: srv.Client(),
		sleep: func(d time.Duration) {
			sleeps = append(sleeps, d)
			now = now.Add(d)
		},
		now: func() time.Time { return now },
	}
	var out, errOut bytes.Buffer
	code, err := runPair([]string{"--server", srv.URL}, &out, &errOut, deps)
	if err != nil || code != 0 {
		t.Fatalf("expected pair success, got code=%d err=%v stderr=%s", code, err, errOut.String())
	}
	if len(sleeps) != 3 || sleeps[1] != 2*time.Second || sleeps[2] < 20*time.Second {
		t.Fatalf("expected sleeps [1s, 2s, >=20s], got %v", sleeps)
	}
}
