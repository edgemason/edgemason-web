package doctor

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
)

// MemInfo holds the two memory facts, in MiB (1024 kB), read from /proc/meminfo.
type MemInfo struct {
	TotalMB     *int
	AvailableMB *int
}

// CPUInfo holds the facts read from /proc/cpuinfo. Features come from the
// first processor block; a nil field means the fact could not be read.
type CPUInfo struct {
	Cores        *int
	Part         *string
	Architecture *int
	Features     *[]string
}

// OSRelease holds the three facts read from /etc/os-release.
type OSRelease struct {
	ID         *string
	Codename   *string
	PrettyName *string
}

func keyValue(line string) (string, string, bool) {
	key, value, ok := strings.Cut(line, ":")
	if ok {
		return strings.ToLower(strings.TrimSpace(key)), strings.TrimSpace(value), true
	}
	key, value, ok = strings.Cut(line, "=")
	if ok {
		return strings.TrimSpace(key), strings.TrimSpace(value), true
	}
	return "", "", false
}

func parseMeminfo(raw []byte) (MemInfo, error) {
	var result MemInfo
	seen := false
	var errs []string
	for _, line := range strings.Split(string(raw), "\n") {
		key, value, ok := keyValue(line)
		if !ok {
			continue
		}
		switch key {
		case "memtotal", "memavailable":
			seen = true
			fields := strings.Fields(value)
			if len(fields) != 2 || !strings.EqualFold(fields[1], "kB") {
				errs = append(errs, fmt.Sprintf("invalid %s line %q", key, line))
				continue
			}
			kb, err := strconv.Atoi(fields[0])
			if err != nil || kb < 0 {
				errs = append(errs, fmt.Sprintf("invalid %s line %q", key, line))
				continue
			}
			mb := kb / 1024
			if key == "memtotal" {
				result.TotalMB = &mb
			} else {
				result.AvailableMB = &mb
			}
		}
	}
	if !seen {
		return result, errors.New("empty or unrecognised meminfo")
	}
	if len(errs) > 0 {
		return result, errors.New(strings.Join(errs, "; "))
	}
	return result, nil
}

func parseCPUInfo(raw []byte) (CPUInfo, error) {
	var result CPUInfo
	cores := 0
	seen := false
	var errs []string
	for _, block := range strings.Split(string(raw), "\n") {
		key, value, ok := keyValue(block)
		if !ok {
			continue
		}
		switch key {
		case "processor":
			cores++
		case "cpu part":
			seen = true
			part := strings.ToLower(value)
			if _, err := strconv.ParseUint(strings.TrimPrefix(part, "0x"), 16, 32); err != nil || !strings.HasPrefix(part, "0x") {
				errs = append(errs, fmt.Sprintf("invalid CPU part %q", value))
				continue
			}
			result.Part = &part
		case "cpu architecture":
			seen = true
			arch, err := strconv.Atoi(value)
			if err != nil || arch < 0 {
				errs = append(errs, fmt.Sprintf("invalid CPU architecture %q", value))
				continue
			}
			result.Architecture = &arch
		case "features":
			seen = true
			if result.Features == nil {
				features := strings.Fields(value)
				result.Features = &features
			}
		}
	}
	if cores == 0 && !seen {
		return result, errors.New("empty or unrecognised cpuinfo")
	}
	if cores > 0 {
		result.Cores = &cores
	} else {
		errs = append(errs, "no processor blocks in cpuinfo")
	}
	if len(errs) > 0 {
		return result, errors.New(strings.Join(errs, "; "))
	}
	return result, nil
}

func parseOSRelease(raw []byte) (OSRelease, error) {
	var result OSRelease
	seen := false
	for _, line := range strings.Split(string(raw), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") || !strings.Contains(line, "=") {
			continue
		}
		seen = true
		key, value, _ := strings.Cut(line, "=")
		value = strings.TrimSpace(value)
		if len(value) >= 2 && (value[0] == '"' || value[0] == '\'') && value[len(value)-1] == value[0] {
			value = value[1 : len(value)-1]
		}
		switch strings.TrimSpace(key) {
		case "ID":
			result.ID = &value
		case "VERSION_CODENAME":
			result.Codename = &value
		case "PRETTY_NAME":
			result.PrettyName = &value
		}
	}
	if !seen {
		return result, errors.New("empty or unrecognised os-release")
	}
	return result, nil
}

func throttleValue(raw []byte) (uint64, error) {
	value := strings.TrimSpace(string(raw))
	if i := strings.IndexByte(value, '='); i >= 0 {
		value = strings.TrimSpace(value[i+1:])
	}
	if value == "" {
		return 0, errors.New("empty throttled value")
	}
	bits, err := strconv.ParseUint(value, 0, 64)
	if err != nil {
		return 0, fmt.Errorf("invalid throttled value %q: %w", value, err)
	}
	return bits, nil
}

func parseThrottled(raw []byte) (*bool, *bool, *string, error) {
	bits, err := throttleValue(raw)
	if err != nil {
		return nil, nil, nil, err
	}
	now := bits&0xf != 0
	sinceBoot := bits&0xf0000 != 0
	normalized := fmt.Sprintf("0x%x", bits)
	return &now, &sinceBoot, &normalized, nil
}

func throttledBits(raw string) (uint64, bool) {
	bits, err := throttleValue([]byte(raw))
	return bits, err == nil
}

func parseDeviceTreeModel(raw []byte) (*string, error) {
	model := strings.TrimRight(string(raw), "\x00")
	model = strings.TrimSpace(model)
	if model == "" {
		return nil, errors.New("empty device-tree model")
	}
	return &model, nil
}

func parseVcgencmdTemp(raw []byte) (*float64, error) {
	value := strings.TrimSpace(string(raw))
	i := strings.IndexByte(value, '=')
	if i < 0 {
		return nil, fmt.Errorf("invalid vcgencmd temperature %q", value)
	}
	value = strings.TrimSpace(value[i+1:])
	value = strings.TrimSuffix(strings.TrimSuffix(value, "'C"), "C")
	value = strings.TrimSpace(value)
	temp, err := strconv.ParseFloat(value, 64)
	if err != nil {
		return nil, fmt.Errorf("invalid vcgencmd temperature %q: %w", value, err)
	}
	return &temp, nil
}

func parseSysfsTemp(raw []byte) (*float64, error) {
	value := strings.TrimSpace(string(raw))
	milli, err := strconv.ParseFloat(value, 64)
	if err != nil || milli < 0 {
		return nil, fmt.Errorf("invalid sysfs temperature %q", value)
	}
	temp := milli / 1000
	return &temp, nil
}

func parseArchitecture(raw []byte) (string, error) {
	fields := strings.Fields(string(raw))
	if len(fields) != 1 {
		return "", fmt.Errorf("invalid dpkg architecture output %q", string(raw))
	}
	for _, r := range fields[0] {
		if !((r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '_' || r == '-') {
			return "", fmt.Errorf("invalid dpkg architecture output %q", string(raw))
		}
	}
	return fields[0], nil
}

func parseLongBit(raw []byte) (string, error) {
	switch strings.TrimSpace(string(raw)) {
	case "64":
		return "arm64", nil
	case "32":
		return "armhf", nil
	default:
		return "", fmt.Errorf("invalid getconf LONG_BIT output %q", string(raw))
	}
}
