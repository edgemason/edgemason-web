package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
)

type agentConfig struct {
	ServerURL   string `json:"server_url"`
	DeviceToken string `json:"device_token"`
	DeviceID    int64  `json:"device_id"`
}

func configPath() (string, error) {
	base := os.Getenv("XDG_CONFIG_HOME")
	if base == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		base = filepath.Join(home, ".config")
	}
	return filepath.Join(base, "edgemason", "config.json"), nil
}

func loadConfig() (agentConfig, error) {
	path, err := configPath()
	if err != nil {
		return agentConfig{}, err
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return agentConfig{}, err
	}
	var cfg agentConfig
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return agentConfig{}, err
	}
	if cfg.DeviceToken == "" || cfg.DeviceID == 0 {
		return agentConfig{}, errors.New("incomplete config")
	}
	return cfg, nil
}

func saveConfig(cfg agentConfig) error {
	path, err := configPath()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	data, err := json.MarshalIndent(cfg, "", "  ")
	if err != nil {
		return err
	}
	data = append(data, '\n')
	return os.WriteFile(path, data, 0o600)
}

func deleteConfig() error {
	path, err := configPath()
	if err != nil {
		return err
	}
	if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}
