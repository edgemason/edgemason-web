// Package linkreg makes edgemason-agent:// links start the agent, for the
// current user only.
package linkreg

import (
	"context"
	"encoding/base64"
	"fmt"
	"os"
	"path/filepath"
	"slices"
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
	command, err := execLine(exe)
	if err != nil {
		return err
	}
	entry := "[Desktop Entry]\n" +
		"Type=Application\n" +
		"Name=EdgeMason\n" +
		"Exec=" + command + "\n" +
		"Terminal=false\n" +
		"NoDisplay=true\n" +
		"MimeType=x-scheme-handler/" + scheme + ";\n"
	name := scheme + ".desktop"
	if err := os.WriteFile(filepath.Join(dir, name), []byte(entry), 0o644); err != nil {
		return err
	}
	if err := run(ctx, nil, "xdg-mime", "default", name, "x-scheme-handler/"+scheme); err != nil {
		return err
	}
	// Refreshes a cache that not every desktop has, so a failure is harmless.
	_ = run(ctx, nil, "update-desktop-database", dir)
	return nil
}

// Characters that stop a path from being written as it is in an Exec line.
const special = " \t\n\"'\\><~|&;$*?#()`%="

// execLine is the Exec value that runs "<exe> scan <link>".
//
// Two programs read it differently. gio and the desktops follow the Desktop
// Entry specification and need a path with a space to be quoted. xdg-open
// without a desktop takes the first word as the program and does not unquote.
// So such a path is not written at all: sh gets it in base64, in a script with
// no space, quote or backslash, which both read as one word.
//
// KDE runs a line with "$" in it through a second shell, which would break the
// script. It reads quotes properly, so it gets the quoted form.
func execLine(exe string) (string, error) {
	switch {
	case !strings.ContainsAny(exe, special):
		return exe + " scan %u", nil
	case slices.Contains(strings.Split(os.Getenv("XDG_CURRENT_DESKTOP"), ":"), "KDE"):
		return quotedArg(exe) + " scan %u", nil
	}
	// The script splits its last line at this character, so it must be in
	// neither the path nor the link.
	for _, separator := range ",^!@+" {
		if !strings.ContainsRune(exe, separator) {
			return "sh -c p=$(echo${IFS}" + base64.StdEncoding.EncodeToString([]byte(exe)) +
				"|base64${IFS}-d);IFS=" + string(separator) + ";set${IFS}-f;" +
				"exec${IFS}$p${IFS}$0${IFS}$1 scan %u", nil
		}
	}
	return "", fmt.Errorf("%s has too many special characters; move the agent to a simpler folder", exe)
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
// to an app, never as an argument to a plain program.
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
