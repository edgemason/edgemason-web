package main

import "errors"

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
