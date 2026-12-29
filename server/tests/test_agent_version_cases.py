"""The cases the computer agent and the server must read and compare alike."""

import json
from pathlib import Path

import pytest

from app.agent_version import AGENT_VERSION_HEADER, is_older, reported_version

CASES = json.loads(
    (Path(__file__).parents[2] / "contracts" / "agent_version_cases.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CASES["comparisons"], ids=lambda case: f"{case['version']}<{case['than']}")
def test_versions_are_compared_alike(case: dict) -> None:
    version = reported_version({AGENT_VERSION_HEADER: case["version"]})

    assert version == case["version"]
    assert is_older(version, than=case["than"]) is case["older"]


@pytest.mark.parametrize("value", CASES["not_versions"])
def test_what_is_not_a_version_is_ignored(value: str) -> None:
    assert reported_version({AGENT_VERSION_HEADER: value}) is None
