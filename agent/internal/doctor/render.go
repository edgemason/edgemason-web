package doctor

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"strings"
)

// RenderMode selects text or JSON output.
type RenderMode int

const (
	ModeText RenderMode = iota
	ModeJSON
)

// Report is the machine contract sent to stdout by doctor --json.
type Report struct {
	SchemaVersion int          `json:"schema_version"`
	AgentVersion  string       `json:"agent_version"`
	CollectedAt   string       `json:"collected_at"`
	Device        DeviceFacts  `json:"device"`
	OS            OSFacts      `json:"os"`
	CPU           CPUFacts     `json:"cpu"`
	Thermal       ThermalFacts `json:"thermal"`
	Verdict       Verdict      `json:"verdict"`
}

func NewReport(facts Facts, verdict Verdict) Report {
	return Report{
		SchemaVersion: SchemaVersion,
		AgentVersion:  AgentVersion,
		CollectedAt:   facts.CollectedAt,
		Device:        facts.Device,
		OS:            facts.OS,
		CPU:           facts.CPU,
		Thermal:       facts.Thermal,
		Verdict:       verdict,
	}
}

// Render writes either the JSON report alone or a readable text summary.
// Any write error is returned so the CLI can turn it into ERR_INTERNAL.
func Render(w io.Writer, facts Facts, verdict Verdict, mode RenderMode, color bool) error {
	if mode == ModeJSON {
		return json.NewEncoder(w).Encode(NewReport(facts, verdict))
	}
	_, err := io.WriteString(w, renderText(facts, verdict, color))
	return err
}

// Run collects facts, evaluates the verdict, and returns the JSON capability report.
func Run(src Source) ([]byte, Verdict, error) {
	facts := Collect(src)
	verdict := Evaluate(facts)
	var buf bytes.Buffer
	if err := Render(&buf, facts, verdict, ModeJSON, false); err != nil {
		return nil, verdict, err
	}
	return buf.Bytes(), verdict, nil
}

// ExitCode maps the verdict status to the CLI exit code.
func ExitCode(v Verdict) int {
	switch v.Status {
	case StatusReady:
		return 0
	case StatusNotSupported:
		return 1
	default:
		return 2
	}
}

const (
	ansiReset  = "\x1b[0m"
	ansiGreen  = "\x1b[32m"
	ansiYellow = "\x1b[33m"
	ansiRed    = "\x1b[31m"
	ansiBold   = "\x1b[1m"
)

func renderText(f Facts, v Verdict, color bool) string {
	var b strings.Builder
	heading := "EdgeMason doctor " + AgentVersion
	if color {
		heading = ansiBold + heading + ansiReset
	}
	b.WriteString(heading + "\n\n")

	model, host := "unknown model", "unknown host"
	if f.Device.Model != nil {
		model = *f.Device.Model
	}
	if f.Device.Hostname != nil {
		host = *f.Device.Hostname
	}
	ram, disk := "unknown RAM", "unknown free space"
	if f.Device.RamMB != nil {
		ram = humanMB(*f.Device.RamMB) + " RAM"
	}
	if f.Device.DiskFreeMB != nil {
		disk = humanMB(*f.Device.DiskFreeMB) + " free"
	}
	fmt.Fprintf(&b, "  Device   %s (%s) · %s · %s\n", model, host, ram, disk)

	pretty, arch := "unknown OS", "unknown bitness"
	if f.OS.PrettyName != nil {
		pretty = *f.OS.PrettyName
	}
	if f.OS.UserlandArch != nil && *f.OS.UserlandArch == "armhf" {
		arch = "32-bit"
	} else if f.OS.UserlandArch != nil || (f.OS.KernelArch != nil && *f.OS.KernelArch == "aarch64") {
		arch = "64-bit"
	}
	fmt.Fprintf(&b, "  OS       %s · %s\n", pretty, arch)

	cores := "unknown"
	if f.CPU.Cores != nil {
		cores = fmt.Sprintf("%d cores", *f.CPU.Cores)
	}
	fastInt8, fp16 := "no", "no"
	if f.CPU.Features != nil {
		if containsFeature(*f.CPU.Features, "asimddp") {
			fastInt8 = "yes"
		}
		if containsFeature(*f.CPU.Features, "fphp") || containsFeature(*f.CPU.Features, "asimdhp") {
			fp16 = "yes"
		}
	}
	fmt.Fprintf(&b, "  CPU      %s · fast int8 %s · fp16 %s\n", cores, fastInt8, fp16)

	if len(v.Findings) > 0 {
		b.WriteString("\n")
	}
	for _, finding := range v.Findings {
		icon := ""
		if color {
			if finding.Level == levelBlocker {
				icon = "❌  "
			} else {
				icon = "⚠️  "
			}
		}
		fmt.Fprintf(&b, "  %s%s  %s\n", icon, finding.Code, finding.Message)
		if finding.Fix != nil {
			fmt.Fprintf(&b, "      Fix: %s\n", *finding.Fix)
		}
	}

	b.WriteString("\n")
	switch v.Status {
	case StatusReady:
		if color {
			b.WriteString(ansiGreen + "✅ Ready for EdgeMason" + ansiReset + "\n")
		} else {
			b.WriteString("Ready for EdgeMason\n")
		}
	case StatusNotSupported:
		if color {
			b.WriteString(ansiRed + "❌ Not supported" + ansiReset + "\n")
		} else {
			b.WriteString("Not supported\n")
		}
	default:
		if color {
			b.WriteString(ansiYellow + "⚠️ Doctor failed" + ansiReset + "\n")
		} else {
			b.WriteString("Doctor failed\n")
		}
	}
	return b.String()
}

func humanMB(mb int) string {
	if mb >= 1024 && mb%1024 == 0 {
		return fmt.Sprintf("%d GB", mb/1024)
	}
	return fmt.Sprintf("%d MB", mb)
}
