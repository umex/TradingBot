"""
Pure signal functions.

Every function here takes candle data and parameters and returns a value.
None of them touch a client, place orders, or keep state, so the live
strategies, a backtester and tests can all call the same code.

Signal convention: 1 = long, -1 = short, 0 = no signal.

The candle DataFrame passed in is exactly what the live strategy holds:
historical candles followed by the candle currently being built from the
trade stream, so the last row may still be forming. The row positions used
below (last row, second to last row) match the 2021 behaviour on purpose.
"""

from typing import List, Tuple

import pandas as pd

from engine.models import Candle

CANDLE_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]


def candles_to_df(candles: List[Candle]) -> pd.DataFrame:
    """Convert a list of Candle objects to a DataFrame with OHLCV columns."""
    return pd.DataFrame(
        [(c.timestamp, c.open, c.high, c.low, c.close, c.volume) for c in candles],
        columns=CANDLE_COLUMNS,
    )


def rsi(closes: pd.Series, length: int) -> pd.Series:
    """
    Relative Strength Index, using Wilder-style exponential smoothing.

    RSI = 100 - 100 / (1 + RS), where RS = average gain / average loss.
    The result is one element shorter than closes, because the first close
    has no previous value to diff against.
    """
    delta = closes.diff().dropna()

    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)

    avg_gain = gains.ewm(com=(length - 1), min_periods=length).mean()
    avg_loss = losses.ewm(com=(length - 1), min_periods=length).mean()

    rs = avg_gain / avg_loss

    return (100 - 100 / (1 + rs)).round(2)


def macd(closes: pd.Series, fast: int, slow: int, signal: int) -> Tuple[pd.Series, pd.Series]:
    """
    MACD line (fast EMA - slow EMA) and its signal line (EMA of the MACD line).
    """
    ema_fast = closes.ewm(span=fast).mean()
    ema_slow = closes.ewm(span=slow).mean()

    macd_line = ema_fast - ema_slow
    macd_signal = macd_line.ewm(span=signal).mean()

    return macd_line, macd_signal


def technical_indicators(candles: pd.DataFrame, rsi_length: int, ema_fast: int, ema_slow: int,
                         ema_signal: int) -> Tuple[float, float, float]:
    """
    RSI, MACD line and MACD signal for the second to last row, i.e. the
    previous candle rather than the one still forming.
    """
    closes = candles["close"]

    macd_line, macd_signal = macd(closes, ema_fast, ema_slow, ema_signal)

    return rsi(closes, rsi_length).iloc[-2], macd_line.iloc[-2], macd_signal.iloc[-2]


def technical_signal(candles: pd.DataFrame, rsi_length: int, ema_fast: int, ema_slow: int,
                     ema_signal: int) -> int:
    """
    Long when RSI is oversold (< 30) and MACD is above its signal line.
    Short when RSI is overbought (> 70) and MACD is below its signal line.
    """
    rsi_value, macd_value, signal_value = technical_indicators(candles, rsi_length, ema_fast, ema_slow, ema_signal)

    if rsi_value < 30 and macd_value > signal_value:
        return 1
    elif rsi_value > 70 and macd_value < signal_value:
        return -1
    else:
        return 0


def breakout_signal(candles: pd.DataFrame, min_volume: float) -> int:
    """
    Long when the last row closes above the previous row's high, short when
    it closes below the previous row's low; either way only if the last row's
    volume exceeds min_volume.
    """
    last = candles.iloc[-1]
    previous = candles.iloc[-2]

    if last["close"] > previous["high"] and last["volume"] > min_volume:
        return 1
    elif last["close"] < previous["low"] and last["volume"] > min_volume:
        return -1
    else:
        return 0
