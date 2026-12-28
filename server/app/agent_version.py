"""The agent release this server expects, and how it compares with what agents report."""

import re

# The same release as the agent's AgentVersion; a test in agent/ keeps every copy equal.
EXPECTED_AGENT_VERSION = "0.1.0"

# Agents send their own version in this header.
AGENT_VERSION_HEADER = "EdgeMason-Agent-Version"

_VERSION_RE = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){0,3}")


def reported_version(headers) -> str | None:
    """The version an agent's request names, or None if it names none that can be compared."""
    value = headers.get(AGENT_VERSION_HEADER, "")
    return value if _VERSION_RE.fullmatch(value) else None


def _numbers(version: str) -> tuple[int, ...]:
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def is_older(version: str | None, than: str = EXPECTED_AGENT_VERSION) -> bool:
    """True only for a known version below ``than``, the expected one by default.

    The computer agent compares the same way; both follow contracts/agent_version_cases.json.
    """
    return version is not None and _numbers(version) < _numbers(than)
