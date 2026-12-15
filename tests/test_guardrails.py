"""
The limits BotService enforces on every strategy start (engine/guardrails.py).
"""

from pathlib import Path

import pytest

import cli
from engine.connectors import alpaca
from engine.connectors.alpaca import AlpacaClient
from engine.connectors.binance_futures import BinanceFuturesClient
from engine.factory import StrategyConfigError
from engine.guardrails import GuardrailError, Limits
from engine.service import BotService
from tests.helpers import FakeExchange, spec


def service_with(limits=None, **exchanges):
    exchanges = exchanges or {"Fake": FakeExchange()}
    return BotService({name: e.entry() for name, e in exchanges.items()}, ws_timeout_s=0, limits=limits), exchanges


class TestLimitsFromEnvironment:
    def test_defaults(self):
        assert Limits.from_env({}) == Limits(max_balance_pct=10, max_strategies=5)

    def test_overrides(self):
        limits = Limits.from_env({"TRADINGBOT_MAX_BALANCE_PCT": "2.5", "TRADINGBOT_MAX_STRATEGIES": "1"})

        assert limits == Limits(max_balance_pct=2.5, max_strategies=1)

    @pytest.mark.parametrize("variable, value", [
        ("TRADINGBOT_MAX_BALANCE_PCT", "ten"), ("TRADINGBOT_MAX_BALANCE_PCT", "0"),
        ("TRADINGBOT_MAX_BALANCE_PCT", "-5"), ("TRADINGBOT_MAX_BALANCE_PCT", "150"),
        ("TRADINGBOT_MAX_BALANCE_PCT", "nan"), ("TRADINGBOT_MAX_STRATEGIES", "0"),
        ("TRADINGBOT_MAX_STRATEGIES", "2.5"), ("TRADINGBOT_MAX_STRATEGIES", "many"),
    ])
    def test_invalid_values_are_refused(self, variable, value):
        with pytest.raises(GuardrailError, match=f"^{variable} must be .*not '{value}'$"):
            Limits.from_env({variable: value})

    def test_service_reads_the_environment(self, monkeypatch):
        monkeypatch.setenv("TRADINGBOT_MAX_BALANCE_PCT", "2")
        service, _ = service_with()

        with pytest.raises(GuardrailError, match="balance_pct 5 is over the limit of 2 %"):
            service.start_strategy(spec(balance_pct=5))

    def test_cli_reports_a_bad_value_instead_of_crashing(self, monkeypatch, caplog):
        monkeypatch.setenv("TRADINGBOT_MAX_STRATEGIES", "lots")
        args = cli.parse_args(["run", str(Path(cli.__file__).parent / "config.example.toml")])

        assert cli.run_headless(args) == 1
        assert "TRADINGBOT_MAX_STRATEGIES must be a whole number" in caplog.text


class TestPaperOnly:
    def test_a_live_client_is_refused_and_closed(self):
        class LiveExchange(FakeExchange):
            def connect(self, key, secret):
                client = super().connect(key, secret)
                client.paper = False
                return client

        service, exchanges = service_with(Fake=LiveExchange())

        with pytest.raises(GuardrailError, match="^The Fake client is not on a paper or testnet account"):
            service.start_strategy(spec())

        assert exchanges["Fake"].clients[0].ws.closed
        assert service.list_strategies() == []

    def test_a_client_that_does_not_say_is_refused(self):
        class SilentExchange(FakeExchange):
            def connect(self, key, secret):
                client = super().connect(key, secret)
                client.paper = None
                return client

        service, _ = service_with(Fake=SilentExchange())

        with pytest.raises(GuardrailError):
            service.start_strategy(spec())

    @pytest.mark.parametrize("url, paper", [(alpaca.PAPER_TRADING_URL, True), (alpaca.LIVE_TRADING_URL, False)])
    def test_alpaca_reports_its_account(self, url, paper):
        client = AlpacaClient.__new__(AlpacaClient)
        client._trading_url = url

        assert client.paper is paper

    @pytest.mark.parametrize("url, paper", [("https://testnet.binancefuture.com", True),
                                            ("https://testnet.binance.vision", True),
                                            ("https://fapi.binance.com", False), ("https://api.binance.com", False)])
    def test_binance_reports_its_account(self, url, paper):
        client = BinanceFuturesClient.__new__(BinanceFuturesClient)
        client._base_url = url

        assert client.paper is paper


class TestBalancePct:
    def test_up_to_the_limit_is_allowed(self):
        service, _ = service_with(Limits(max_balance_pct=10))

        assert service.start_strategy(spec(balance_pct=10)) == 1

    def test_over_the_limit_starts_nothing(self):
        service, exchanges = service_with(Limits(max_balance_pct=10))

        with pytest.raises(GuardrailError, match=r"^balance_pct 10.5 is over the limit of 10 % per strategy "
                                                 r"\(limit: TRADINGBOT_MAX_BALANCE_PCT\)$"):
            service.start_strategies([spec(balance_pct=5), spec(balance_pct=10.5)])

        assert service.list_strategies() == []
        assert exchanges["Fake"].clients[0].strategies == {}

    @pytest.mark.parametrize("value", [0, -1])
    def test_must_be_positive(self, value):
        service, _ = service_with()

        with pytest.raises(StrategyConfigError, match="^balance_pct must be above 0") as exc:
            service.start_strategy(spec(balance_pct=value))

        assert not isinstance(exc.value, GuardrailError)  # A plain bad value, not a limit


class TestMaxStrategies:
    def test_counts_running_strategies_only(self):
        service, _ = service_with(Limits(max_strategies=2))
        service.start_strategies([spec(), spec()])

        with pytest.raises(GuardrailError, match=r"^2 of at most 2 strategies are running, so 1 more can't start"):
            service.start_strategy(spec())

        service.stop_strategy(1)
        assert service.start_strategy(spec()) == 3

    def test_a_batch_over_the_limit_is_refused_before_connecting(self):
        service, exchanges = service_with(Limits(max_strategies=2))

        with pytest.raises(GuardrailError):
            service.start_strategies([spec(), spec(), spec()])

        assert exchanges["Fake"].clients == []


def test_strategy_types_show_the_limits():
    service, _ = service_with(Limits(max_balance_pct=3, max_strategies=2))

    assert service.strategy_types()["limits"] == {"paper_only": True, "max_balance_pct": 3, "max_strategies": 2}
