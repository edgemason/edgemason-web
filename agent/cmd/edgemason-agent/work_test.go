package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

func TestWorkLoopHappyPathAndRetry(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	cacheDir := filepath.Join(t.TempDir(), "jobs")
	pidPath := filepath.Join(t.TempDir(), "agent.pid")

	var workCalls atomic.Int32
	var inputsCalls atomic.Int32
	var measCalls atomic.Int32
	var gotPayload measurementPayload

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/devices/42/work":
			n := workCalls.Add(1)
			if n == 1 {
				_ = json.NewEncoder(w).Encode(workAssignment{
					JobID:       9,
					CandidateID: 1,
					Recipe:      "fp32",
					ArtifactURL: "/api/v1/jobs/9/candidates/1/artifact",
					InputsURL:   "/api/v1/jobs/9/inputs",
					TimeoutS:    5,
				})
				return
			}
			w.WriteHeader(http.StatusNoContent)
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/jobs/9/inputs":
			inputsCalls.Add(1)
			_, _ = w.Write([]byte("NPYDATA"))
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/jobs/9/candidates/1/artifact":
			_, _ = w.Write([]byte("ONNXDATA"))
		case r.Method == http.MethodPost && r.URL.Path == "/api/v1/jobs/9/candidates/1/measurement":
			n := measCalls.Add(1)
			if n <= 2 {
				w.WriteHeader(http.StatusServiceUnavailable)
				return
			}
			body, _ := io.ReadAll(r.Body)
			_ = json.Unmarshal(body, &gotPayload)
			w.WriteHeader(http.StatusAccepted)
			_, _ = w.Write([]byte(`{"stored":true}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	if err := saveConfig(agentConfig{ServerURL: srv.URL, DeviceToken: "tk_123", DeviceID: 42}); err != nil {
		t.Fatal(err)
	}

	var stdout, stderr bytes.Buffer
	deps := workDeps{
		httpClient:   srv.Client(),
		sleep:        func(time.Duration) {},
		pollInterval: 1 * time.Millisecond,
		jitter:       0,
		cacheDir:     cacheDir,
		pidPath:      pidPath,
		maxSteps:     2,
		runBench: func(ctx context.Context, modelPath, inputsPath string) ([]byte, error) {
			return []byte(`{"p50_ms": 11.2, "p95_ms": 13.4, "peak_memory_mb": 98.5, "warmup_runs": 10, "benchmark_runs": 100, "bench_version": "0.3.0"}`), nil
		},
	}

	code := runWorkLoop(context.Background(), &stdout, &stderr, deps)
	if code != 0 {
		t.Fatalf("code = %d, stderr = %q", code, stderr.String())
	}
	if measCalls.Load() != 3 {
		t.Fatalf("measCalls = %d, want 3 (2 retries + 1 success)", measCalls.Load())
	}
	if gotPayload.Status != "completed" || gotPayload.P50MS == nil || *gotPayload.P50MS != 11.2 {
		t.Fatalf("unexpected measurement payload: %+v", gotPayload)
	}
	// Model file must be deleted after measurement
	if _, err := os.Stat(filepath.Join(cacheDir, "9", "fp32.onnx")); !os.IsNotExist(err) {
		t.Fatalf("expected fp32.onnx to be deleted, err=%v", err)
	}
	// inputs.npy stays cached
	if _, err := os.Stat(filepath.Join(cacheDir, "9", "inputs.npy")); err != nil {
		t.Fatalf("expected inputs.npy to be cached, err=%v", err)
	}
}

func TestWorkLoopBenchmarkTimeout(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	cacheDir := filepath.Join(t.TempDir(), "jobs")

	var gotPayload measurementPayload
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/devices/42/work":
			_ = json.NewEncoder(w).Encode(workAssignment{
				JobID:       10,
				CandidateID: 2,
				Recipe:      "int8_full",
				ArtifactURL: "/api/v1/jobs/10/candidates/2/artifact",
				InputsURL:   "/api/v1/jobs/10/inputs",
				TimeoutS:    1,
			})
		case "/api/v1/jobs/10/inputs", "/api/v1/jobs/10/candidates/2/artifact":
			_, _ = w.Write([]byte("DATA"))
		case "/api/v1/jobs/10/candidates/2/measurement":
			body, _ := io.ReadAll(r.Body)
			_ = json.Unmarshal(body, &gotPayload)
			w.WriteHeader(http.StatusAccepted)
		}
	}))
	defer srv.Close()

	if err := saveConfig(agentConfig{ServerURL: srv.URL, DeviceToken: "tk_123", DeviceID: 42}); err != nil {
		t.Fatal(err)
	}

	var stdout, stderr bytes.Buffer
	deps := workDeps{
		httpClient: srv.Client(),
		sleep:      func(time.Duration) {},
		cacheDir:   cacheDir,
		maxSteps:   1,
		runBench: func(ctx context.Context, modelPath, inputsPath string) ([]byte, error) {
			<-ctx.Done()
			return nil, ctx.Err()
		},
	}

	code := runWorkLoop(context.Background(), &stdout, &stderr, deps)
	if code != 0 {
		t.Fatalf("code = %d, stderr = %q", code, stderr.String())
	}
	if gotPayload.Status != "failed" || gotPayload.FailureReason != "benchmark_timeout" {
		t.Fatalf("got %+v, want benchmark_timeout", gotPayload)
	}
}

func TestA4Work429RetryAfterContinuesLoop(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	var workCalls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if workCalls.Add(1) == 1 {
			w.Header().Set("Retry-After", "45")
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	}))
	defer srv.Close()

	if err := saveConfig(agentConfig{ServerURL: srv.URL, DeviceToken: "tk_123", DeviceID: 42}); err != nil {
		t.Fatal(err)
	}

	var sleeps []time.Duration
	var stdout, stderr bytes.Buffer
	deps := workDeps{
		httpClient:   srv.Client(),
		sleep:        func(d time.Duration) { sleeps = append(sleeps, d) },
		pollInterval: 30 * time.Second,
		maxSteps:     2,
	}
	code := runWorkLoop(context.Background(), &stdout, &stderr, deps)
	if code != 0 {
		t.Fatalf("code = %d, stderr = %q", code, stderr.String())
	}
	if len(sleeps) < 1 || sleeps[0] < 45*time.Second {
		t.Fatalf("expected first sleep >= 45s on 429, got %v", sleeps)
	}
}

func TestA5MeasurementPost429RetriesAnd403Permanent(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) == 1 {
			w.Header().Set("Retry-After", "2")
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}
		w.WriteHeader(http.StatusAccepted)
	}))
	defer srv.Close()

	var sleeps []time.Duration
	deps := workDeps{
		httpClient: srv.Client(),
		sleep:      func(d time.Duration) { sleeps = append(sleeps, d) },
	}
	err := postMeasurementWithRetry(
		context.Background(),
		srv.URL,
		"tk_123",
		workAssignment{JobID: 1, CandidateID: 2},
		measurementPayload{Status: "completed"},
		deps,
	)
	if err != nil {
		t.Fatalf("expected 429 then 202 to succeed, got %v", err)
	}
	if len(sleeps) != 1 || sleeps[0] != 2*time.Second {
		t.Fatalf("expected sleep [2s], got %v", sleeps)
	}

	var calls403 atomic.Int32
	srv403 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls403.Add(1)
		w.WriteHeader(http.StatusForbidden)
	}))
	defer srv403.Close()

	deps403 := workDeps{
		httpClient: srv403.Client(),
		sleep:      func(d time.Duration) {},
	}
	err403 := postMeasurementWithRetry(
		context.Background(),
		srv403.URL,
		"tk_123",
		workAssignment{JobID: 1, CandidateID: 2},
		measurementPayload{Status: "completed"},
		deps403,
	)
	if err403 == nil || calls403.Load() != 1 {
		t.Fatalf("expected 403 to fail permanently without retry, got err=%v calls=%d", err403, calls403.Load())
	}
}
