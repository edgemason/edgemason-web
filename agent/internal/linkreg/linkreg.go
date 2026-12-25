// Package linkreg makes edgemason-agent:// links start the agent, for the
// current user only.
package linkreg

import (
	"context"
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
	entry := "[Desktop Entry]\n" +
		"Type=Application\n" +
		"Name=EdgeMason\n" +
		"Exec=" + execArg(exe) + " scan %u\n" +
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

// execArg writes a path as one argument of a desktop file's Exec line. A plain
// path stays unquoted, because xdg-open without a desktop does not unquote.
func execArg(path string) string {
	path = strings.ReplaceAll(path, "%", "%%")
	if !strings.ContainsAny(path, " \t\n\"'\\><~|&;$*?#()`") {
		return path
	}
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
