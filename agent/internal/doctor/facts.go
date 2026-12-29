package doctor

// AgentVersion is a variable only so that tests of the self-update can build a
// newer agent with -ldflags.
var (
	AgentVersion = "0.1.0"
)

const (
	SchemaVersion = 1
	// VersionHeader is how requests to the server name AgentVersion.
	VersionHeader = "EdgeMason-Agent-Version"
)

// Facts are the raw capability facts. Every unreadable fact is nil, never
// guessed. CheckErrors is kept out of the JSON report: the report carries the
// WARN_CHECK_FAILED findings, not the collector's internal error values.
type Facts struct {
	CollectedAt string       `json:"collected_at"`
	Device      DeviceFacts  `json:"device"`
	OS          OSFacts      `json:"os"`
	CPU         CPUFacts     `json:"cpu"`
	Thermal     ThermalFacts `json:"thermal"`
	CheckErrors []CheckError `json:"-"`
}

type DeviceFacts struct {
	Model          *string `json:"model"`
	Hostname       *string `json:"hostname"`
	RamMB          *int    `json:"ram_mb"`
	RamAvailableMB *int    `json:"ram_available_mb"`
	DiskFreeMB     *int    `json:"disk_free_mb"`
}

type OSFacts struct {
	ID              *string `json:"id"`
	VersionCodename *string `json:"version_codename"`
	PrettyName      *string `json:"pretty_name"`
	UserlandArch    *string `json:"userland_arch"`
	KernelArch      *string `json:"kernel_arch"`
	Kernel          *string `json:"kernel"`
}

type CPUFacts struct {
	Cores        *int      `json:"cores"`
	Part         *string   `json:"cpu_part"`
	Architecture *int      `json:"cpu_architecture"`
	Features     *[]string `json:"features"`
}

type ThermalFacts struct {
	TempC              *float64 `json:"temp_c"`
	ThrottledNow       *bool    `json:"throttled_now"`
	ThrottledSinceBoot *bool    `json:"throttled_since_boot"`
	ThrottledRaw       *string  `json:"throttled_raw"`
	Source             *string  `json:"source"`
}

// CheckError records one failed read so evaluate can emit WARN_CHECK_FAILED.
type CheckError struct {
	What string `json:"what"`
	Err  string `json:"err"`
}

// Finding is a machine-coded result with agent-supplied wording.
type Finding struct {
	Code    string  `json:"code"`
	Level   string  `json:"level"`
	Message string  `json:"message"`
	Fix     *string `json:"fix"`
	Detail  *string `json:"detail"`
}

// Verdict is the pure result of evaluate(Facts).
type Verdict struct {
	Status   string    `json:"status"`
	Findings []Finding `json:"findings"`
}

func fix(text string) *string    { return &text }
func detail(text string) *string { return &text }
