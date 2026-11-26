package doctor

import "fmt"

// Messages ship with the agent so verdicts are readable offline. In Phase 1b
// the server's wording wins for the same code.
const (
	msgCPUNot64Bit      = "This Pi's processor can't run 64-bit software, which EdgeMason needs."
	fixUse64BitPi       = "Use a Pi 3, 4, 5 or Zero 2 W."
	msg32BitUserland    = "Your OS is 32-bit; EdgeMason needs 64-bit."
	fixReflash64Bit     = "Reflash with Raspberry Pi OS (64-bit) using Raspberry Pi Imager."
	fixReflashIfSupport = "Reflash with Raspberry Pi OS (64-bit) using Raspberry Pi Imager, if your board supports it."
	msgArchUnknown      = "We couldn't confirm your OS is 64-bit."
	fixArchUnknown      = "Run `dpkg --print-architecture` and share the output."
	msgNotPi            = "This isn't a Raspberry Pi. It may work, but it's untested."
	msgUntestedOS       = "Untested OS. It may work."
	msgNoFastInt8       = "This CPU lacks fast int8 instructions, so int8 gains will be smaller."
	detailNoFastInt8    = "cpu.features has no asimddp"
	msgUndervoltage     = "Your power supply is too weak, so the Pi is slowing itself down."
	fixPowerSupply      = "Use the official power supply (27 W for the Pi 5)."
	msgThermal          = "Your Pi got too hot and slowed down, so timings will be unreliable."
	fixCooling          = "Add a cooler or improve airflow."
)

func lowDiskMessage(mb int) string {
	return fmt.Sprintf("Not enough free storage (%d MB, need 1 GB).", mb)
}

func lowDiskFix() string { return "Free up space or use a larger SD card." }

func lowRAMMessage(mb int) string {
	return fmt.Sprintf("Only small models will fit in %d MB of RAM.", mb)
}

func checkFailedMessage(what string) string {
	return fmt.Sprintf("Couldn't read %s; that part of the report is missing.", what)
}
