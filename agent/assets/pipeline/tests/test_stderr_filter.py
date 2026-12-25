"""The stderr check ignores one harmless ONNX Runtime warning and nothing else."""

from tests.driver_helpers import unexpected_stderr

# As printed on a GitHub runner, while ONNX Runtime is being imported.
PCI_WARNING = (
    "\x1b[0;93m2026-12-25 20:47:59.764875736 [W:onnxruntime:Default, "
    "device_discovery.cc:95 GetPciBusId] Skipping pci_bus_id for PCI path at "
    '"/sys/devices/LNXSYSTM:00/5620e0c7" because filename "5620e0c7" did not match '
    "expected pattern of [0-9a-f]+:[0-9a-f]+:[0-9a-f]+[.][0-9a-f]+\x1b[m\n"
)


def test_the_pci_warning_is_ignored() -> None:
    assert unexpected_stderr(PCI_WARNING) == ""


def test_everything_else_is_kept() -> None:
    others = (
        "Traceback (most recent call last):\n"
        "\x1b[1;31m2026-12-25 [E:onnxruntime:, x.cc:1 GetPciBusId] broken\x1b[m\n"
        "\x1b[0;93m2026-12-25 [W:onnxruntime:, graph.cc:1 CleanUnused] unused\x1b[m\n"
        "BrokenPipeError: [Errno 32] Broken pipe\n"
    )
    assert unexpected_stderr(PCI_WARNING + others + PCI_WARNING) == others
