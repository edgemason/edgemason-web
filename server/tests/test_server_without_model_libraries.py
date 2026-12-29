"""Spec P10 §5.7 and §15: the server runs without the model libraries.

A child process refuses those imports, so the test means the same thing whether or
not they happen to be installed.
"""

from pathlib import Path
import subprocess
import sys

import pytest

SERVER_ROOT = Path(__file__).resolve().parents[1]

START_WITHOUT_THEM = """
import asyncio, sys

class Refuse:
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in {"onnx", "onnxruntime", "numpy", "PIL"}:
            raise ImportError("the server must not import " + name)

sys.meta_path.insert(0, Refuse())

from app.main import create_app

async def main():
    app = create_app()
    async with app.router.lifespan_context(app):
        print("started")

asyncio.run(main())
"""


def test_the_server_starts_without_the_model_libraries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path))

    result = subprocess.run(
        [sys.executable, "-c", START_WITHOUT_THEM],
        cwd=SERVER_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "started" in result.stdout
