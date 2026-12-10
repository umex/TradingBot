import math

import pandas as pd
import pytest

from engine.signals import macd, rsi


def reference_ema(values, span):
    """pandas ewm(span=...).mean() with adjust=True, written out: a weighted mean with weights (1 - alpha)^age."""
    alpha = 2 / (span + 1)
    out = []
    for t in range(len(values)):
        weights = [(1 - alpha) ** age for age in range(t + 1)]
        out.append(sum(w * values[t - age] for age, w in enumerate(weights)) / sum(weights))
    return out


class TestRsi:
    def test_hand_computed_values(self):
        # closes 10, 11, 12, 11, 13 -> deltas +1, +1, -1, +2
        # length 2 -> com 1 -> alpha 0.5, weights 1, 0.5, 0.25, ...
        #   avg gain: 1, 1, 0.75/1.75, 2.375/1.875     avg loss: 0, 0, 1/1.75, 0.5/1.875
        #   RS:       -, inf, 0.75, 4.75               RSI: -, 100, 42.86, 82.61
        result = rsi(pd.Series([10, 11, 12, 11, 13.0]), length=2)

        assert math.isnan(result.iloc[0])  # min_periods: not enough deltas yet
        assert result.iloc[1:].tolist() == [100.0, 42.86, 82.61]

    def test_is_one_shorter_than_closes(self):
        assert len(rsi(pd.Series(range(30), dtype=float), 14)) == 29

    def test_only_gains_is_100_and_only_losses_is_0(self):
        assert rsi(pd.Series(range(30), dtype=float), 14).iloc[-1] == 100
        assert rsi(pd.Series(range(30, 0, -1), dtype=float), 14).iloc[-1] == 0

    def test_stays_between_0_and_100(self):
        closes = pd.Series([100 + 5 * math.sin(i / 3) + (i % 7) for i in range(200)], dtype=float)
        values = rsi(closes, 14).dropna()

        assert values.between(0, 100).all()


class TestMacd:
    CLOSES = [10, 12, 11, 13, 15, 14, 16, 18, 17, 19.0]

    def test_matches_reference_ema(self):
        macd_line, signal_line = macd(pd.Series(self.CLOSES), fast=3, slow=6, signal=4)

        expected_line = [f - s for f, s in zip(reference_ema(self.CLOSES, 3), reference_ema(self.CLOSES, 6))]
        expected_signal = reference_ema(expected_line, 4)

        assert macd_line.tolist() == pytest.approx(expected_line)
        assert signal_line.tolist() == pytest.approx(expected_signal)

    def test_flat_prices_give_zero(self):
        macd_line, signal_line = macd(pd.Series([50.0] * 40), 12, 26, 9)

        assert macd_line.abs().max() == pytest.approx(0)
        assert signal_line.abs().max() == pytest.approx(0)

    def test_rising_prices_give_positive_macd(self):
        macd_line, _ = macd(pd.Series(range(1, 60), dtype=float), 12, 26, 9)

        assert (macd_line.iloc[1:] > 0).all()
