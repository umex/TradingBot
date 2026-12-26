import pytest

from engine.factory import StrategyConfigError, StrategyStartError, build_strategy, start_strategy, stop_strategy
from engine.strategies import BreakoutStrategy, TechnicalStrategy
from tests.helpers import make_candles


def config(**overrides):
    base = {"strategy_type": "Breakout", "exchange": "Binance", "symbol": "BTCUSDT", "timeframe": "1m",
            "balance_pct": 5, "take_profit": 2, "stop_loss": 1, "params": {"min_volume": 10}}
    return {**base, **overrides}


def build(client, **overrides):
    return build_strategy(config(**overrides), {"Binance": client})


class TestBuildStrategy:
    def test_breakout(self, client):
        strategy = build(client)

        assert isinstance(strategy, BreakoutStrategy)
        assert (strategy.contract.symbol, strategy.tf, strategy.balance_pct, strategy.take_profit,
                strategy.stop_loss) == ("BTCUSDT", "1m", 5.0, 2.0, 1.0)
        assert strategy._min_volume == 10.0

    def test_technical(self, client):
        params = {"rsi_length": 14, "ema_fast": 12, "ema_slow": 26, "ema_signal": 9}
        strategy = build(client, strategy_type="Technical", params=params)

        assert isinstance(strategy, TechnicalStrategy)
        assert (strategy._rsi_length, strategy._ema_fast, strategy._ema_slow, strategy._ema_signal) == (14, 12, 26, 9)

    def test_coerces_text_values(self, client):
        # The GUI hands over the text of its entry boxes
        strategy = build(client, balance_pct="5", take_profit="2.5", params={"min_volume": "10"})

        assert (strategy.balance_pct, strategy.take_profit, strategy._min_volume) == (5.0, 2.5, 10.0)

    @pytest.mark.parametrize("overrides, message", [
        ({"strategy_type": "Scalper"}, "Unknown strategy type 'Scalper'"),
        ({"exchange": "Kraken"}, "Unknown exchange 'Kraken'"),
        ({"symbol": "DOGEUSDT"}, "Unknown symbol 'DOGEUSDT' on Binance"),
        ({"timeframe": "1D"}, "Unsupported timeframe '1D'"),
        ({"stop_loss": None}, "Missing stop_loss parameter"),
        ({"params": {}}, "Missing min_volume parameter"),
        ({"params": None}, "Missing min_volume parameter"),
        ({"balance_pct": "five"}, "balance_pct must be a float, not 'five'"),
        ({"params": {"min_volume": "lots"}}, "min_volume must be a float, not 'lots'"),
        ({"params": {"min_volume": [10]}}, "min_volume must be a float, not \\[10\\]"),
        ({"params": [10]}, "params must be a mapping of names to values, not \\[10\\]"),
        ({"strategy_type": "Technical", "params": {"rsi_length": "14.5", "ema_fast": 12, "ema_slow": 26,
                                                   "ema_signal": 9}}, "rsi_length must be an int, not '14.5'"),
        ({"take_profit": 0}, "take_profit must be above 0, not 0"),
        ({"take_profit": -2}, "take_profit must be above 0, not -2"),
        ({"stop_loss": 0}, "stop_loss must be above 0, not 0"),
        ({"stop_loss": "-1.5"}, "stop_loss must be above 0, not -1.5"),
        ({"stop_loss": "nan"}, "stop_loss must be a finite number, not 'nan'"),
        ({"take_profit": float("inf")}, "take_profit must be a finite number, not inf"),
        ({"balance_pct": float("nan")}, "balance_pct must be a finite number, not nan"),
        ({"params": {"min_volume": float("nan")}}, "min_volume must be a finite number, not nan"),
        ({"strategy_type": "Technical", "params": {"rsi_length": float("inf"), "ema_fast": 12, "ema_slow": 26,
                                                   "ema_signal": 9}}, "rsi_length must be an int, not inf"),
    ])
    def test_rejects_bad_config(self, client, overrides, message):
        with pytest.raises(StrategyConfigError, match=f"^{message}$"):
            build(client, **overrides)

    def test_missing_base_value(self, client):
        cfg = config()
        del cfg["take_profit"]

        with pytest.raises(StrategyConfigError, match="Missing take_profit parameter"):
            build_strategy(cfg, {"Binance": client})


class TestStartStop:
    def test_start_loads_history_subscribes_and_registers(self, client):
        client.historical = make_candles([100.0, 101.0, 102.0])
        strategy = build(client)

        start_strategy(strategy, key=7)

        assert [c.close for c in strategy.candles] == [100.0, 101.0, 102.0]
        assert client.subscriptions == [(("BTCUSDT",), "aggTrade"), (("BTCUSDT",), "bookTicker")]
        assert client.strategies == {7: strategy}

    def test_start_without_history_fails_and_registers_nothing(self, client):
        strategy = build(client)

        with pytest.raises(StrategyStartError, match="No historical data retrieved for BTCUSDT"):
            start_strategy(strategy, key=7)

        assert client.strategies == {}
        assert client.subscriptions == []

    def test_stop_unregisters(self, client):
        client.historical = make_candles([100.0, 101.0])
        strategy = build(client)
        start_strategy(strategy, key="a")

        stop_strategy(client, "a")

        assert client.strategies == {}
