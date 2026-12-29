// Package linkreg makes edgemason-agent:// links start the agent, for the
// current user only.
package linkreg

import (
	"context"
	"encoding/base64"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
)

const scheme = "edgemason-agent"

// Register makes opening a link run "<exe> scan <link>".
func Register(ctx context.Context, goos, exe string, run pysetup.CmdRunner) error {
	switch goos {
	case "windows":
		return registerWindows(ctx, exe, run)
	case "darwin":
		return registerMacOS(ctx, exe, run)
	default:
		return registerLinux(ctx, exe, run)
	}
}

// The path is quoted, so spaces and shell characters in it are safe: Windows
// starts the program itself, and no Windows path contains a quote.
func registerWindows(ctx context.Context, exe string, run pysetup.CmdRunner) error {
	key := `HKCU\Software\Classes\` + scheme
	for _, args := range [][]string{
		{"add", key, "/ve", "/d", "URL:EdgeMason", "/f"},
		{"add", key, "/v", "URL Protocol", "/d", "", "/f"},
		{"add", key + `\shell\open\command`, "/ve", "/d", `"` + exe + `" scan "%1"`, "/f"},
	} {
		if err := run(ctx, nil, "reg", args...); err != nil {
			return err
		}
	}
	return nil
}

func registerLinux(ctx context.Context, exe string, run pysetup.CmdRunner) error {
	data := os.Getenv("XDG_DATA_HOME")
	if data == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return err
		}
		data = filepath.Join(home, ".local", "share")
	}
	dir := filepath.Join(data, "applications")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	// Each entry is "<command> scan <link>" for one way of reading the line.
	name, kdeName := scheme+".desktop", scheme+"-kde.desktop"
	// Only the general entry claims the link type, so that no other desktop can
	// pick KDE's.
	for file, command := range map[string]string{name: execLine(exe), kdeName: quotedExecLine(exe)} {
		entry := "[Desktop Entry]\n" +
			"Type=Application\n" +
			"Name=EdgeMason\n" +
			"Exec=" + command + "\n" +
			"Terminal=false\n" +
			"NoDisplay=true\n"
		if file == name {
			entry += "MimeType=x-scheme-handler/" + scheme + ";\n"
		}
		if err := os.WriteFile(filepath.Join(dir, file), []byte(entry), 0o644); err != nil {
			return err
		}
	}
	config := os.Getenv("XDG_CONFIG_HOME")
	if config == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return err
		}
		config = filepath.Join(home, ".config")
	}
	// xdg-mime sets nothing, and reports no error, when this folder is missing.
	if err := os.MkdirAll(config, 0o755); err != nil {
		return err
	}
	if err := run(ctx, nil, "xdg-mime", "default", name, "x-scheme-handler/"+scheme); err != nil {
		return err
	}
	// KDE reads this list before the general one, whenever setup ran.
	if err := setDefault(filepath.Join(config, "kde-mimeapps.list"), "x-scheme-handler/"+scheme, kdeName); err != nil {
		return err
	}
	// Refreshes a cache that not every desktop has, so a failure is harmless.
	_ = run(ctx, nil, "update-desktop-database", dir)
	return nil
}

// setDefault names the application for one type in a mimeapps.list file, and
// leaves the rest of the file as it is.
func setDefault(path, mimeType, entry string) error {
	const header = "[Default Applications]"
	data, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	var lines []string
	if text := strings.TrimSuffix(string(data), "\n"); text != "" {
		lines = strings.Split(text, "\n")
	}
	var out []string
	added, inSection := false, false
	for _, line := range lines {
		if strings.HasPrefix(line, "[") {
			inSection = strings.TrimSpace(line) == header
		}
		if key, _, found := strings.Cut(line, "="); inSection && found && strings.TrimSpace(key) == mimeType {
			continue
		}
		out = append(out, line)
		if inSection && !added && strings.TrimSpace(line) == header {
			out = append(out, mimeType+"="+entry)
			added = true
		}
	}
	if !added {
		out = append(out, header, mimeType+"="+entry)
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, []byte(strings.Join(out, "\n")+"\n"), 0o644)
}

// Characters that stop a path from being written as it is in an Exec line.
const special = " \t\n\"'\\><~|&;$*?#()`%="

// execLine is the Exec value for gio, the desktops and xdg-open.
//
// They read it differently. gio and the desktops follow the Desktop Entry
// specification and need a path with a space to be quoted. xdg-open without a
// desktop takes the first word as the program and does not unquote. So such a
// path is not written at all: sh gets a script in base64, in one word with no
// space, quote or backslash, which both read the same way. eval joins the
// decoded words with single spaces again, and the script quotes the path, "$0"
// (scan) and "$1" (the link), so nothing in them is split or run.
func execLine(exe string) string {
	if !strings.ContainsAny(exe, special) {
		return exe + " scan %u"
	}
	encode := base64.StdEncoding.EncodeToString
	script := `exec "$(echo ` + encode([]byte(exe)) + `|base64 -d)" "$0" "$1"`
	return "sh -c eval${IFS}$(echo${IFS}" + encode([]byte(script)) + "|base64${IFS}-d) scan %u"
}

// quotedExecLine is the Exec value for KDE, which runs a line with "$" in it
// through a second shell and so would break execLine's script. It reads quotes
// properly.
func quotedExecLine(exe string) string {
	if !strings.ContainsAny(exe, special) {
		return exe + " scan %u"
	}
	return quotedArg(exe) + " scan %u"
}

// quotedArg quotes a path as the Desktop Entry specification asks.
func quotedArg(path string) string {
	path = strings.ReplaceAll(path, "%", "%%")
	quoted := strings.NewReplacer(`\`, `\\`, `"`, `\"`, "`", "\\`", `$`, `\$`).Replace(path)
	// The file format then reads backslashes once more.
	return `"` + strings.ReplaceAll(quoted, `\`, `\\`) + `"`
}

const lsregister = "/System/Library/Frameworks/CoreServices.framework/Frameworks/" +
	"LaunchServices.framework/Support/lsregister"

// registerMacOS makes a small AppleScript app. macOS delivers a link as an event
// to an app, never as an argument to a plain program. The path and the link each
// reach the shell quoted, so spaces and shell characters in them are safe.
func registerMacOS(ctx context.Context, exe string, run pysetup.CmdRunner) error {
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	app := filepath.Join(home, "Applications", "EdgeMason.app")
	if err := os.MkdirAll(filepath.Dir(app), 0o755); err != nil {
		return err
	}
	if err := os.RemoveAll(app); err != nil {
		return err
	}
	literal := `"` + strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(exe) + `"`
	// "quoted form of" keeps the whole link inside one argument of the shell.
	err = run(ctx, nil, "osacompile", "-o", app,
		"-e", "on open location theURL",
		"-e", "do shell script quoted form of "+literal+` & " scan " & quoted form of theURL & " > /dev/null 2>&1 &"`,
		"-e", "end open location")
	if err != nil {
		return err
	}

	plist := filepath.Join(app, "Contents", "Info.plist")
	edit := func(command string) error {
		return run(ctx, nil, "/usr/libexec/PlistBuddy", "-c", command, plist)
	}
	id := "CFBundleIdentifier string com.edgemason.agent"
	if edit("Add :"+id) != nil {
		if err := edit("Set :CFBundleIdentifier com.edgemason.agent"); err != nil {
			return err
		}
	}
	for _, command := range []string{
		"Add :LSUIElement bool true",
		"Add :CFBundleURLTypes array",
		"Add :CFBundleURLTypes:0 dict",
		"Add :CFBundleURLTypes:0:CFBundleURLName string EdgeMason",
		"Add :CFBundleURLTypes:0:CFBundleURLSchemes array",
		"Add :CFBundleURLTypes:0:CFBundleURLSchemes:0 string " + scheme,
	} {
		if err := edit(command); err != nil {
			return err
		}
	}
	// Editing Info.plist breaks the signature osacompile made.
	if err := run(ctx, nil, "codesign", "--force", "--sign", "-", app); err != nil {
		return err
	}
	return run(ctx, nil, lsregister, "-f", app)
}
