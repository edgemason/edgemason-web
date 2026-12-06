package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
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
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("config mode = %o, want 0600", info.Mode().Perm())
	}

	stdout.Reset()
	stderr.Reset()
	code, err = runReport([]string{"--server", srv.URL}, fixtureSource("pi5-64-healthy"), &stdout, &stderr, deps)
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
	var stdout, stderr bytes.Buffer
	code, err := runReport([]string{"--server", "http://localhost:8000"}, fixtureSource("pi5-64-healthy"), &stdout, &stderr, defaultPairDeps())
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

	var stdout, stderr bytes.Buffer
	deps := defaultPairDeps()
	deps.httpClient = srv.Client()
	code, err := runReport([]string{"--server", srv.URL}, fixtureSource("pi5-64-healthy"), &stdout, &stderr, deps)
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
