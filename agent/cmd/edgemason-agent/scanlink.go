package main

import (
	"errors"
	"regexp"
	"strconv"
)

type scanLink struct {
	jobID int64
	token string
}

const scanTokenForm = `st_[A-Za-z0-9_-]{1,100}`

var scanTokenPattern = regexp.MustCompile(`\A` + scanTokenForm + `\z`)

// The whole link must match: nothing may be added, so that a link can never
// name a server or carry anything into a command. Windows adds the "/".
var scanLinkPattern = regexp.MustCompile(`\Aedgemason-agent://scan/?\?job=([0-9]+)&token=(` + scanTokenForm + `)\z`)

func parseScanLink(raw string) (scanLink, error) {
	bad := errors.New("this is not an EdgeMason link; press Start again on the job page")
	m := scanLinkPattern.FindStringSubmatch(raw)
	if m == nil {
		return scanLink{}, bad
	}
	id, err := strconv.ParseInt(m[1], 10, 64)
	if err != nil {
		return scanLink{}, bad
	}
	return scanLink{jobID: id, token: m[2]}, nil
}
