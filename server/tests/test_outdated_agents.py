"""The website says when an agent is older than the version the server expects."""

from httpx import AsyncClient
import pytest

from tests.job_seed import auth
from tests.test_receive_results import Computer, Pi, start_test

HEADER = "EdgeMason-Agent-Version"
# The release the server expects, written out so that a wrong comparison cannot agree with itself.
EXPECTED = "0.1.0"


async def outdated(client: AsyncClient, job_id: int) -> list[dict]:
    resp = await client.get(f"/api/v1/jobs/{job_id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["expected_agent_version"] == EXPECTED
    return resp.json()["outdated_agents"]


async def computer_checks_in(computer: Computer, version: str | None) -> None:
    headers = auth(computer.token) | ({} if version is None else {HEADER: version})
    resp = await computer.client.post(
        f"{computer.url}/progress", json={"step": "validating"}, headers=headers
    )
    assert resp.status_code == 200, resp.text


async def pi_checks_for_work(pi: Pi, version: str | None) -> None:
    headers = auth(pi.token) | ({} if version is None else {HEADER: version})
    resp = await pi.client.get(f"/api/v1/devices/{pi.device_id}/work", headers=headers)
    assert resp.status_code in (200, 204), resp.text


@pytest.mark.asyncio
async def test_an_older_computer_agent_and_an_older_pi_agent_are_named(client: AsyncClient) -> None:
    computer, pi = await start_test(client)
    assert await outdated(client, computer.job_id) == []

    await computer_checks_in(computer, "0.0.9")
    assert await outdated(client, computer.job_id) == [{"agent": "computer", "version": "0.0.9"}]

    await pi_checks_for_work(pi, "0.0.8")
    assert await outdated(client, computer.job_id) == [
        {"agent": "computer", "version": "0.0.9"},
        {"agent": "pi", "version": "0.0.8"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [EXPECTED, "0.1", "0.1.1", "0.10.0", "1.0.0", "dev", "9" * 5000, None])
async def test_only_a_version_known_to_be_older_is_reported(client: AsyncClient, version: str | None) -> None:
    computer, pi = await start_test(client)

    await computer_checks_in(computer, version)
    await pi_checks_for_work(pi, version)

    assert await outdated(client, computer.job_id) == []


@pytest.mark.asyncio
async def test_an_updated_agent_clears_the_notice_on_earlier_tests(client: AsyncClient) -> None:
    computer, pi = await start_test(client)
    await computer_checks_in(computer, "0.0.9")
    await pi_checks_for_work(pi, "0.0.9")

    await computer_checks_in(computer, EXPECTED)
    await pi_checks_for_work(pi, EXPECTED)

    assert await outdated(client, computer.job_id) == []


@pytest.mark.asyncio
async def test_the_computer_agent_is_told_the_expected_version(client: AsyncClient) -> None:
    computer, _ = await start_test(client)

    assert (await computer.job())["expected_agent_version"] == EXPECTED
