"""Runs the driver as a real child process and plays the agent on the other end."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import subprocess
import sys

PIPELINE_DIR = Path(__file__).resolve().parents[1]
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TOY_MODEL = FIXTURES_DIR / "toy_cifar.onnx"
TOY_DATASET = FIXTURES_DIR / "toy_dataset.zip"


def unexpected_stderr(text: str) -> str:
    """Drop the warning ONNX Runtime prints at import on some virtual machines."""
    return "".join(
        line
        for line in text.splitlines(keepends=True)
        if not ("[W:onnxruntime:" in line and " GetPciBusId] " in line)
    )


@dataclass
class Run:
    work_dir: Path
    log_file: Path
    messages: list[dict] = field(default_factory=list)
    returncode: int | None = None

    @property
    def last(self) -> dict:
        return self.messages[-1]

    def of(self, kind: str) -> list[dict]:
        return [m for m in self.messages if m["type"] == kind]


def start(tmp_path: Path, *extra: str, mode: str = "imagenet_meanstd",
          model: Path = TOY_MODEL, dataset: Path = TOY_DATASET,
          env: dict[str, str] | None = None) -> tuple[subprocess.Popen, Run]:
    run = Run(work_dir=tmp_path / "work", log_file=tmp_path / "scan.log")
    proc = subprocess.Popen(
        [sys.executable, "-m", "edgemason_pipeline.driver",
         "--model", str(model), "--dataset", str(dataset), "--preprocess-mode", mode,
         "--work-dir", str(run.work_dir), "--log-file", str(run.log_file), *extra],
        cwd=PIPELINE_DIR,
        env={**os.environ, **(env or {})},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return proc, run


def read_message(proc: subprocess.Popen, run: Run) -> dict | None:
    line = proc.stdout.readline()
    if not line:
        return None
    message = json.loads(line)  # anything but one JSON object per line fails here
    run.messages.append(message)
    return message


def answer(proc: subprocess.Popen, action: str = "continue") -> None:
    proc.stdin.write(json.dumps({"action": action}) + "\n")
    proc.stdin.flush()


def finish(proc: subprocess.Popen, run: Run) -> Run:
    proc.stdin.close()
    run.returncode = proc.wait(timeout=120)
    return run


def drive(tmp_path: Path, *extra: str, **kwargs) -> Run:
    """Answer "continue" at every step until the driver is done."""
    proc, run = start(tmp_path, *extra, **kwargs)
    try:
        while (message := read_message(proc, run)) is not None:
            if message["type"] in ("breakpoint", "candidate"):
                answer(proc)
        return finish(proc, run)
    finally:
        proc.kill()
