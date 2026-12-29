package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/agentfile"
)

// fileID tells whether a chosen file is still the one the test started with.
type fileID struct {
	Path    string    `json:"path"`
	Size    int64     `json:"size"`
	ModTime time.Time `json:"modified"`
}

func identify(path string) (fileID, error) {
	info, err := os.Stat(path)
	if err != nil {
		return fileID{}, err
	}
	return fileID{Path: path, Size: info.Size(), ModTime: info.ModTime()}, nil
}

func (f fileID) is(path string) bool {
	now, err := identify(path)
	return err == nil && now.Path == f.Path && now.Size == f.Size && now.ModTime.Equal(f.ModTime)
}

// scanState is state.json, from which a later launch carries on.
type scanState struct {
	// The agent that builds this test's models, and finishes it.
	AgentVersion     string          `json:"agent_version,omitempty"`
	Model            fileID          `json:"model"`
	Dataset          fileID          `json:"dataset"`
	BaselineAccuracy *float64        `json:"baseline_accuracy,omitempty"`
	BaselineTop5     *float64        `json:"baseline_accuracy_top5,omitempty"`
	Ranking          json.RawMessage `json:"ranking,omitempty"` // all candidates come from this one
	InputsBuilt      bool            `json:"inputs_built"`
	InputsUploaded   bool            `json:"inputs_uploaded"`
	// By recipe: what the driver reported, and whether the server has it.
	Candidates map[string]savedCandidate `json:"candidates"`

	path string
	mu   sync.Mutex
}

type savedCandidate struct {
	driverMessage
	Uploaded bool `json:"uploaded"`
}

// loadState returns nil if this test has not been started on this computer.
func loadState(dir string) (*scanState, error) {
	path := filepath.Join(dir, "state.json")
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	s := &scanState{path: path}
	if err := json.Unmarshal(data, s); err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	return s, nil
}

// hasResults reports whether anything has been made from the chosen files.
func (s *scanState) hasResults() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.BaselineAccuracy != nil || s.Ranking != nil || len(s.Candidates) > 0 ||
		s.InputsBuilt || s.InputsUploaded
}

// update changes the state and saves it.
func (s *scanState) update(change func()) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	change()
	data, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return err
	}
	return agentfile.WriteAtomically(s.path, data, 0o600)
}

// result is what was built for a recipe and can still be delivered.
func (s *scanState) result(recipe string) (driverMessage, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	saved, ok := s.Candidates[recipe]
	if !ok {
		return driverMessage{}, false
	}
	if saved.Status == "built" {
		if _, err := os.Stat(saved.Path); err != nil {
			return driverMessage{}, false
		}
	}
	return saved.driverMessage, true
}
