package main

import (
	"encoding/json"
	"errors"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"unicode"

	"github.com/MayankDew08/edgemason-web/agent/internal/agentfile"
)

// The server that prepares tests with this computer. It has its own file, apart
// from the Pi's config.json. Links never carry it.
type scanConfig struct {
	ServerURL string `json:"server_url"`
}

func scanConfigPath(goos string) (string, error) {
	// A program started by a link on macOS does not get the shell's variables,
	// so they must not decide where the file is.
	base := ""
	if goos != "darwin" {
		base = os.Getenv("XDG_CONFIG_HOME")
	}
	if base == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		base = filepath.Join(home, ".config")
	}
	return filepath.Join(base, "edgemason", "scan.json"), nil
}

// parseServerURL checks a server address and drops its trailing slash.
func parseServerURL(raw string) (string, error) {
	u, err := url.Parse(raw)
	switch {
	case strings.ContainsFunc(raw, unicode.IsSpace), err != nil,
		u.Scheme != "http" && u.Scheme != "https", u.Host == "", u.User != nil,
		u.RawQuery != "", u.ForceQuery, strings.Contains(raw, "#"):
		return "", errors.New("--server must be an address such as https://example.com")
	}
	return strings.TrimRight(raw, "/"), nil
}

func saveScanServer(goos, server string) error {
	path, err := scanConfigPath(goos)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	data, err := json.MarshalIndent(scanConfig{ServerURL: server}, "", "  ")
	if err != nil {
		return err
	}
	return agentfile.WriteAtomically(path, append(data, '\n'), 0o600)
}

// loadScanServer returns the address setup-scan saved.
func loadScanServer(goos string) (string, error) {
	path, err := scanConfigPath(goos)
	if err != nil {
		return "", err
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	var cfg scanConfig
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return "", err
	}
	return parseServerURL(cfg.ServerURL)
}
