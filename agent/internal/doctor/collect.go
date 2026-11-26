package doctor

import (
	"context"
	"fmt"
	"math"
	"time"
)

const (
	commandTimeout = 2 * time.Second
	sysfsTempPath  = "/sys/class/thermal/thermal_zone0/temp"
)

// Collect reads all facts from the Source. No single failed read stops the
// others: each failure becomes a CheckError and its fact stays nil.
func Collect(src Source) Facts {
	return collect(src, time.Now().UTC())
}

func collect(src Source, now time.Time) Facts {
	facts := Facts{CollectedAt: now.UTC().Format(time.RFC3339)}
	fail := func(what string, err error) {
		facts.CheckErrors = append(facts.CheckErrors, CheckError{What: what, Err: err.Error()})
	}

	if raw, err := src.ReadFile("/proc/device-tree/model"); err != nil {
		fail("device model", err)
	} else if model, err := parseDeviceTreeModel(raw); err != nil {
		fail("device model", err)
	} else {
		facts.Device.Model = model
	}

	if host, err := src.Hostname(); err != nil {
		fail("hostname", err)
	} else {
		facts.Device.Hostname = &host
	}

	if raw, err := src.ReadFile("/proc/meminfo"); err != nil {
		fail("meminfo", err)
	} else if mem, err := parseMeminfo(raw); err != nil {
		facts.Device.RamMB = mem.TotalMB
		facts.Device.RamAvailableMB = mem.AvailableMB
		fail("meminfo", err)
	} else {
		facts.Device.RamMB = mem.TotalMB
		facts.Device.RamAvailableMB = mem.AvailableMB
	}

	// The real Source resolves this to the agent's own directory; fixtures
	// answer from statfs.json regardless of the path argument.
	if stat, err := src.Statfs("."); err != nil {
		fail("free disk space", err)
	} else if mb, err := freeMB(stat); err != nil {
		fail("free disk space", err)
	} else {
		facts.Device.DiskFreeMB = &mb
	}

	if raw, err := src.ReadFile("/etc/os-release"); err != nil {
		fail("os-release", err)
	} else if release, err := parseOSRelease(raw); err != nil {
		facts.OS.ID = release.ID
		facts.OS.VersionCodename = release.Codename
		facts.OS.PrettyName = release.PrettyName
		fail("os-release", err)
	} else {
		facts.OS.ID = release.ID
		facts.OS.VersionCodename = release.Codename
		facts.OS.PrettyName = release.PrettyName
	}

	if raw, err := runCommand(src, "dpkg", "--print-architecture"); err != nil {
		fail("dpkg --print-architecture", err)
	} else if arch, err := parseArchitecture(raw); err != nil {
		fail("dpkg --print-architecture", err)
	} else {
		facts.OS.UserlandArch = &arch
	}
	if facts.OS.UserlandArch == nil {
		if raw, err := runCommand(src, "getconf", "LONG_BIT"); err != nil {
			fail("getconf LONG_BIT", err)
		} else if arch, err := parseLongBit(raw); err != nil {
			fail("getconf LONG_BIT", err)
		} else {
			facts.OS.UserlandArch = &arch
		}
	}

	if u, err := src.Uname(); err != nil {
		fail("uname", err)
	} else {
		facts.OS.KernelArch = &u.Machine
		facts.OS.Kernel = &u.Release
	}

	if raw, err := src.ReadFile("/proc/cpuinfo"); err != nil {
		fail("cpuinfo", err)
	} else if cpu, err := parseCPUInfo(raw); err != nil {
		facts.CPU.Cores = cpu.Cores
		facts.CPU.Part = cpu.Part
		facts.CPU.Architecture = cpu.Architecture
		facts.CPU.Features = cpu.Features
		fail("cpuinfo", err)
	} else {
		facts.CPU.Cores = cpu.Cores
		facts.CPU.Part = cpu.Part
		facts.CPU.Architecture = cpu.Architecture
		facts.CPU.Features = cpu.Features
	}

	tempOK, throttleOK, sysfsOK := false, false, false
	if raw, err := runCommand(src, "vcgencmd", "measure_temp"); err != nil {
		fail("vcgencmd measure_temp", err)
	} else if temp, err := parseVcgencmdTemp(raw); err != nil {
		fail("vcgencmd measure_temp", err)
	} else {
		facts.Thermal.TempC = temp
		tempOK = true
	}
	if raw, err := runCommand(src, "vcgencmd", "get_throttled"); err != nil {
		fail("vcgencmd get_throttled", err)
	} else if now, since, rawValue, err := parseThrottled(raw); err != nil {
		fail("vcgencmd get_throttled", err)
	} else {
		facts.Thermal.ThrottledNow = now
		facts.Thermal.ThrottledSinceBoot = since
		facts.Thermal.ThrottledRaw = rawValue
		throttleOK = true
	}
	if !tempOK {
		if raw, err := src.ReadFile(sysfsTempPath); err != nil {
			fail("system temperature", err)
		} else if temp, err := parseSysfsTemp(raw); err != nil {
			fail("system temperature", err)
		} else {
			facts.Thermal.TempC = temp
			sysfsOK = true
		}
	}
	switch {
	case tempOK || throttleOK:
		facts.Thermal.Source = stringPtr("vcgencmd")
	case sysfsOK:
		facts.Thermal.Source = stringPtr("sysfs")
	}

	return facts
}

func runCommand(src Source, name string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), commandTimeout)
	defer cancel()
	return src.Run(ctx, name, args...)
}

func freeMB(stat Statfs) (int, error) {
	if stat.Bsize == 0 || stat.Bavail > math.MaxUint64/stat.Bsize {
		return 0, fmt.Errorf("invalid statfs values: bavail=%d bsize=%d", stat.Bavail, stat.Bsize)
	}
	bytes := stat.Bavail * stat.Bsize
	if bytes/1024/1024 > uint64(math.MaxInt) {
		return 0, fmt.Errorf("free disk space overflows int: %d bytes", bytes)
	}
	return int(bytes / 1024 / 1024), nil
}

func stringPtr(s string) *string { return &s }
