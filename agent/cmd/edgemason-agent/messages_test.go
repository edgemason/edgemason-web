package main

import (
	"strconv"
	"strings"
	"testing"
	"unicode/utf8"
)

// fits fails unless a window with this text stays on the screen.
func fits(t *testing.T, text string, runes, lines int) {
	t.Helper()
	if n := utf8.RuneCountInString(text); n > runes {
		t.Errorf("%d characters in a window: %.200s", n, text)
	}
	if n := strings.Count(text, "\n") + 1; n > lines {
		t.Errorf("%d lines in a window: %.200s", n, text)
	}
}

// A problem from the pipeline can name thousands of nodes or classes.
func TestALongProblemIsShortenedInItsWindow(t *testing.T) {
	for name, reason := range map[string]string{
		"one long line": "first words " + strings.Repeat("node_é, ", 5000) + "last words",
		"many lines":    "first words" + strings.Repeat("\n  File x.py", 500) + "\nlast words",
	} {
		t.Run(name, func(t *testing.T) {
			s := newScanner(t)
			s.dialogs.files = []string{s.model, s.dataset}
			s.driver.Error = reason

			code, out := s.scan("--approve-account", "alice@example.com", testLink)

			if code != 1 || len(s.dialogs.shown) != 2 {
				t.Fatalf("exit %d, shown %d messages: %.500s", code, len(s.dialogs.shown), out)
			}
			shown := s.dialogs.shown[1]
			fits(t, shown, 1200, 20)
			if !strings.HasPrefix(shown, "this test failed: first words") || !strings.HasSuffix(shown, "last words") {
				t.Errorf("the start or the end is lost: %q", shown)
			}
			if !strings.Contains(out, reason) {
				t.Error("the output lacks the whole message")
			}
		})
	}
}

func TestTheAccountQuestionDoesNotGrowWithEveryApprovedAccount(t *testing.T) {
	s := newScanner(t)
	for i := range 200 {
		s.server.email = "someone" + strconv.Itoa(i) + "@example.com"
		s.scan("--model", s.model, "--dataset", s.dataset, "--approve-account", s.server.email, testLink)
	}
	s.server.email = "alice@example.com"

	s.scan("--model", s.model, "--dataset", s.dataset, testLink)

	if len(s.dialogs.asked) != 1 {
		t.Fatalf("asked %d times", len(s.dialogs.asked))
	}
	question := s.dialogs.asked[0]
	fits(t, question, 1200, 20)
	if !strings.HasPrefix(question, "This test belongs to alice@example.com, not someone0@example.com") ||
		!strings.HasSuffix(question, "Continue only if you know it.") {
		t.Errorf("question = %q", question)
	}
}

// The name of the Pi is in the title of each file window.
func TestALongDeviceNameDoesNotStretchTheWindows(t *testing.T) {
	s := newScanner(t)
	s.server.deviceName = strings.Repeat("pi", 2000)
	s.dialogs.files = []string{s.model}

	s.scan("--approve-account", "alice@example.com", testLink)

	if len(s.dialogs.titles) != 2 {
		t.Fatalf("%d file windows", len(s.dialogs.titles))
	}
	for i, want := range []string{"choose the model (.onnx)", "choose the dataset (ZIP)"} {
		fits(t, s.dialogs.titles[i], 200, 1)
		if !strings.HasSuffix(s.dialogs.titles[i], want) {
			t.Errorf("title = %q", s.dialogs.titles[i])
		}
	}
	fits(t, s.dialogs.shown[0], 1200, 20)
}
