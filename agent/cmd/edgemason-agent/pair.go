package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

type pairDeps struct {
	httpClient *http.Client
	sleep      func(time.Duration)
	now        func() time.Time
	setup      func(ctx context.Context, stdin io.Reader, stderr io.Writer) error
}

func defaultPairDeps() pairDeps {
	return pairDeps{
		httpClient: &http.Client{Timeout: 15 * time.Second},
		sleep:      time.Sleep,
		now:        time.Now,
		setup:      installLocalRuntimeAndService,
	}
}

type deviceCodeResponse struct {
	UserCode        string `json:"user_code"`
	DeviceCode      string `json:"device_code"`
	VerificationURI string `json:"verification_uri"`
	Interval        int    `json:"interval"`
	ExpiresIn       int    `json:"expires_in"`
}

type deviceTokenResponse struct {
	DeviceToken string `json:"device_token"`
	DeviceID    int64  `json:"device_id"`
	TokenType   string `json:"token_type"`
}

type problemResponse struct {
	Error            string `json:"error"`
	ErrorDescription string `json:"error_description"`
}

func retryAfter(resp *http.Response) time.Duration {
	if resp == nil {
		return 0
	}
	raw := strings.TrimSpace(resp.Header.Get("Retry-After"))
	if raw == "" {
		return 0
	}
	var d time.Duration
	if secs, err := strconv.Atoi(raw); err == nil {
		if secs <= 0 {
			return 0
		}
		d = time.Duration(secs) * time.Second
	} else if t, err := http.ParseTime(raw); err == nil {
		d = time.Until(t)
		if d <= 0 {
			return 0
		}
	} else {
		return 0
	}
	if d > time.Hour {
		return time.Hour
	}
	return d
}

func runPair(args []string, stdout, stderr io.Writer, deps pairDeps) (int, error) {
	flags := flag.NewFlagSet("pair", flag.ContinueOnError)
	flags.SetOutput(stderr)
	serverFlag := flags.String("server", "", "EdgeMason server base URL")
	if err := flags.Parse(args); err != nil {
		return 2, &usageError{msg: err.Error()}
	}
	if flags.NArg() != 0 {
		return 2, &usageError{msg: fmt.Sprintf("unexpected arguments: %v", flags.Args())}
	}
	serverURL := strings.TrimRight(strings.TrimSpace(*serverFlag), "/")
	if serverURL == "" {
		return 2, &usageError{msg: "--server is required"}
	}

	var dc deviceCodeResponse
	for attempt := 0; ; attempt++ {
		req, err := http.NewRequest(http.MethodPost, serverURL+"/api/v1/device/code", nil)
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1, nil
		}
		resp, err := deps.httpClient.Do(req)
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1, nil
		}
		body, err := io.ReadAll(resp.Body)
		resp.Body.Close()
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1, nil
		}
		if resp.StatusCode == http.StatusTooManyRequests {
			if attempt >= 3 {
				fmt.Fprintln(stderr, "pair failed: rate limited by server; too many retries")
				return 1, nil
			}
			wait := retryAfter(resp)
			if wait <= 0 {
				wait = 60 * time.Second
			}
			fmt.Fprintf(stderr, "rate limited by server, retrying in %ds\n", int(wait.Seconds()))
			deps.sleep(wait)
			continue
		}
		if resp.StatusCode != http.StatusOK {
			fmt.Fprintf(stderr, "pair failed: server returned %d: %s\n", resp.StatusCode, strings.TrimSpace(string(body)))
			return 1, nil
		}
		if err := json.Unmarshal(body, &dc); err != nil {
			fmt.Fprintf(stderr, "ERR_INTERNAL: invalid device/code response: %v\n", err)
			return 2, nil
		}
		break
	}

	fmt.Fprintf(stderr, "Visit %s\nEnter code: %s\n", dc.VerificationURI, dc.UserCode)

	interval := time.Duration(dc.Interval) * time.Second
	if interval <= 0 {
		interval = 5 * time.Second
	}
	ttl := time.Duration(dc.ExpiresIn) * time.Second
	if ttl <= 0 {
		ttl = 600 * time.Second
	}
	deadline := deps.now().Add(ttl)
	nextWait := interval

	for {
		if deps.now().After(deadline) {
			fmt.Fprintln(stderr, "pairing code expired")
			return 1, nil
		}
		deps.sleep(nextWait)
		nextWait = interval
		if deps.now().After(deadline) {
			fmt.Fprintln(stderr, "pairing code expired")
			return 1, nil
		}

		payload, _ := json.Marshal(map[string]string{"device_code": dc.DeviceCode})
		tReq, err := http.NewRequest(http.MethodPost, serverURL+"/api/v1/device/token", bytes.NewReader(payload))
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1, nil
		}
		tReq.Header.Set("Content-Type", "application/json")
		tResp, err := deps.httpClient.Do(tReq)
		if err != nil {
			fmt.Fprintf(stderr, "transient error, retrying: %v\n", err)
			continue
		}
		tBody, err := io.ReadAll(tResp.Body)
		tResp.Body.Close()
		if err != nil {
			fmt.Fprintf(stderr, "transient error reading response, retrying: %v\n", err)
			continue
		}

		if tResp.StatusCode == http.StatusOK {
			var tok deviceTokenResponse
			if err := json.Unmarshal(tBody, &tok); err != nil {
				fmt.Fprintf(stderr, "ERR_INTERNAL: invalid device/token response: %v\n", err)
				return 2, nil
			}
			cfg := agentConfig{
				ServerURL:   serverURL,
				DeviceToken: tok.DeviceToken,
				DeviceID:    tok.DeviceID,
			}
			if err := saveConfig(cfg); err != nil {
				fmt.Fprintf(stderr, "ERR_INTERNAL: failed to save config: %v\n", err)
				return 2, nil
			}
			if deps.setup != nil {
				setupCtx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
				err := deps.setup(setupCtx, os.Stdin, stderr)
				cancel()
				if err != nil {
					fmt.Fprintf(stdout, "Paired as device %d.\nLocal install failed — run 'edgemason-agent setup' to retry.\n", tok.DeviceID)
					return 0, nil
				}
			}
			fmt.Fprintf(stdout, "Paired as device %d.\n", tok.DeviceID)
			return 0, nil
		}

		var prob problemResponse
		_ = json.Unmarshal(tBody, &prob)
		if tResp.StatusCode == http.StatusTooManyRequests && prob.Error == "" {
			prob.Error = "slow_down"
		}
		switch prob.Error {
		case "authorization_pending":
			continue
		case "slow_down":
			interval *= 2
			nextWait = interval
			if ra := retryAfter(tResp); ra > nextWait {
				nextWait = ra
			}
			continue
		case "expired_token":
			fmt.Fprintln(stderr, "pairing code expired")
			return 1, nil
		default:
			if prob.ErrorDescription != "" {
				fmt.Fprintf(stderr, "pairing failed: %s\n", prob.ErrorDescription)
			} else {
				fmt.Fprintf(stderr, "pairing failed: server returned %d\n", tResp.StatusCode)
			}
			return 1, nil
		}
	}
}

func runReport(args []string, src doctor.Source, stderr io.Writer, deps pairDeps) (int, error) {
	flags := flag.NewFlagSet("report", flag.ContinueOnError)
	flags.SetOutput(stderr)
	serverFlag := flags.String("server", "", "EdgeMason server base URL (overrides saved config)")
	if err := flags.Parse(args); err != nil {
		return 2, &usageError{msg: err.Error()}
	}
	if flags.NArg() != 0 {
		return 2, &usageError{msg: fmt.Sprintf("unexpected arguments: %v", flags.Args())}
	}
	if src == nil {
		panic("no source configured")
	}

	cfg, err := loadConfig()
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			fmt.Fprintln(stderr, "run 'pair' first")
			return 1, nil
		}
		fmt.Fprintf(stderr, "run 'pair' first (%v)\n", err)
		return 1, nil
	}

	serverURL := strings.TrimRight(strings.TrimSpace(*serverFlag), "/")
	if serverURL == "" {
		serverURL = strings.TrimRight(cfg.ServerURL, "/")
	}
	if serverURL == "" {
		return 2, &usageError{msg: "--server is required"}
	}

	reportBytes, _, err := doctor.Run(src)
	if err != nil {
		fmt.Fprintf(stderr, "ERR_INTERNAL: failed to generate report: %v\n", err)
		return 2, nil
	}

	url := fmt.Sprintf("%s/api/v1/devices/%d/reports", serverURL, cfg.DeviceID)
	req, err := http.NewRequest(http.MethodPost, url, bytes.NewReader(reportBytes))
	if err != nil {
		fmt.Fprintf(stderr, "report upload failed: %v\n", err)
		return 1, nil
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+cfg.DeviceToken)

	resp, err := deps.httpClient.Do(req)
	if err != nil {
		fmt.Fprintf(stderr, "report upload failed: %v\n", err)
		return 1, nil
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()

	if resp.StatusCode == http.StatusUnauthorized {
		_ = deleteConfig()
		fmt.Fprintln(stderr, "device revoked, re-run pair")
		return 1, nil
	}
	if resp.StatusCode >= 200 && resp.StatusCode < 300 {
		return 0, nil
	}
	fmt.Fprintf(stderr, "report upload failed: server returned %d: %s\n", resp.StatusCode, strings.TrimSpace(string(body)))
	return 1, nil
}
