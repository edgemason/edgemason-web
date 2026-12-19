from __future__ import annotations

from ipaddress import ip_network
import logging
from types import SimpleNamespace

import pytest


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _fake_request(
    peer: str | None,
    xff: str | None = None,
    *,
    limiter=None,
    rate_limit_enabled: bool = True,
):
    headers: dict[str, str] = {}
    if xff is not None:
        headers["x-forwarded-for"] = xff
    client = SimpleNamespace(host=peer) if peer is not None else None
    settings = SimpleNamespace(rate_limit_enabled=rate_limit_enabled)
    state = SimpleNamespace(rate_limiter=limiter, settings=settings, request_id="req-test")
    app = SimpleNamespace(state=state)
    url = SimpleNamespace(path="/test")
    return SimpleNamespace(client=client, headers=headers, app=app, state=state, url=url)


def test_l1_limit_and_retry_after() -> None:
    from app.ratelimit.limiter import InMemorySlidingWindow

    clock = _FakeClock(10.0)
    lim = InMemorySlidingWindow(clock=clock)

    for _ in range(3):
        dec = lim.hit("k1", limit=3, window_s=60)
        assert dec.allowed is True
        assert dec.retry_after == 0

    blocked = lim.hit("k1", limit=3, window_s=60)
    assert blocked.allowed is False
    assert blocked.retry_after == 60

    clock.advance(19.4)  # now = 29.4, oldest = 10.0 -> 10 + 60 - 29.4 = 40.6 -> ceil = 41
    blocked2 = lim.hit("k1", limit=3, window_s=60)
    assert blocked2.allowed is False
    assert blocked2.retry_after == 41


def test_l2_sliding_window_not_fixed() -> None:
    from app.ratelimit.limiter import InMemorySlidingWindow

    clock = _FakeClock(59.0)
    lim = InMemorySlidingWindow(clock=clock)

    for _ in range(5):
        assert lim.hit("k1", limit=5, window_s=60).allowed is True

    clock.now = 61.0
    blocked = lim.hit("k1", limit=5, window_s=60)
    assert blocked.allowed is False
    assert blocked.retry_after == 58  # ceil(59 + 60 - 61)

    clock.now = 119.1
    assert lim.hit("k1", limit=5, window_s=60).allowed is True


def test_l3_peek_and_add() -> None:
    from app.ratelimit.limiter import InMemorySlidingWindow

    clock = _FakeClock(0.0)
    lim = InMemorySlidingWindow(clock=clock)

    for _ in range(10):
        assert lim.peek("k1", limit=2, window_s=60).allowed is True

    lim.add("k1", window_s=60)
    assert lim.peek("k1", limit=2, window_s=60).allowed is True

    lim.add("k1", window_s=60)
    lim.add("k1", window_s=60)  # add counts even past limit
    dec = lim.peek("k1", limit=2, window_s=60)
    assert dec.allowed is False
    assert dec.retry_after == 60


def test_l4_keys_are_independent() -> None:
    from app.ratelimit.limiter import InMemorySlidingWindow

    clock = _FakeClock(0.0)
    lim = InMemorySlidingWindow(clock=clock)

    assert lim.hit("a", limit=1, window_s=60).allowed is True
    assert lim.hit("a", limit=1, window_s=60).allowed is False
    assert lim.hit("b", limit=1, window_s=60).allowed is True


def test_l5_max_keys_lru_eviction() -> None:
    from app.ratelimit.limiter import InMemorySlidingWindow

    clock = _FakeClock(0.0)
    lim = InMemorySlidingWindow(max_keys=3, clock=clock)

    assert lim.hit("k1", limit=1, window_s=60).allowed is True
    assert lim.hit("k2", limit=1, window_s=60).allowed is True
    assert lim.hit("k3", limit=1, window_s=60).allowed is True
    # Touch k1 so k2 becomes the least recently used.
    assert lim.peek("k1", limit=1, window_s=60).allowed is False

    assert lim.hit("k4", limit=1, window_s=60).allowed is True
    assert len(lim._entries) <= 3  # noqa: SLF001
    # k2 was evicted, so hitting k2 again is allowed.
    assert lim.hit("k2", limit=1, window_s=60).allowed is True


def test_l6_fail_open_on_limiter_exception(caplog: pytest.LogCaptureFixture) -> None:
    from app.ratelimit.guard import check

    class _BrokenLimiter:
        def hit(self, key: str, limit: int, window_s: int):
            raise RuntimeError("boom")

        def peek(self, key: str, limit: int, window_s: int):
            raise RuntimeError("boom")

        def add(self, key: str, window_s: int) -> None:
            raise RuntimeError("boom")

        def reset(self) -> None:
            pass

    req = _fake_request("1.2.3.4", limiter=_BrokenLimiter(), rate_limit_enabled=True)
    with caplog.at_level(logging.ERROR):
        dec = check(req, "device_code", "ip", "1.2.3.4", "ip:device_code:1.2.3.4", 10, 3600)

    assert dec.allowed is True
    assert any(
        rec.levelno == logging.ERROR and "device_code" in rec.getMessage()
        for rec in caplog.records
    )


def test_l7_master_switch_off() -> None:
    from app.ratelimit.guard import check

    class _SpyLimiter:
        def __init__(self) -> None:
            self.called = False

        def hit(self, key: str, limit: int, window_s: int):
            self.called = True
            raise AssertionError("limiter should not be called when disabled")

        def peek(self, key: str, limit: int, window_s: int):
            self.called = True
            raise AssertionError("limiter should not be called when disabled")

        def add(self, key: str, window_s: int) -> None:
            self.called = True

        def reset(self) -> None:
            pass

    spy = _SpyLimiter()
    req = _fake_request("1.2.3.4", limiter=spy, rate_limit_enabled=False)
    dec = check(req, "device_code", "ip", "1.2.3.4", "ip:device_code:1.2.3.4", 10, 3600)
    assert dec.allowed is True
    assert spy.called is False


def test_l8_client_ip_untrusted_ignores_xff() -> None:
    from app.ratelimit.client_ip import client_ip

    trusted = [ip_network("127.0.0.1/32")]
    req = _fake_request("203.0.113.5", xff="198.51.100.1, 10.0.0.1")
    assert client_ip(req, trusted) == "203.0.113.5"

    req_no_client = _fake_request(None, xff="198.51.100.1")
    assert client_ip(req_no_client, trusted) == "unknown"


def test_l9_client_ip_trusted_walks_right_to_left() -> None:
    from app.ratelimit.client_ip import client_ip

    trusted = [ip_network("127.0.0.1/32"), ip_network("10.0.0.0/8")]

    req = _fake_request("127.0.0.1", xff="198.51.100.1, not-an-ip, 203.0.113.9, 10.1.2.3")
    assert client_ip(req, trusted) == "203.0.113.9"

    req_all_trusted_or_bad = _fake_request("127.0.0.1", xff="garbage, 10.0.0.2, 127.0.0.1")
    assert client_ip(req_all_trusted_or_bad, trusted) == "127.0.0.1"
