"""Runs one scan and talks to the agent over stdin/stdout, one JSON object per line.

The driver waits for {"action": "continue"} or {"action": "stop"} after every
"breakpoint" and "candidate" message. A closed input means "stop".

  breakpoint  step: validating | baseline | scanning (with baseline_accuracy,
              baseline_accuracy_top5) | building (before each candidate; with
              recipe, inputs_path, ranking)
  candidate   after each candidate; recipe, status: built (with path, accuracy,
              accuracy_top5, accuracy_drop) | skipped | failed (with reason)

With --check-only nothing is asked and nothing is built.

To resume, --ranking-file names a JSON file with an earlier "ranking", which is
used instead of scanning, and --only lists the recipes still to build. With
nothing to build, one "building" breakpoint without a recipe says where the
prepared test images are.

The last message needs no answer: done (with eval_warnings), stopped, or error
(with reason, exit code 1). Logs go to --log-file.
"""

import argparse
import contextlib
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import sys
import threading
import time
from typing import TextIO

from edgemason_pipeline.calibration import prepare_calibration_cache
from edgemason_pipeline.checks import check_files
from edgemason_pipeline.dataset import VALID_PREPROCESS_MODES, DatasetReadError, load_and_validate_dataset
from edgemason_pipeline.evaluate import measure_top1_top5
from edgemason_pipeline.gate import gate_candidate
from edgemason_pipeline.inputs import save_inputs
from edgemason_pipeline.memory import is_out_of_memory
from edgemason_pipeline.quantize import EXECUTION_ORDER, build_candidate, check_unquantizable_op
from edgemason_pipeline.sensitivity import run_sensitivity_scan

logger = logging.getLogger(__name__)


class Stopped(Exception):
    pass


class Agent:
    def __init__(self, messages: TextIO, answers: TextIO) -> None:
        self._messages = messages
        self._answers = answers

    def tell(self, type_: str, **fields: object) -> None:
        self._messages.write(json.dumps({"type": type_, **fields}) + "\n")
        self._messages.flush()

    def ask(self, type_: str, **fields: object) -> None:
        """Send a message and wait; raise Stopped unless the answer is "continue"."""
        try:
            self.tell(type_, **fields)
            answer = json.loads(self._answers.readline())
            if answer["action"] == "continue":
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        raise Stopped


def _discard(path: Path) -> None:
    # A file that can't be removed must not end the scan.
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _remove_leftovers(work_dir: Path) -> None:
    """A killed run leaves temporary files; some would make this scan score nothing."""
    for pattern in ("_sensitivity_*", "_cal_*"):
        for path in work_dir.glob(pattern):
            _discard(path)


def _die_with_parent() -> None:
    """Kill this process and its workers once the agent is gone.

    A closed input only stops the driver at its next breakpoint, which can be
    hours away, and by then a new run may be using the same work directory.
    Windows needs no watch: the agent's job object ends the whole tree.
    """
    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        if os.getpgrp() == os.getpid():  # the agent started us as a group of our own
            os.killpg(0, signal.SIGKILL)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def error_reason(error: Exception) -> str:
    """What the user is told when a run fails."""
    if is_out_of_memory(error):
        return "The computer ran out of memory. Close other programs, then start the test again."
    return str(error)


def scan(args: argparse.Namespace, agent: Agent) -> list[str]:
    """Checks, baseline and layer scan, then each recipe is built and measured. Returns the eval warnings."""
    work_dir: Path = args.work_dir
    work_dir.mkdir(parents=True, exist_ok=True)
    _remove_leftovers(work_dir)
    ranking = None
    if args.ranking_file is not None:
        ranking = json.loads(args.ranking_file.read_text(encoding="utf-8"))
    recipes = EXECUTION_ORDER
    if args.only is not None:
        wanted = args.only.split(",")
        recipes = [r for r in EXECUTION_ORDER if r in wanted]

    agent.ask("breakpoint", step="validating")
    # A working copy: ONNX Runtime writes temporary files next to the model it reads.
    model_path = work_dir / "input.onnx"
    cache_path = work_dir / "calibration_ranges.json"
    try:
        check_files(args.model, args.dataset)
        shutil.copyfile(args.model, model_path)
        prepared = load_and_validate_dataset(args.dataset, model_path, args.preprocess_mode)

        agent.ask("breakpoint", step="baseline")
        baseline_acc, baseline_top5 = measure_top1_top5(
            model_path, prepared.eval_samples, prepared.input_name
        )

        agent.ask(
            "breakpoint",
            step="scanning",
            baseline_accuracy=baseline_acc,
            baseline_accuracy_top5=baseline_top5,
        )
        inputs_path = save_inputs(work_dir / "inputs.npy", prepared.eval_samples)
        prepare_calibration_cache(model_path, prepared.cal_tensors, prepared.input_name, cache_path)
        if ranking is None:
            ranking = run_sensitivity_scan(
                model_path,
                prepared.cal_tensors,
                prepared.eval_samples,
                prepared.input_name,
                baseline_acc,
                work_dir,
                calibration_cache=cache_path,
            )
        unquantizable_op = check_unquantizable_op(model_path)

        if not recipes:
            agent.ask("breakpoint", step="building", inputs_path=str(inputs_path), ranking=ranking)
        for recipe in recipes:
            agent.ask(
                "breakpoint",
                step="building",
                recipe=recipe,
                inputs_path=str(inputs_path),
                ranking=ranking,
            )
            out_path = work_dir / f"{recipe}.onnx"
            try:
                skip = gate_candidate(
                    recipe,
                    model_path.stat().st_size if recipe == "fp32" else None,
                    args.ram_available_mb,
                    unquantizable_op,
                )
                if skip is None:
                    build_candidate(
                        recipe,
                        model_path,
                        out_path,
                        prepared.cal_tensors,
                        prepared.input_name,
                        ranking,
                        calibration_cache=cache_path,
                    )
                    skip = gate_candidate(
                        recipe, out_path.stat().st_size, args.ram_available_mb, None
                    )
                if skip is not None:
                    _discard(out_path)
                    result = {"status": "skipped", "reason": skip}
                else:
                    accuracy, top5 = (
                        (baseline_acc, baseline_top5)
                        if recipe == "fp32"
                        else measure_top1_top5(out_path, prepared.eval_samples, prepared.input_name)
                    )
                    result = {
                        "status": "built",
                        "path": str(out_path),
                        "accuracy": accuracy,
                        "accuracy_top5": top5,
                        "accuracy_drop": baseline_acc - accuracy,
                    }
            except Exception as exc:
                # Not the candidate's fault, so it is not saved as that candidate's result.
                if isinstance(exc, DatasetReadError) or is_out_of_memory(exc):
                    raise
                logger.exception("Candidate %s failed", recipe)
                _discard(out_path)
                result = {"status": "failed", "reason": str(exc)}
            agent.ask("candidate", recipe=recipe, **result)

        return prepared.eval_warnings
    finally:
        cache_path.unlink(missing_ok=True)
        model_path.unlink(missing_ok=True)


def _take_over_stdout(log_file: Path) -> TextIO:
    """Keep the real stdout for messages; send everything else, workers too, to the log."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    messages = os.fdopen(os.dup(1), "w", encoding="utf-8")
    with log_file.open("a", encoding="utf-8") as log:
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    return messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="edgemason_pipeline.driver")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--preprocess-mode", choices=VALID_PREPROCESS_MODES, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--log-file", type=Path, required=True)
    parser.add_argument("--ram-available-mb", type=float, default=None)
    parser.add_argument(
        "--check-only", action="store_true", help="only check the files, then report done or error"
    )
    parser.add_argument("--ranking-file", type=Path, help="reuse this layer ranking")
    parser.add_argument("--only", help="comma-separated recipes to build; default all")
    args = parser.parse_args(argv)
    if os.name == "posix":
        _die_with_parent()

    messages = _take_over_stdout(args.log_file)
    agent = Agent(messages, sys.stdin)
    # The agent may be gone by now, so a last message that can't be sent is not an error.
    try:
        try:
            if args.check_only:
                check_files(args.model, args.dataset)
                warnings = []
            else:
                warnings = scan(args, agent)
        except Stopped:
            with contextlib.suppress(OSError):
                agent.tell("stopped")
        except Exception as exc:
            logger.exception("Scan failed")
            with contextlib.suppress(OSError):
                agent.tell("error", reason=error_reason(exc))
            return 1
        else:
            with contextlib.suppress(OSError):
                agent.tell("done", eval_warnings=warnings)
        return 0
    finally:
        with contextlib.suppress(OSError):  # flushes what a closed pipe never took
            messages.close()


if __name__ == "__main__":  # worker processes re-import this module
    sys.exit(main())
