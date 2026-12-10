from types import SimpleNamespace

import pytest

from tests.helpers import START_MS, FakeClient


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def frozen_time(monkeypatch):
    """Pin time.time() inside the strategy module so parse_trades doesn't warn about stale test trades."""
    clock = SimpleNamespace(now_ms=START_MS)
    monkeypatch.setattr("engine.strategies.time.time", lambda: clock.now_ms / 1000)
    return clock
