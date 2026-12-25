package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"runtime"
	"slices"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/linkreg"
	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
)

// Downloading Python and ONNX Runtime takes a while on a slow connection.
const setupScanTimeout = 15 * time.Minute

type setupScanDeps struct {
	goos string
	exe  func() (string, error)
	run  pysetup.CmdRunner
}

func defaultSetupScanDeps(stdout, stderr io.Writer) setupScanDeps {
	return setupScanDeps{
		goos: runtime.GOOS,
		exe:  os.Executable,
		// The output goes to the user, who would otherwise see nothing for minutes.
		run: func(ctx context.Context, env []string, name string, args ...string) error {
			cmd := exec.CommandContext(ctx, name, args...)
			cmd.Env = append(os.Environ(), env...)
			cmd.Stdout, cmd.Stderr = stdout, stderr
			if err := cmd.Run(); err != nil {
				return fmt.Errorf("%s: %w", name, err)
			}
			return nil
		},
	}
}

// runSetupScan prepares this computer for tests. It needs no admin rights and
// leaves systemd alone.
func runSetupScan(args []string, stdout, stderr io.Writer, deps setupScanDeps) (int, error) {
	flags := flag.NewFlagSet("setup-scan", flag.ContinueOnError)
	flags.SetOutput(stderr)
	raw := flags.String("server", "", "address of the EdgeMason server")
	if err := flags.Parse(args); err != nil {
		return 2, &usageError{msg: err.Error()}
	}
	if flags.NArg() != 0 {
		return 2, &usageError{msg: fmt.Sprintf("unexpected arguments: %v", flags.Args())}
	}
	server, err := parseServerURL(*raw)
	if err != nil {
		return 2, &usageError{msg: err.Error()}
	}

	ctx, cancel := context.WithTimeout(context.Background(), setupScanTimeout)
	defer cancel()
	if err := setUpScan(ctx, server, stdout, deps); err != nil {
		fmt.Fprintf(stderr, "setup-scan failed: %v\n", err)
		return 1, nil
	}
	fmt.Fprintf(stdout, "This computer is ready. Start a test on the website of %s.\n", server)
	return 0, nil
}

func setUpScan(ctx context.Context, server string, stdout io.Writer, deps setupScanDeps) error {
	if err := saveScanServer(deps.goos, server); err != nil {
		return fmt.Errorf("save the server address: %w", err)
	}
	fmt.Fprintln(stdout, "Preparing Python. This can take a few minutes.")
	if err := pysetup.EnsurePipelineEnv(ctx, deps.goos, deps.run); err != nil {
		return err
	}
	exe, err := deps.exe()
	if err != nil {
		return err
	}
	if err := linkreg.Register(ctx, deps.goos, exe, deps.run); err != nil {
		return fmt.Errorf("register the edgemason-agent link: %w", err)
	}
	if deps.goos == "linux" && !hasFileWindowProgram() {
		fmt.Fprintln(stdout, "Warning: no program for file windows was found. Please install zenity"+
			" (for example: sudo apt install zenity) or kdialog before starting a test.")
	}
	return nil
}

func hasFileWindowProgram() bool {
	return slices.ContainsFunc([]string{"zenity", "matedialog", "qarma", "kdialog"}, func(name string) bool {
		_, err := exec.LookPath(name)
		return err == nil
	})
}
