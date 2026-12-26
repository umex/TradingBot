"""
Build, start and stop strategies from plain configuration dicts.

A strategy config looks like this (the same fields the GUI workspace stores,
with its "SYMBOL_Exchange" contract string split into two keys):

    {
        "strategy_type": "Breakout",
        "exchange": "Binance",          # or "Alpaca", with symbols like "BTC/USD"
        "symbol": "BTCUSDT",
        "timeframe": "1m",
        "balance_pct": 5,
        "take_profit": 2,
        "stop_loss": 1,
        "params": {"min_volume": 10},
    }

Any front end (the GUI, a CLI, a backtester) builds strategies through here,
so validation and startup happen the same way everywhere.
"""

import math
from typing import Any, Dict, Hashable, Mapping

from engine.strategies import TF_EQUIV, BreakoutStrategy, Strategy, TechnicalStrategy

STRATEGY_CLASSES = {
    "Technical": TechnicalStrategy,
    "Breakout": BreakoutStrategy,
}

# Extra parameters each strategy type requires, with the type to coerce them to
STRATEGY_PARAMS = {
    "Technical": {"rsi_length": int, "ema_fast": int, "ema_slow": int, "ema_signal": int},
    "Breakout": {"min_volume": float},
}

BASE_PARAMS = ("balance_pct", "take_profit", "stop_loss")

# Websocket channels a running strategy needs, per exchange: trades build the candles, quotes give the PnL
LIVE_CHANNELS = {
    "Binance": ("aggTrade", "bookTicker"),
    "Alpaca": ("trades", "quotes"),
}


class StrategyConfigError(ValueError):
    """The config cannot be turned into a strategy (unknown or missing values)."""


class StrategyStartError(RuntimeError):
    """The strategy was built but could not be started (e.g. no historical data)."""


def build_strategy(config: Mapping[str, Any], clients: Mapping[str, Any]) -> Strategy:
    """
    Validate a strategy config and return a configured, not yet running strategy.
    :param config: Strategy config dict, see the module docstring.
    :param clients: Exchange clients by exchange name, e.g. {"Binance": BinanceFuturesClient(...),
        "Alpaca": AlpacaClient(...)}.
    :raises StrategyConfigError: When a value is unknown, missing or out of range.
    """

    strategy_type = config.get("strategy_type")
    if strategy_type not in STRATEGY_CLASSES:
        raise StrategyConfigError(f"Unknown strategy type {strategy_type!r}")

    exchange = config.get("exchange")
    if exchange not in clients:
        raise StrategyConfigError(f"Unknown exchange {exchange!r}")
    client = clients[exchange]

    symbol = config.get("symbol")
    if symbol not in client.contracts:
        raise StrategyConfigError(f"Unknown symbol {symbol!r} on {exchange}")
    contract = client.contracts[symbol]

    timeframe = config.get("timeframe")
    if timeframe not in TF_EQUIV:
        raise StrategyConfigError(f"Unsupported timeframe {timeframe!r}")

    base_values: Dict[str, float] = {}
    for name in BASE_PARAMS:
        base_values[name] = _coerce(name, config.get(name), float)
    # At 0 or below, the exit level is at or past the entry price, so the trade would close on the next tick.
    # balance_pct has its own check, with its limit, in engine/guardrails.py
    for name in ("take_profit", "stop_loss"):
        if base_values[name] <= 0:
            raise StrategyConfigError(f"{name} must be above 0, not {base_values[name]:g}")

    raw_params = config.get("params") or {}
    if not isinstance(raw_params, Mapping):
        raise StrategyConfigError(f"params must be a mapping of names to values, not {raw_params!r}")
    params: Dict[str, Any] = {}
    for name, data_type in STRATEGY_PARAMS[strategy_type].items():
        params[name] = _coerce(name, raw_params.get(name), data_type)

    return STRATEGY_CLASSES[strategy_type](client, contract, exchange, timeframe, base_values["balance_pct"],
                                           base_values["take_profit"], base_values["stop_loss"], params)


def _coerce(name: str, value: Any, data_type: type) -> Any:
    """
    Convert a parameter value (a number, or the text of a GUI entry box or a CLI flag) to its type. nan and
    infinity are refused: every comparison with nan is false, so a nan stop loss would never trigger, and neither
    value exists in JSON.
    """
    if value is None:
        raise StrategyConfigError(f"Missing {name} parameter")
    try:
        number = data_type(value)
    except (TypeError, ValueError, OverflowError):  # OverflowError: int(infinity)
        raise StrategyConfigError(f"{name} must be a{'n' if data_type is int else ''} {data_type.__name__}, "
                                  f"not {value!r}") from None
    if not math.isfinite(number):
        raise StrategyConfigError(f"{name} must be a finite number, not {value!r}")
    return number


def start_strategy(strategy: Strategy, key: Hashable) -> None:
    """
    Load historical candles, subscribe to the live streams and register the
    strategy with its client so incoming trades reach it.
    :param key: Identifier for the strategy in client.strategies (the GUI uses its row index).
    :raises StrategyStartError: When no historical candles could be retrieved.
    """

    client = strategy.client

    # One blocking REST call; fine for a single strategy start
    candles = client.get_historical_candles(strategy.contract, strategy.tf)
    if len(candles) == 0:
        raise StrategyStartError(f"No historical data retrieved for {strategy.contract.symbol}")
    strategy.candles = candles

    # Evaluate once on the history so a broken configuration fails now rather than on the first live candle
    strategy._check_signal()

    # Bitmex subscribes to all instruments when its websocket opens; the others subscribe per symbol
    for channel in LIVE_CHANNELS.get(strategy.exchange, ()):
        client.subscribe_channel([strategy.contract], channel)

    client.strategies[key] = strategy


def stop_strategy(client: Any, key: Hashable) -> None:
    """Unregister a running strategy so it stops receiving trades."""
    del client.strategies[key]
