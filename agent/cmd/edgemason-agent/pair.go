package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

type pairDeps struct {
	httpClient *http.Client
	sleep      func(time.Duration)
	now        func() time.Time
}

func defaultPairDeps() pairDeps {
	return pairDeps{
		httpClient: &http.Client{Timeout: 15 * time.Second},
		sleep:      time.Sleep,
		now:        time.Now,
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

func runPair(args []string, stdout, stderr io.Writer, deps pairDeps) int {
	flags := flag.NewFlagSet("pair", flag.ContinueOnError)
	flags.SetOutput(stderr)
	serverFlag := flags.String("server", "", "EdgeMason server base URL")
	if err := flags.Parse(args); err != nil {
		fmt.Fprintf(stderr, "ERR_USAGE: %v\n", err)
		usage(stderr)
		return 2
	}
	if flags.NArg() != 0 {
		fmt.Fprintf(stderr, "ERR_USAGE: unexpected arguments: %v\n", flags.Args())
		usage(stderr)
		return 2
	}
	serverURL := strings.TrimRight(strings.TrimSpace(*serverFlag), "/")
	if serverURL == "" {
		fmt.Fprintln(stderr, "ERR_USAGE: --server is required")
		usage(stderr)
		return 2
	}

	req, err := http.NewRequest(http.MethodPost, serverURL+"/api/v1/device/code", nil)
	if err != nil {
		fmt.Fprintf(stderr, "pair failed: %v\n", err)
		return 1
	}
	resp, err := deps.httpClient.Do(req)
	if err != nil {
		fmt.Fprintf(stderr, "pair failed: %v\n", err)
		return 1
	}
	body, err := io.ReadAll(resp.Body)
	resp.Body.Close()
	if err != nil {
		fmt.Fprintf(stderr, "pair failed: %v\n", err)
		return 1
	}
	if resp.StatusCode != http.StatusOK {
		fmt.Fprintf(stderr, "pair failed: server returned %d: %s\n", resp.StatusCode, strings.TrimSpace(string(body)))
		return 1
	}

	var dc deviceCodeResponse
	if err := json.Unmarshal(body, &dc); err != nil {
		fmt.Fprintf(stderr, "ERR_INTERNAL: invalid device/code response: %v\n", err)
		return 2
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

	for {
		if deps.now().After(deadline) {
			fmt.Fprintln(stderr, "pairing code expired")
			return 1
		}
		deps.sleep(interval)
		if deps.now().After(deadline) {
			fmt.Fprintln(stderr, "pairing code expired")
			return 1
		}

		payload, _ := json.Marshal(map[string]string{"device_code": dc.DeviceCode})
		tReq, err := http.NewRequest(http.MethodPost, serverURL+"/api/v1/device/token", bytes.NewReader(payload))
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1
		}
		tReq.Header.Set("Content-Type", "application/json")
		tResp, err := deps.httpClient.Do(tReq)
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1
		}
		tBody, err := io.ReadAll(tResp.Body)
		tResp.Body.Close()
		if err != nil {
			fmt.Fprintf(stderr, "pair failed: %v\n", err)
			return 1
		}

		if tResp.StatusCode == http.StatusOK {
			var tok deviceTokenResponse
			if err := json.Unmarshal(tBody, &tok); err != nil {
				fmt.Fprintf(stderr, "ERR_INTERNAL: invalid device/token response: %v\n", err)
				return 2
			}
			cfg := agentConfig{
				ServerURL:   serverURL,
				DeviceToken: tok.DeviceToken,
				DeviceID:    tok.DeviceID,
			}
			if err := saveConfig(cfg); err != nil {
				fmt.Fprintf(stderr, "ERR_INTERNAL: failed to save config: %v\n", err)
				return 2
			}
			fmt.Fprintf(stdout, "Paired as device %d.\n", tok.DeviceID)
			return 0
		}

		var prob problemResponse
		_ = json.Unmarshal(tBody, &prob)
		switch prob.Error {
		case "authorization_pending":
			continue
		case "slow_down":
			interval *= 2
			continue
		case "expired_token":
			fmt.Fprintln(stderr, "pairing code expired")
			return 1
		default:
			if prob.ErrorDescription != "" {
				fmt.Fprintf(stderr, "pairing failed: %s\n", prob.ErrorDescription)
			} else {
				fmt.Fprintf(stderr, "pairing failed: server returned %d\n", tResp.StatusCode)
			}
			return 1
		}
	}
}

func runReport(args []string, src doctor.Source, stdout, stderr io.Writer, deps pairDeps) int {
	flags := flag.NewFlagSet("report", flag.ContinueOnError)
	flags.SetOutput(stderr)
	serverFlag := flags.String("server", "", "EdgeMason server base URL (overrides saved config)")
	if err := flags.Parse(args); err != nil {
		fmt.Fprintf(stderr, "ERR_USAGE: %v\n", err)
		usage(stderr)
		return 2
	}
	if flags.NArg() != 0 {
		fmt.Fprintf(stderr, "ERR_USAGE: unexpected arguments: %v\n", flags.Args())
		usage(stderr)
		return 2
	}
	if src == nil {
		panic("no source configured")
	}

	cfg, err := loadConfig()
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			fmt.Fprintln(stderr, "run 'pair' first")
			return 1
		}
		fmt.Fprintf(stderr, "run 'pair' first (%v)\n", err)
		return 1
	}

	serverURL := strings.TrimRight(strings.TrimSpace(*serverFlag), "/")
	if serverURL == "" {
		serverURL = strings.TrimRight(cfg.ServerURL, "/")
	}
	if serverURL == "" {
		fmt.Fprintln(stderr, "ERR_USAGE: --server is required")
		return 2
	}

	reportBytes, _, err := doctor.Run(src)
	if err != nil {
		fmt.Fprintf(stderr, "ERR_INTERNAL: failed to generate report: %v\n", err)
		return 2
	}

	url := fmt.Sprintf("%s/api/v1/devices/%d/reports", serverURL, cfg.DeviceID)
	req, err := http.NewRequest(http.MethodPost, url, bytes.NewReader(reportBytes))
	if err != nil {
		fmt.Fprintf(stderr, "report upload failed: %v\n", err)
		return 1
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+cfg.DeviceToken)

	resp, err := deps.httpClient.Do(req)
	if err != nil {
		fmt.Fprintf(stderr, "report upload failed: %v\n", err)
		return 1
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()

	if resp.StatusCode == http.StatusUnauthorized {
		_ = deleteConfig()
		fmt.Fprintln(stderr, "device revoked, re-run pair")
		return 1
	}
	if resp.StatusCode >= 200 && resp.StatusCode < 300 {
		return 0
	}
	fmt.Fprintf(stderr, "report upload failed: server returned %d: %s\n", resp.StatusCode, strings.TrimSpace(string(body)))
	return 1
}
