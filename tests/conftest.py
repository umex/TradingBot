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


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    """Keep the daemon's token file (and anything else under the config folder) out of the real home folder."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("TRADINGBOT_API_TOKEN", raising=False)
    return tmp_path / "config"
