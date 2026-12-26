"""The computer's memory: how much is free, and errors that say it ran out."""

import ctypes
import logging
import re
import subprocess
import sys

logger = logging.getLogger(__name__)

# ONNX Runtime reports a failed allocation with exceptions of its own.
_NO_MEMORY_TEXTS = ("Failed to allocate memory", "bad allocation", "bad_alloc")


def is_out_of_memory(error: Exception) -> bool:
    return isinstance(error, MemoryError) or any(text in str(error) for text in _NO_MEMORY_TEXTS)


def parse_vm_stat(report: str) -> int:
    """Free memory from the output of macOS's vm_stat: pages that can be had without swapping."""
    page_size = int(re.search(r"page size of (\d+) bytes", report).group(1))
    pages = re.findall(r"^Pages (?:free|inactive|speculative):\s+(\d+)", report, re.MULTILINE)
    return page_size * sum(map(int, pages))


def available_memory() -> int | None:
    """Bytes that can be used now without swapping, or None when that cannot be told."""
    try:
        if sys.platform == "win32":

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong)
                    for name in ("total", "available", "total_page", "available_page",
                                 "total_virtual", "available_virtual", "available_extended")
                ]

            status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.available
        if sys.platform == "darwin":
            report = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True).stdout
            return parse_vm_stat(report)
        with open("/proc/meminfo", encoding="ascii") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        logger.warning("Could not read the free memory", exc_info=True)
    return None
