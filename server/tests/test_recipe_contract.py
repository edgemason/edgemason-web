"""L4 (spec §5.2): the server's recipe list and preprocessing modes equal the pipeline's.

So does the order of the recipes, which the server uses for build progress. The
website's copy of the Pi's number of attempts is checked here too.

Both are read from the source, so the test needs neither the pipeline's
environment nor to know which server module holds the list.
"""

import ast
from pathlib import Path
import re

import pytest

from app.routes.work import MAX_CANDIDATE_RETRIES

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


def test_server_prefers_recipes_in_the_order_the_pipeline_builds_them() -> None:
    server = literal_lists(SERVER_APP, "PREFERENCE_ORDER")
    pipeline = literal_lists(PIPELINE, "EXECUTION_ORDER")

    assert len(server) == 1 and len(pipeline) == 1, f"found {server} and {pipeline}"
    assert list(server.values()) == list(pipeline.values())


def test_website_names_the_number_of_attempts_the_server_makes() -> None:
    names = (REPO_ROOT / "web" / "src" / "lib" / "names.ts").read_text(encoding="utf-8")

    assert re.findall(r"stopped responding (\d+) times", names) == [str(MAX_CANDIDATE_RETRIES + 1)]
