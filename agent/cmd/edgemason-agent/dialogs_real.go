package main

import (
	"errors"
	"os"
	"os/exec"
	"slices"
	"strings"

	"github.com/ncruces/zenity"
)

// The programs the zenity library can drive on Linux.
var zenityPrograms = []string{"zenity", "matedialog", "qarma"}

const installWindowProgram = "no program for file windows was found; install zenity" +
	" (for example: sudo apt install zenity) or kdialog"

func onPath(names ...string) bool {
	return slices.ContainsFunc(names, func(name string) bool {
		_, err := exec.LookPath(name)
		return err == nil
	})
}

func newDialogs(goos string) dialogs {
	switch {
	case goos == "windows" || goos == "darwin" || onPath(zenityPrograms...):
		return libraryDialogs{}
	case onPath("kdialog"):
		return kdialogDialogs{}
	}
	return noDialogs{}
}

// fileType is what a file window offers to open.
func fileType(kind fileKind) (name, pattern string) {
	if kind == modelFile {
		return "ONNX model", "*.onnx"
	}
	return "ZIP archive", "*.zip"
}

type libraryDialogs struct{}

func (libraryDialogs) confirm(title, text string) bool {
	return zenity.Question(text, zenity.Title(title), zenity.WarningIcon,
		zenity.OKLabel("Yes"), zenity.CancelLabel("No"), zenity.DefaultCancel()) == nil
}

func (libraryDialogs) chooseFile(title string, kind fileKind) (string, error) {
	name, pattern := fileType(kind)
	path, err := zenity.SelectFile(zenity.Title(title),
		zenity.FileFilter{Name: name, Patterns: []string{pattern}, CaseFold: true})
	if errors.Is(err, zenity.ErrCanceled) {
		return "", errDialogCanceled
	}
	return path, err
}

func (libraryDialogs) show(title, text string) {
	_ = zenity.Info(text, zenity.Title(title))
}

// kdialogDialogs is for desktops such as Kubuntu, which the library can't use.
type kdialogDialogs struct{}

func kdialog(title string, args ...string) (string, error) {
	out, err := exec.Command("kdialog", append([]string{"--title", title}, args...)...).Output()
	return strings.TrimRight(string(out), "\r\n"), err
}

// confirm is a list of two choices, because kdialog's yes/no question has Yes
// as its default. Only the printed "yes" approves.
func (kdialogDialogs) confirm(title, text string) bool {
	out, err := kdialog(title, "--radiolist", text, "no", "No", "on", "yes", "Yes", "off")
	return err == nil && out == "yes"
}

func (kdialogDialogs) chooseFile(title string, kind fileKind) (string, error) {
	name, pattern := fileType(kind)
	home, err := os.UserHomeDir()
	if err != nil {
		home = "."
	}
	path, err := kdialog(title, "--getopenfilename", home, name+" ("+pattern+")")
	var exit *exec.ExitError
	if errors.As(err, &exit) && exit.ExitCode() == 1 || err == nil && path == "" {
		return "", errDialogCanceled
	}
	return path, err
}

func (kdialogDialogs) show(title, text string) {
	_, _ = kdialog(title, "--msgbox", text)
}

// noDialogs is a computer that cannot show a window. Messages also go to stderr.
type noDialogs struct{}

func (noDialogs) confirm(string, string) bool { return false }

func (noDialogs) chooseFile(string, fileKind) (string, error) {
	return "", errors.New(installWindowProgram)
}

func (noDialogs) show(string, string) {}
