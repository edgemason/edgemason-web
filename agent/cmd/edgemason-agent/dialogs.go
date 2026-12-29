package main

import (
	"errors"
	"strings"
)

type fileKind int

const (
	modelFile fileKind = iota
	datasetFile
)

var errDialogCanceled = errors.New("the window was closed")

// dialogs are the windows the scan command shows.
type dialogs interface {
	// confirm asks a question whose default is No. It is false whenever
	// nothing can be shown.
	confirm(title, text string) bool
	// chooseFile returns errDialogCanceled when the user closes the window.
	chooseFile(title string, kind fileKind) (string, error)
	show(title, text string)
}

// A window that grows past the screen can be neither read nor closed normally.
const (
	maxWindowLines = 20
	maxWindowText  = 1200
	maxWindowTitle = 200
)

// boundedDialogs keeps the text of every window, and the title of a file window,
// that size, whatever a message carries: pipeline errors, server answers, process
// output, names and accounts. The titles of the other windows are fixed.
type boundedDialogs struct{ dialogs }

func (d boundedDialogs) confirm(title, text string) bool {
	return d.dialogs.confirm(title, shorten(text, maxWindowText))
}

func (d boundedDialogs) chooseFile(title string, kind fileKind) (string, error) {
	return d.dialogs.chooseFile(shorten(title, maxWindowTitle), kind)
}

func (d boundedDialogs) show(title, text string) {
	d.dialogs.show(title, shorten(text, maxWindowText))
}

// shorten cuts out the middle of a long text: the start says what happened and
// the end often says what to do.
func shorten(text string, limit int) string {
	if lines := strings.Split(text, "\n"); len(lines) > maxWindowLines {
		half := (maxWindowLines - 1) / 2
		text = strings.Join(lines[:half], "\n") + "\n...\n" + strings.Join(lines[len(lines)-half:], "\n")
	}
	if runes := []rune(text); len(runes) > limit {
		half := (limit - len(" ... ")) / 2
		text = string(runes[:half]) + " ... " + string(runes[len(runes)-half:])
	}
	return text
}
