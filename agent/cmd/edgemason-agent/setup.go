package main

import (
	"bufio"
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/user"
	"strings"
	"time"

	"github.com/MayankDew08/edgemason-web/agent/internal/pysetup"
)

const systemdServicePath = "/etc/systemd/system/edgemason-agent.service"

func buildSystemdUnit(username, homeDir, binPath string) string {
	return fmt.Sprintf(`[Unit]
Description=EdgeMason agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=%s work
Restart=on-failure
RestartSec=5s
User=%s
Environment=HOME=%s

[Install]
WantedBy=multi-user.target
`, binPath, username, homeDir)
}

func resolveServiceIdentity() (username, homeDir, binPath string) {
	username = "root"
	homeDir = "/root"
	if u, err := user.Current(); err == nil {
		username = u.Username
		homeDir = u.HomeDir
	}
	if sudoUser := os.Getenv("SUDO_USER"); sudoUser != "" && os.Geteuid() == 0 {
		if u, err := user.Lookup(sudoUser); err == nil {
			username = u.Username
			homeDir = u.HomeDir
		}
	}
	binPath = homeDir + "/.local/bin/edgemason-agent"
	if exe, err := os.Executable(); err == nil && exe != "" {
		binPath = exe
	}
	return username, homeDir, binPath
}

func runSetup(args []string, stdin io.Reader, stdout, stderr io.Writer) (int, error) {
	flags := flag.NewFlagSet("setup", flag.ContinueOnError)
	flags.SetOutput(stderr)
	if err := flags.Parse(args); err != nil {
		return 2, &usageError{msg: err.Error()}
	}
	if flags.NArg() != 0 {
		return 2, &usageError{msg: fmt.Sprintf("unexpected arguments: %v", flags.Args())}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	if err := installLocalRuntimeAndService(ctx, stdin, stderr); err != nil {
		fmt.Fprintf(stderr, "setup failed: %v\n", err)
		return 1, nil
	}
	fmt.Fprintln(stdout, "EdgeMason local setup complete.")
	return 0, nil
}

func installLocalRuntimeAndService(ctx context.Context, stdin io.Reader, stderr io.Writer) error {
	if err := pysetup.EnsureBenchEnv(ctx, nil); err != nil {
		return err
	}
	return installSystemdService(ctx, stdin, stderr)
}

func installSystemdService(ctx context.Context, stdin io.Reader, stderr io.Writer) error {
	username, homeDir, binPath := resolveServiceIdentity()
	unitContent := buildSystemdUnit(username, homeDir, binPath)

	if os.Geteuid() == 0 {
		if err := os.WriteFile(systemdServicePath, []byte(unitContent), 0o644); err != nil {
			return fmt.Errorf("write %s: %w", systemdServicePath, err)
		}
		if out, err := exec.CommandContext(ctx, "systemctl", "daemon-reload").CombinedOutput(); err != nil {
			return fmt.Errorf("systemctl daemon-reload: %w: %s", err, string(out))
		}
		if out, err := exec.CommandContext(ctx, "systemctl", "enable", "--now", "edgemason-agent.service").CombinedOutput(); err != nil {
			return fmt.Errorf("systemctl enable --now: %w: %s", err, string(out))
		}
		return nil
	}

	fmt.Fprint(stderr, "sudo required to install systemd service. Press Enter to continue or Ctrl-C to skip.")
	reader := bufio.NewReader(stdin)
	if _, err := reader.ReadString('\n'); err != nil {
		fmt.Fprintf(stderr, "\nSkipped systemd install. Manual steps:\n  sudo tee %s <<'EOF'\n%sEOF\n  sudo systemctl daemon-reload && sudo systemctl enable --now edgemason-agent.service\n", systemdServicePath, unitContent)
		return fmt.Errorf("systemd install skipped: %w", err)
	}

	teeCmd := exec.CommandContext(ctx, "sudo", "tee", systemdServicePath)
	teeCmd.Stdin = strings.NewReader(unitContent)
	teeCmd.Stdout = io.Discard
	teeCmd.Stderr = stderr
	if err := teeCmd.Run(); err != nil {
		return fmt.Errorf("sudo tee %s: %w", systemdServicePath, err)
	}
	if err := runSudoSystemctl(ctx, stderr, "daemon-reload"); err != nil {
		return err
	}
	return runSudoSystemctl(ctx, stderr, "enable", "--now", "edgemason-agent.service")
}

func runSudoSystemctl(ctx context.Context, stderr io.Writer, args ...string) error {
	cmdArgs := append([]string{"systemctl"}, args...)
	cmd := exec.CommandContext(ctx, "sudo", cmdArgs...)
	cmd.Stderr = stderr
	return cmd.Run()
}
