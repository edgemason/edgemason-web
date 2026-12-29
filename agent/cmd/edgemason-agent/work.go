package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
)

type workAssignment struct {
	JobID       int64  `json:"job_id"`
	CandidateID int64  `json:"candidate_id"`
	Recipe      string `json:"recipe"`
	ArtifactURL string `json:"artifact_url"`
	InputsURL   string `json:"inputs_url"`
	TimeoutS    int    `json:"timeout_s"`
}

type benchOutput struct {
	P50MS         float64 `json:"p50_ms"`
	P95MS         float64 `json:"p95_ms"`
	PeakMemoryMB  float64 `json:"peak_memory_mb"`
	WarmupRuns    int     `json:"warmup_runs"`
	BenchmarkRuns int     `json:"benchmark_runs"`
	BenchVersion  string  `json:"bench_version"`
	Error         string  `json:"error"`
	Detail        string  `json:"detail"`
}

type measurementPayload struct {
	Status        string   `json:"status"`
	P50MS         *float64 `json:"p50_ms,omitempty"`
	P95MS         *float64 `json:"p95_ms,omitempty"`
	PeakMemoryMB  *float64 `json:"peak_memory_mb,omitempty"`
	BenchmarkRuns *int     `json:"benchmark_runs,omitempty"`
	WarmupRuns    *int     `json:"warmup_runs,omitempty"`
	AgentVersion  string   `json:"agent_version,omitempty"`
	BenchVersion  string   `json:"bench_version,omitempty"`
	FailureReason string   `json:"failure_reason,omitempty"`
	Detail        string   `json:"detail,omitempty"`
}

type workDeps struct {
	httpClient   *http.Client
	sleep        func(time.Duration)
	pollInterval time.Duration
	jitter       time.Duration
	cacheDir     string
	pidPath      string
	runBench     func(ctx context.Context, modelPath, inputsPath string) ([]byte, error)
	removeVenv   func() error
	maxSteps     int // 0 = run forever
}

func defaultCacheDir() string {
	if xdg := os.Getenv("XDG_CACHE_HOME"); xdg != "" {
		return filepath.Join(xdg, "edgemason", "jobs")
	}
	if home, err := os.UserHomeDir(); err == nil {
		return filepath.Join(home, ".cache", "edgemason", "jobs")
	}
	return filepath.Join(os.TempDir(), "edgemason", "jobs")
}

func defaultPIDPath() string {
	if os.Geteuid() == 0 {
		return "/run/edgemason-agent.pid"
	}
	if xdg := os.Getenv("XDG_RUNTIME_DIR"); xdg != "" {
		return filepath.Join(xdg, "edgemason-agent.pid")
	}
	return filepath.Join(os.TempDir(), "edgemason-agent.pid")
}

func defaultBenchRunner(ctx context.Context, modelPath, inputsPath string) ([]byte, error) {
	py, err := pysetup.VenvPython()
	if err != nil {
		return nil, err
	}
	benchDir, err := pysetup.BenchDir()
	if err != nil {
		return nil, err
	}
	benchPy := filepath.Join(benchDir, "bench.py")
	cmd := exec.CommandContext(ctx, py, benchPy, "--model", modelPath, "--inputs", inputsPath, "--warmup", "10", "--iters", "100")
	return cmd.Output()
}

func defaultWorkDeps() workDeps {
	return workDeps{
		httpClient:   &http.Client{Timeout: 60 * time.Second},
		sleep:        time.Sleep,
		pollInterval: 30 * time.Second,
		jitter:       5 * time.Second,
		cacheDir:     defaultCacheDir(),
		pidPath:      defaultPIDPath(),
		runBench:     defaultBenchRunner,
		removeVenv:   pysetup.RemoveVenv,
	}
}

func runWork(args []string, stdout, stderr io.Writer, deps workDeps) (int, error) {
	flags := flag.NewFlagSet("work", flag.ContinueOnError)
	flags.SetOutput(stderr)
	if err := flags.Parse(args); err != nil {
		return 2, &usageError{msg: err.Error()}
	}
	if flags.NArg() != 0 {
		return 2, &usageError{msg: fmt.Sprintf("unexpected arguments: %v", flags.Args())}
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	return runWorkLoop(ctx, stdout, stderr, deps), nil
}

// lockWork keeps to one work loop per pairing: the lock sits beside the config.
func lockWork() (release func(), err error) {
	config, err := configPath()
	if err != nil {
		return nil, err
	}
	return tryLock(filepath.Join(filepath.Dir(config), "work.lock"))
}

func writePIDFile(path string) error {
	if path == "" {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, []byte(strconv.Itoa(os.Getpid())+"\n"), 0o644)
}

func jitteredDuration(base, maxJitter time.Duration) time.Duration {
	if maxJitter <= 0 {
		return base
	}
	delta := time.Duration(rand.Int63n(int64(maxJitter)*2+1)) - maxJitter
	d := base + delta
	if d < 0 {
		return 0
	}
	return d
}

func runWorkLoop(ctx context.Context, stdout, stderr io.Writer, deps workDeps) int {
	cfg, err := loadConfig()
	if err != nil {
		fmt.Fprintln(stderr, "run 'pair' first")
		return 1
	}

	// The server takes a poll during a benchmark to mean the work was lost, so
	// two loops for one device take each other's candidates.
	release, err := lockWork()
	if errors.Is(err, errLockHeld) {
		fmt.Fprintln(stderr, "edgemason-agent work is already running for this device")
		return 1
	}
	if err != nil {
		fmt.Fprintf(stderr, "warning: could not check for another running copy: %v\n", err)
	} else {
		defer release()
	}

	if err := writePIDFile(deps.pidPath); err != nil {
		fmt.Fprintf(stderr, "warning: could not write pid file %s: %v\n", deps.pidPath, err)
	} else if deps.pidPath != "" {
		defer os.Remove(deps.pidPath)
	}

	serverURL := strings.TrimRight(cfg.ServerURL, "/")
	backoff := 5 * time.Second
	var cachedJobID int64
	steps := 0

	for {
		if ctx.Err() != nil {
			return 0
		}
		if deps.maxSteps > 0 && steps >= deps.maxSteps {
			return 0
		}
		steps++

		workURL := fmt.Sprintf("%s/api/v1/devices/%d/work", serverURL, cfg.DeviceID)
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, workURL, nil)
		if err != nil {
			fmt.Fprintf(stderr, "work poll error: %v\n", err)
			return 1
		}
		req.Header.Set("Authorization", "Bearer "+cfg.DeviceToken)
		req.Header.Set(doctor.VersionHeader, doctor.AgentVersion)

		resp, err := deps.httpClient.Do(req)
		if err != nil {
			if ctx.Err() != nil {
				return 0
			}
			fmt.Fprintf(stderr, "work poll transient error: %v; retrying in %s\n", err, backoff)
			deps.sleep(backoff)
			backoff = min(backoff*2, 60*time.Second)
			continue
		}
		body, _ := io.ReadAll(resp.Body)
		resp.Body.Close()

		if resp.StatusCode == http.StatusUnauthorized {
			_ = deleteConfig()
			if deps.removeVenv != nil {
				_ = deps.removeVenv()
			}
			fmt.Fprintln(stderr, "device revoked, re-run pair")
			return 1
		}

		if resp.StatusCode == http.StatusNoContent {
			backoff = 5 * time.Second
			deps.sleep(jitteredDuration(deps.pollInterval, deps.jitter))
			continue
		}

		if resp.StatusCode == http.StatusTooManyRequests {
			wait := max(backoff, retryAfter(resp))
			fmt.Fprintf(stderr, "work poll rate limited; retrying in %s\n", wait)
			deps.sleep(wait)
			backoff = min(backoff*2, 60*time.Second)
			continue
		}

		if resp.StatusCode >= 500 || resp.StatusCode != http.StatusOK {
			fmt.Fprintf(stderr, "work poll returned %d; retrying in %s\n", resp.StatusCode, backoff)
			deps.sleep(backoff)
			backoff = min(backoff*2, 60*time.Second)
			continue
		}

		backoff = 5 * time.Second
		var work workAssignment
		if err := json.Unmarshal(body, &work); err != nil {
			fmt.Fprintf(stderr, "invalid work payload: %v\n", err)
			deps.sleep(deps.pollInterval)
			continue
		}

		if cachedJobID != 0 && cachedJobID != work.JobID {
			_ = os.RemoveAll(deps.cacheDir)
		}
		cachedJobID = work.JobID

		payload := executeWorkItem(ctx, serverURL, cfg.DeviceToken, work, deps)
		if err := postMeasurementWithRetry(ctx, serverURL, cfg.DeviceToken, work, payload, deps); err != nil {
			fmt.Fprintf(stderr, "measurement upload failed after retries: %v\n", err)
		} else {
			fmt.Fprintf(stdout, "Measured job %d candidate %d (%s): %s\n", work.JobID, work.CandidateID, work.Recipe, payload.Status)
		}
	}
}

func executeWorkItem(
	ctx context.Context,
	serverURL, token string,
	work workAssignment,
	deps workDeps,
) measurementPayload {
	jobDir := filepath.Join(deps.cacheDir, strconv.FormatInt(work.JobID, 10))
	if err := os.MkdirAll(jobDir, 0o755); err != nil {
		return measurementPayload{Status: "failed", FailureReason: classifyDiskErr(err), Detail: err.Error()}
	}

	inputsPath := filepath.Join(jobDir, "inputs.npy")
	if _, err := os.Stat(inputsPath); os.IsNotExist(err) {
		if err := downloadWithRetry(ctx, deps, resolveURL(serverURL, work.InputsURL), token, inputsPath); err != nil {
			return measurementPayload{Status: "failed", FailureReason: classifyDownloadErr(err), Detail: err.Error()}
		}
	}

	modelPath := filepath.Join(jobDir, work.Recipe+".onnx")
	defer os.Remove(modelPath)
	if err := downloadWithRetry(ctx, deps, resolveURL(serverURL, work.ArtifactURL), token, modelPath); err != nil {
		return measurementPayload{Status: "failed", FailureReason: classifyDownloadErr(err), Detail: err.Error()}
	}

	timeout := time.Duration(work.TimeoutS) * time.Second
	if timeout <= 0 {
		timeout = 600 * time.Second
	}
	benchCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	outBytes, err := deps.runBench(benchCtx, modelPath, inputsPath)
	if err != nil {
		if errors.Is(benchCtx.Err(), context.DeadlineExceeded) {
			return measurementPayload{Status: "failed", FailureReason: "benchmark_timeout", Detail: "benchmark timed out"}
		}
		detail := string(outBytes)
		var parsed benchOutput
		if json.Unmarshal(outBytes, &parsed) == nil && parsed.Detail != "" {
			detail = parsed.Detail
		} else if exitErr, ok := err.(*exec.ExitError); ok && len(exitErr.Stderr) > 0 {
			detail = strings.TrimSpace(string(exitErr.Stderr))
		} else if detail == "" {
			detail = err.Error()
		}
		return measurementPayload{Status: "failed", FailureReason: "bench_crash", Detail: detail}
	}

	var parsed benchOutput
	if err := json.Unmarshal(bytes.TrimSpace(outBytes), &parsed); err != nil {
		return measurementPayload{Status: "failed", FailureReason: "bench_crash", Detail: err.Error()}
	}
	if parsed.Error != "" {
		return measurementPayload{Status: "failed", FailureReason: "bench_crash", Detail: parsed.Detail}
	}

	return measurementPayload{
		Status:        "completed",
		P50MS:         &parsed.P50MS,
		P95MS:         &parsed.P95MS,
		PeakMemoryMB:  &parsed.PeakMemoryMB,
		BenchmarkRuns: &parsed.BenchmarkRuns,
		WarmupRuns:    &parsed.WarmupRuns,
		AgentVersion:  doctor.AgentVersion,
		BenchVersion:  parsed.BenchVersion,
	}
}

func resolveURL(base, pathOrURL string) string {
	if strings.HasPrefix(pathOrURL, "http://") || strings.HasPrefix(pathOrURL, "https://") {
		return pathOrURL
	}
	return strings.TrimRight(base, "/") + "/" + strings.TrimLeft(pathOrURL, "/")
}

const downloadTries = 3

// downloadStatus is a download the server answered with something but success.
type downloadStatus int

func (s downloadStatus) Error() string { return fmt.Sprintf("HTTP %d", int(s)) }

// downloadWithRetry tries again after trouble that may pass, because the server
// takes a reported failure as final.
func downloadWithRetry(ctx context.Context, deps workDeps, url, token, dest string) error {
	err := downloadFile(ctx, deps.httpClient, url, token, dest)
	for wait, tries := 2*time.Second, 1; tries < downloadTries && ctx.Err() == nil && mayPass(err); wait, tries = 2*wait, tries+1 {
		deps.sleep(wait)
		err = downloadFile(ctx, deps.httpClient, url, token, dest)
	}
	return err
}

// mayPass is true for network trouble and a busy or failing server, not for a
// refusal or for a problem with this computer's disk.
func mayPass(err error) bool {
	var status downloadStatus
	var disk *os.PathError
	var rename *os.LinkError
	switch {
	case err == nil, errors.As(err, &disk), errors.As(err, &rename):
		return false
	case errors.As(err, &status):
		return status >= 500 || status == http.StatusTooManyRequests
	}
	return true
}

func downloadFile(ctx context.Context, client *http.Client, url, token, dest string) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return downloadStatus(resp.StatusCode)
	}
	tmp := dest + ".tmp"
	f, err := os.Create(tmp)
	if err != nil {
		return err
	}
	_, copyErr := io.Copy(f, resp.Body)
	closeErr := f.Close()
	if copyErr != nil {
		os.Remove(tmp)
		return copyErr
	}
	if closeErr != nil {
		os.Remove(tmp)
		return closeErr
	}
	return os.Rename(tmp, dest)
}

func classifyDiskErr(err error) string {
	if errors.Is(err, syscall.ENOSPC) {
		return "disk_full"
	}
	return "artifact_download_failed"
}

func classifyDownloadErr(err error) string {
	if errors.Is(err, syscall.ENOSPC) {
		return "disk_full"
	}
	return "artifact_download_failed"
}

func postMeasurementWithRetry(
	ctx context.Context,
	serverURL, token string,
	work workAssignment,
	payload measurementPayload,
	deps workDeps,
) error {
	body, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	url := fmt.Sprintf("%s/api/v1/jobs/%d/candidates/%d/measurement", serverURL, work.JobID, work.CandidateID)

	var lastErr error
	backoff := 1 * time.Second
	for attempt := 0; attempt < 3; attempt++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
		if err != nil {
			return err
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer "+token)

		resp, err := deps.httpClient.Do(req)
		if err == nil {
			respBody, _ := io.ReadAll(resp.Body)
			resp.Body.Close()
			if resp.StatusCode >= 200 && resp.StatusCode < 300 {
				return nil
			}
			if resp.StatusCode == http.StatusTooManyRequests {
				wait := retryAfter(resp)
				if wait <= 0 {
					wait = 5 * time.Second
				}
				lastErr = fmt.Errorf("server returned 429")
				if attempt < 2 {
					deps.sleep(wait)
					backoff *= 2
				}
				continue
			}
			if resp.StatusCode >= 400 && resp.StatusCode < 500 {
				return fmt.Errorf("server rejected measurement (%d): %s", resp.StatusCode, strings.TrimSpace(string(respBody)))
			}
			lastErr = fmt.Errorf("server returned %d", resp.StatusCode)
		} else {
			lastErr = err
		}

		if attempt < 2 {
			deps.sleep(backoff)
			backoff *= 2
		}
	}
	return lastErr
}
