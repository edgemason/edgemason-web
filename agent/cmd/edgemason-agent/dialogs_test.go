package main

import (
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// fakeProgram puts a shell script on PATH. It records its arguments, one per
// line, and returns a function that reads them.
func fakeProgram(t *testing.T, dir, name, body string) func() string {
	t.Helper()
	log := filepath.Join(t.TempDir(), "args")
	script := "#!/bin/sh\nprintf '%s\\n' \"$@\" >>'" + log + "'\n" + body + "\n"
	if err := os.WriteFile(filepath.Join(dir, name), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	return func() string {
		data, _ := os.ReadFile(log)
		return string(data)
	}
}

func linuxWindows(t *testing.T) string {
	t.Helper()
	if runtime.GOOS != "linux" {
		t.Skip("G12 is about Linux")
	}
	dir := t.TempDir()
	t.Setenv("PATH", dir)
	return dir
}

// The library remembers the program it found, so only this test uses it.
func TestLinuxUsesZenityWhenItIsThere(t *testing.T) {
	dir := linuxWindows(t)
	args := fakeProgram(t, dir, "zenity", `case "$*" in
*--file-selection*) echo "/home/a b/my model.onnx" ;;
*--question*) exit 0 ;;
esac`)
	kdialog := fakeProgram(t, dir, "kdialog", "exit 1")
	d := newDialogs("linux")

	path, err := d.chooseFile("Test 42: choose the model", modelFile)
	if err != nil || path != "/home/a b/my model.onnx" {
		t.Fatalf("chooseFile = %q, %v", path, err)
	}
	if !d.confirm("EdgeMason", "Is this you?") {
		t.Fatal("confirm = false")
	}
	for _, part := range []string{"Test 42: choose the model", "--default-cancel", "Is this you?"} {
		if !strings.Contains(args(), part) {
			t.Errorf("zenity arguments lack %q:\n%s", part, args())
		}
	}
	if kdialog() != "" {
		t.Errorf("kdialog was used: %s", kdialog())
	}
}

func TestLinuxFallsBackToKdialog(t *testing.T) {
	dir := linuxWindows(t)
	args := fakeProgram(t, dir, "kdialog", `case "$*" in
*--getopenfilename*) echo "/home/a b/my images.zip" ;;
*--radiolist*) echo yes ;;
esac`)
	d := newDialogs("linux")

	path, err := d.chooseFile("Test 42: choose the dataset", datasetFile)
	if err != nil || path != "/home/a b/my images.zip" {
		t.Fatalf("chooseFile = %q, %v", path, err)
	}
	if !d.confirm("EdgeMason", "Is this you?") {
		t.Fatal("confirm = false")
	}
	d.show("EdgeMason", "Hello there")
	for _, part := range []string{"Test 42: choose the dataset", "(*.zip)", "--msgbox\nHello there\n"} {
		if !strings.Contains(args(), part) {
			t.Errorf("kdialog arguments lack %q:\n%s", part, args())
		}
	}
	// No is the choice already selected.
	if !strings.Contains(args(), "no\nNo\non\nyes\nYes\noff\n") {
		t.Errorf("No is not the default:\n%s", args())
	}
}

func TestKdialogCancelAndNo(t *testing.T) {
	for name, body := range map[string]string{
		"closed":          "exit 1",
		"No":              "echo no",
		"yes but failing": "echo yes; exit 1",
		"silent":          "exit 0",
	} {
		dir := linuxWindows(t)
		fakeProgram(t, dir, "kdialog", body)
		d := newDialogs("linux")
		if d.confirm("EdgeMason", "Is this you?") {
			t.Errorf("%s: confirm = true", name)
		}
		if name == "closed" {
			if _, err := d.chooseFile("t", modelFile); !errors.Is(err, errDialogCanceled) {
				t.Errorf("chooseFile = %v", err)
			}
		}
	}
}

func TestLinuxWithNoWindowProgramSaysWhatToInstall(t *testing.T) {
	linuxWindows(t)
	d := newDialogs("linux")

	_, err := d.chooseFile("t", modelFile)
	if err == nil || errors.Is(err, errDialogCanceled) ||
		!strings.Contains(err.Error(), "zenity") || !strings.Contains(err.Error(), "kdialog") {
		t.Fatalf("chooseFile = %v", err)
	}
	if d.confirm("EdgeMason", "Is this you?") {
		t.Fatal("confirm = true")
	}
	d.show("EdgeMason", "Hello") // nothing to show it with
}
