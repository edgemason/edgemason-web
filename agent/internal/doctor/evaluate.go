package doctor

import "strings"

const (
	levelBlocker = "blocker"
	levelWarning = "warning"

	StatusReady        = "ready"
	StatusNotSupported = "not_supported"
	StatusError        = "error"
)

type capability uint8

const (
	unknownCapability capability = iota
	capable
	notCapable
)

// cpuCapability implements the ordered rule in §4 of the spec: a 64-bit
// kernel first, then the CPU part table, then CPU architecture >= 8.
func cpuCapability(f Facts) capability {
	if f.OS.KernelArch != nil && *f.OS.KernelArch == "aarch64" {
		return capable
	}
	if f.CPU.Part != nil {
		switch strings.ToLower(*f.CPU.Part) {
		case "0xd03", "0xd08", "0xd0b":
			return capable
		case "0xb76", "0xc07":
			return notCapable
		}
	}
	if f.CPU.Architecture != nil && *f.CPU.Architecture >= 8 {
		return capable
	}
	return unknownCapability
}

func finding(code, level, message string, fixText, detailText *string) Finding {
	return Finding{Code: code, Level: level, Message: message, Fix: fixText, Detail: detailText}
}

// Evaluate is a pure function of the facts. Worst level wins: any blocker
// makes the verdict not_supported, otherwise it is ready.
func Evaluate(f Facts) Verdict {
	findings := make([]Finding, 0)
	hasBlocker := false
	addBlocker := func(code, message string, fixText *string, detailText *string) {
		findings = append(findings, finding(code, levelBlocker, message, fixText, detailText))
		hasBlocker = true
	}
	addWarning := func(code, message string, fixText, detailText *string) {
		findings = append(findings, finding(code, levelWarning, message, fixText, detailText))
	}

	cap := cpuCapability(f)
	if cap == notCapable {
		addBlocker("BLOCK_CPU_NOT_64BIT", msgCPUNot64Bit, fix(fixUse64BitPi), nil)
	}
	if f.OS.UserlandArch == nil {
		addBlocker("BLOCK_ARCH_UNKNOWN", msgArchUnknown, fix(fixArchUnknown), nil)
	} else if *f.OS.UserlandArch == "armhf" && cap != notCapable {
		fixText := fixReflash64Bit
		if cap == unknownCapability {
			fixText = fixReflashIfSupport
		}
		addBlocker("BLOCK_32BIT_USERLAND", msg32BitUserland, fix(fixText), nil)
	}
	if f.Device.DiskFreeMB != nil && *f.Device.DiskFreeMB < 1024 {
		addBlocker("BLOCK_LOW_DISK", lowDiskMessage(*f.Device.DiskFreeMB), fix(lowDiskFix()), nil)
	}

	model := f.Device.Model
	if model == nil || !strings.Contains(*model, "Raspberry Pi") {
		addWarning("WARN_NOT_RASPBERRY_PI", msgNotPi, nil, nil)
	}
	if f.OS.ID == nil || (*f.OS.ID != "debian" && *f.OS.ID != "raspbian") {
		addWarning("WARN_UNTESTED_OS", msgUntestedOS, nil, f.OS.ID)
	}
	if f.CPU.Features != nil && !containsFeature(*f.CPU.Features, "asimddp") {
		addWarning("WARN_NO_FAST_INT8", msgNoFastInt8, nil, detail(detailNoFastInt8))
	}
	if f.Device.RamMB != nil && *f.Device.RamMB < 2048 {
		addWarning("WARN_LOW_RAM", lowRAMMessage(*f.Device.RamMB), nil, nil)
	}
	if f.Thermal.ThrottledRaw != nil {
		if bits, ok := throttledBits(*f.Thermal.ThrottledRaw); ok {
			if bits&0x10001 != 0 {
				addWarning("WARN_UNDERVOLTAGE", msgUndervoltage, fix(fixPowerSupply), detail(*f.Thermal.ThrottledRaw))
			}
			if bits&0xe000e != 0 {
				addWarning("WARN_THERMAL_THROTTLING", msgThermal, fix(fixCooling), detail(*f.Thermal.ThrottledRaw))
			}
		}
	}
	for _, check := range f.CheckErrors {
		addWarning("WARN_CHECK_FAILED", checkFailedMessage(check.What), nil, detail(check.Err))
	}

	status := StatusReady
	if hasBlocker {
		status = StatusNotSupported
	}
	return Verdict{Status: status, Findings: findings}
}

func containsFeature(features []string, want string) bool {
	for _, feature := range features {
		if feature == want {
			return true
		}
	}
	return false
}
