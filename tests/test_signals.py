import pandas as pd
import pytest

from engine.signals import CANDLE_COLUMNS, breakout_signal, candles_to_df, technical_indicators, technical_signal
from tests.helpers import FALL, LONG_SETUP, SHORT_SETUP, make_candles

PARAMS = (14, 12, 26, 9)  # rsi_length, ema_fast, ema_slow, ema_signal


def frame(closes):
    """A candle DataFrame where every candle has the same open, high, low and close."""
    return candles_to_df(make_candles(closes))


def bars(*rows):
    """A candle DataFrame from (high, low, close, volume) rows."""
    return pd.DataFrame([(i, close, high, low, close, volume) for i, (high, low, close, volume) in enumerate(rows)],
                        columns=CANDLE_COLUMNS)


class TestCandlesToDf:
    def test_columns_and_values(self):
        df = candles_to_df(make_candles([1.0, 2.0]))

        assert list(df.columns) == CANDLE_COLUMNS
        assert df["close"].tolist() == [1.0, 2.0]

    def test_empty(self):
        assert candles_to_df([]).empty


class TestTechnicalSignal:
    def test_long_when_oversold_and_macd_crosses_up(self):
        df = frame(LONG_SETUP + [0.0])
        rsi_value, macd_value, signal_value = technical_indicators(df, *PARAMS)

        assert rsi_value < 30 and macd_value > signal_value
        assert technical_signal(df, *PARAMS) == 1

    def test_short_when_overbought_and_macd_crosses_down(self):
        df = frame(SHORT_SETUP + [0.0])
        rsi_value, macd_value, signal_value = technical_indicators(df, *PARAMS)

        assert rsi_value > 70 and macd_value < signal_value
        assert technical_signal(df, *PARAMS) == -1

    def test_no_signal_while_macd_still_falls_under_its_signal(self):
        # Oversold, but without the bounce MACD is still below the signal line
        assert technical_signal(frame(FALL + [0.0]), *PARAMS) == 0

    def test_no_signal_on_flat_prices(self):
        assert technical_signal(frame([100.0] * 60), *PARAMS) == 0

    @pytest.mark.parametrize("last_close", [0.0, 1.0, 10_000.0])
    def test_reads_the_candle_before_the_last(self, last_close):
        # The last row is the candle still forming, so its price must not change the signal
        assert technical_signal(frame(LONG_SETUP + [last_close]), *PARAMS) == 1


class TestBreakoutSignal:
    MIN_VOLUME = 10

    def test_long_when_close_breaks_previous_high(self):
        assert breakout_signal(bars((105, 95, 100, 1), (110, 100, 106, 11)), self.MIN_VOLUME) == 1

    def test_short_when_close_breaks_previous_low(self):
        assert breakout_signal(bars((105, 95, 100, 1), (100, 90, 94, 11)), self.MIN_VOLUME) == -1

    def test_no_signal_inside_previous_range(self):
        assert breakout_signal(bars((105, 95, 100, 1), (106, 94, 104, 50)), self.MIN_VOLUME) == 0

    @pytest.mark.parametrize("volume", [0, 9.9, 10])
    def test_no_signal_without_more_than_min_volume(self, volume):
        assert breakout_signal(bars((105, 95, 100, 1), (110, 100, 106, volume)), self.MIN_VOLUME) == 0

    def test_close_equal_to_previous_high_is_not_a_breakout(self):
        assert breakout_signal(bars((105, 95, 100, 1), (106, 100, 105, 50)), self.MIN_VOLUME) == 0

    def test_only_the_last_two_rows_matter(self):
        older = [(1_000, 1, 500, 99)] * 5

        assert breakout_signal(bars(*older, (105, 95, 100, 1), (110, 100, 106, 11)), self.MIN_VOLUME) == 1
