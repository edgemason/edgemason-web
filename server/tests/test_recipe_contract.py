"""L4 (spec §5.2): the server's recipe list and preprocessing modes equal the pipeline's.

Both are read from the source, so the test needs neither the pipeline's
environment nor to know which server module holds the list.
"""

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_APP = REPO_ROOT / "server" / "app"
PIPELINE = REPO_ROOT / "agent" / "assets" / "pipeline" / "edgemason_pipeline"


def literal_lists(package: Path, name: str) -> dict[str, list[str]]:
    """Every top-level literal list or tuple called `name` under package, by file."""
    found = {}
    for path in package.rglob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            else:
                continue
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                found[str(path.relative_to(REPO_ROOT))] = list(ast.literal_eval(value))
    return found


@pytest.mark.parametrize("name", ["MENU", "VALID_PREPROCESS_MODES"])
def test_server_and_pipeline_lists_are_equal(name: str) -> None:
    server, pipeline = literal_lists(SERVER_APP, name), literal_lists(PIPELINE, name)

    assert len(server) == 1, f"expected one server list, found {server}"
    assert len(pipeline) == 1, f"expected one pipeline list, found {pipeline}"
    assert list(server.values()) == list(pipeline.values())
