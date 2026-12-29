package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"runtime"

	"github.com/MayankDew08/edgemason-web/agent/internal/doctor"
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	return runOn(runtime.GOOS, args, stdout, stderr)
}

// runOn refuses the Raspberry Pi commands on other systems, where the agent is
// only used to prepare models.
func runOn(goos string, args []string, stdout, stderr io.Writer) int {
	if goos != "linux" && len(args) > 0 {
		switch args[0] {
		case "doctor", "pair", "report", "setup", "work":
			fmt.Fprintln(stderr, "This command only runs on a Raspberry Pi.")
			return 2
		}
	}
	return runWithSource(args, doctor.RealSource{}, stdout, stderr)
}

func runWithSource(args []string, src doctor.Source, stdout, stderr io.Writer) (code int) {
	defer func() {
		if recovered := recover(); recovered != nil {
			fmt.Fprintf(stderr, "ERR_INTERNAL: This is a bug, please report it: %v\n", recovered)
			code = 2
		}
	}()

	if len(args) == 0 {
		usage(stderr)
		return 2
	}
	if args[0] == "--version" || args[0] == "-version" {
		if len(args) != 1 {
			fmt.Fprintf(stderr, "ERR_USAGE: --version takes no arguments\n")
			usage(stderr)
			return 2
		}
		fmt.Fprintf(stdout, "edgemason-agent %s\n", doctor.AgentVersion)
		return 0
	}
	switch args[0] {
	case "doctor":
		return runDoctor(args[1:], src, stdout, stderr)
	case "pair":
		return handleCommand(stderr, func() (int, error) {
			return runPair(args[1:], stdout, stderr, defaultPairDeps())
		})
	case "report":
		return handleCommand(stderr, func() (int, error) {
			return runReport(args[1:], src, stderr, defaultPairDeps())
		})
	case "setup":
		return handleCommand(stderr, func() (int, error) {
			return runSetup(args[1:], os.Stdin, stdout, stderr)
		})
	case "scan":
		return handleCommand(stderr, func() (int, error) {
			deps, err := defaultScanDeps()
			if err != nil {
				return 2, err
			}
			return runScan(args[1:], stdout, stderr, deps)
		})
	case "setup-scan":
		return handleCommand(stderr, func() (int, error) {
			return runSetupScan(args[1:], stdout, stderr, defaultSetupScanDeps(stdout, stderr))
		})
	case "work":
		return handleCommand(stderr, func() (int, error) {
			return runWork(args[1:], stdout, stderr, defaultWorkDeps())
		})
	default:
		fmt.Fprintf(stderr, "ERR_USAGE: unknown command %q\n", args[0])
		usage(stderr)
		return 2
	}
}

func handleCommand(stderr io.Writer, fn func() (int, error)) int {
	code, err := fn()
	if err != nil {
		var uErr *usageError
		if errors.As(err, &uErr) {
			fmt.Fprintf(stderr, "ERR_USAGE: %s\n", uErr.Error())
			usage(stderr)
			return 2
		}
		fmt.Fprintf(stderr, "ERR_INTERNAL: %v\n", err)
		return 2
	}
	return code
}

func runDoctor(args []string, src doctor.Source, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("doctor", flag.ContinueOnError)
	flags.SetOutput(stderr)
	jsonMode := flags.Bool("json", false, "print the capability report as JSON")
	noColor := flags.Bool("no-color", false, "disable colours and icons")
	if err := flags.Parse(args); err != nil {
		fmt.Fprintf(stderr, "ERR_USAGE: %v\n", err)
		usage(stderr)
		return 2
	}
	if flags.NArg() != 0 {
		fmt.Fprintf(stderr, "ERR_USAGE: unexpected arguments: %v\n", flags.Args())
		usage(stderr)
		return 2
	}
	if src == nil {
		panic("no source configured")
	}

	facts := doctor.Collect(src)
	verdict := doctor.Evaluate(facts)
	mode := doctor.ModeText
	if *jsonMode {
		mode = doctor.ModeJSON
	}
	color := !*noColor && os.Getenv("NO_COLOR") == "" && isTerminal(stdout)
	if err := doctor.Render(stdout, facts, verdict, mode, color); err != nil {
		fmt.Fprintf(stderr, "ERR_INTERNAL: This is a bug, please report it: %v\n", err)
		return 2
	}
	return doctor.ExitCode(verdict)
}

func isTerminal(w io.Writer) bool {
	file, ok := w.(*os.File)
	if !ok {
		return false
	}
	info, err := file.Stat()
	return err == nil && info.Mode()&os.ModeCharDevice != 0
}
