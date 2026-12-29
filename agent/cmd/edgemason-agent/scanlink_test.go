package main

import "testing"

// G1: a link is checked strictly.
func TestScanLinkIsAccepted(t *testing.T) {
	for _, link := range []string{
		"edgemason-agent://scan?job=42&token=st_AbC-123_xyz",
		// Windows puts "/" after the action when it opens a link.
		"edgemason-agent://scan/?job=42&token=st_AbC-123_xyz",
	} {
		got, err := parseScanLink(link)
		if err != nil || got != (scanLink{42, "st_AbC-123_xyz"}) {
			t.Errorf("parseScanLink(%q) = %+v, %v", link, got, err)
		}
	}
}

func TestBadScanLinksAreRefused(t *testing.T) {
	const good = "edgemason-agent://scan?job=42&token=st_abc"
	for _, link := range []string{
		"",
		"https://scan?job=42&token=st_abc",
		"EDGEMASON-AGENT://scan?job=42&token=st_abc",
		"edgemason-agent://pair?job=42&token=st_abc",
		"edgemason-agent://scan//?job=42&token=st_abc",
		"edgemason-agent://scan?job=42",
		"edgemason-agent://scan?token=st_abc",
		"edgemason-agent://scan?token=st_abc&job=42",
		"edgemason-agent://scan?job=abc&token=st_abc",
		"edgemason-agent://scan?job=-1&token=st_abc",
		"edgemason-agent://scan?job=99999999999999999999&token=st_abc",
		"edgemason-agent://scan?job=42&token=",
		"edgemason-agent://scan?job=42&token=tk_abc",
		"edgemason-agent://scan?job=42&token=st_a%20b",
		good + "&server=https://evil.example",
		"edgemason-agent://scan?server=https://evil.example&job=42&token=st_abc",
		good + " --approve-account a@b.c",
		good + `"`,
		good + "';touch x;'",
		good + "#x",
		good + "\n",
		" " + good,
	} {
		if got, err := parseScanLink(link); err == nil {
			t.Errorf("parseScanLink(%q) = %+v, want an error", link, got)
		}
	}
}
