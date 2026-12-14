import pytest

from engine.models import Trade
from engine.strategies import TF_EQUIV, Strategy, TechnicalStrategy
from tests.helpers import LONG_SETUP, MINUTE_MS, START_MS, make_candle, make_candles

TECHNICAL_PARAMS = {"rsi_length": 14, "ema_fast": 12, "ema_slow": 26, "ema_signal": 9}


def make_strategy(client, take_profit=2.0, stop_loss=1.0, timeframe="1m"):
    return Strategy(client, client.contracts["BTCUSDT"], "Binance", timeframe, 5.0, take_profit, stop_loss, "Test")


def open_trade(strategy, side, entry_price=100.0, quantity=0.5):
    trade = Trade({"time": START_MS, "entry_price": entry_price, "contract": strategy.contract, "strategy": "Test",
                   "side": side, "status": "open", "pnl": 0, "quantity": quantity, "entry_id": 1})
    strategy.trades.append(trade)
    strategy.ongoing_position = True
    return trade


def test_timeframes_map_to_seconds():
    assert TF_EQUIV == {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400,
                        "1d": 86400, "1w": 604800}


class TestParseTrades:
    """Building candles from the trade stream."""

    @pytest.fixture
    def strategy(self, client, frozen_time):
        strategy = make_strategy(client)
        strategy.candles = [make_candle(START_MS, close=100, open_=100, high=101, low=99, volume=5)]
        return strategy

    def trade(self, strategy, frozen_time, price, size, timestamp):
        frozen_time.now_ms = timestamp
        return strategy.parse_trades(price, size, timestamp)

    def test_trade_inside_the_candle_updates_it(self, strategy, frozen_time):
        assert self.trade(strategy, frozen_time, 102, 2, START_MS + 30_000) == "same_candle"
        assert self.trade(strategy, frozen_time, 98, 1, START_MS + 59_999) == "same_candle"

        candle = strategy.candles[-1]
        assert len(strategy.candles) == 1
        assert (candle.open, candle.high, candle.low, candle.close, candle.volume) == (100, 102, 98, 98, 8)

    def test_trade_in_the_next_interval_opens_a_candle(self, strategy, frozen_time):
        assert self.trade(strategy, frozen_time, 103, 1.5, START_MS + MINUTE_MS + 5) == "new_candle"

        candle = strategy.candles[-1]
        assert len(strategy.candles) == 2
        assert candle.timestamp == START_MS + MINUTE_MS  # Aligned to the interval, not to the trade
        assert (candle.open, candle.high, candle.low, candle.close, candle.volume) == (103, 103, 103, 103, 1.5)

    def test_gap_fills_missing_candles_with_the_last_close(self, strategy, frozen_time):
        assert self.trade(strategy, frozen_time, 104, 2, START_MS + 3 * MINUTE_MS + 10) == "new_candle"

        assert [c.timestamp for c in strategy.candles] == [START_MS + i * MINUTE_MS for i in range(4)]
        for filler in strategy.candles[1:3]:
            assert (filler.open, filler.high, filler.low, filler.close, filler.volume) == (100, 100, 100, 100, 0)
        assert (strategy.candles[-1].open, strategy.candles[-1].volume) == (104, 2)

    def test_interval_follows_the_timeframe(self, client, frozen_time):
        strategy = make_strategy(client, timeframe="5m")
        strategy.candles = [make_candle(START_MS, close=100)]

        assert self.trade(strategy, frozen_time, 101, 1, START_MS + 4 * MINUTE_MS) == "same_candle"
        assert self.trade(strategy, frozen_time, 101, 1, START_MS + 5 * MINUTE_MS) == "new_candle"


class TestTakeProfitStopLoss:
    """Exits checked on each trade that updates the current candle."""

    @pytest.fixture
    def strategy(self, client, frozen_time):
        strategy = make_strategy(client, take_profit=2.0, stop_loss=1.0)
        strategy.candles = [make_candle(START_MS, close=100)]
        return strategy

    def tick(self, strategy, price):
        return strategy.parse_trades(price, 1, START_MS + 1_000)

    @pytest.mark.parametrize("side, price, exit_side", [
        ("long", 102.0, "SELL"),   # take profit at +2%
        ("long", 99.0, "SELL"),    # stop loss at -1%
        ("short", 98.0, "BUY"),    # take profit at -2%
        ("short", 101.0, "BUY"),   # stop loss at +1%
    ])
    def test_exit_closes_the_trade(self, strategy, client, side, price, exit_side):
        trade = open_trade(strategy, side)

        self.tick(strategy, price)

        assert client.orders == [{"symbol": "BTCUSDT", "type": "MARKET", "quantity": 0.5, "side": exit_side}]
        assert trade.status == "closed"
        assert strategy.ongoing_position is False

    @pytest.mark.parametrize("side, price", [("long", 101.9), ("long", 99.1), ("short", 98.1), ("short", 100.9)])
    def test_no_exit_between_the_levels(self, strategy, client, side, price):
        trade = open_trade(strategy, side)

        self.tick(strategy, price)

        assert client.orders == []
        assert trade.status == "open"

    def test_waits_for_the_entry_fill_price(self, strategy, client):
        open_trade(strategy, "long", entry_price=None)  # Order placed, fill price not known yet

        self.tick(strategy, 50.0)

        assert client.orders == []

    def test_closed_trades_are_ignored(self, strategy, client):
        open_trade(strategy, "long").status = "closed"

        self.tick(strategy, 50.0)

        assert client.orders == []


class TestCloseTrade:
    """The exit used by take profit / stop loss and by stopping a strategy with its position closed."""

    @pytest.mark.parametrize("side, exit_side", [("long", "SELL"), ("short", "BUY")])
    def test_market_order_the_other_way(self, client, side, exit_side):
        strategy = make_strategy(client)
        trade = open_trade(strategy, side)

        assert strategy.close_trade(trade) is True

        assert client.orders == [{"symbol": "BTCUSDT", "type": "MARKET", "quantity": 0.5, "side": exit_side}]
        assert (trade.status, strategy.ongoing_position) == ("closed", False)

    def test_rejected_exit_leaves_the_trade_open(self, client):
        strategy = make_strategy(client)
        trade = open_trade(strategy, "long")
        client.place_order = lambda *args, **kwargs: None

        assert strategy.close_trade(trade) is False

        assert (trade.status, strategy.ongoing_position) == ("open", True)


class TestOpenPosition:
    def test_long_signal_buys_and_records_the_fill(self, client):
        strategy = make_strategy(client)
        strategy.candles = make_candles([100.0])

        strategy._open_position(1)

        assert client.orders == [{"symbol": "BTCUSDT", "type": "MARKET", "quantity": 0.5, "side": "buy"}]
        [trade] = strategy.trades
        assert (trade.side, trade.entry_price, trade.quantity, trade.status) == ("long", 100.0, 0.5, "open")
        assert strategy.ongoing_position is True

    def test_short_signal_sells(self, client):
        strategy = make_strategy(client)
        strategy.candles = make_candles([100.0])

        strategy._open_position(-1)

        assert client.orders[0]["side"] == "sell"
        assert strategy.trades[0].side == "short"

    def test_no_order_without_a_trade_size(self, client):
        client.trade_size = None  # e.g. the balance request failed
        strategy = make_strategy(client)
        strategy.candles = make_candles([100.0])

        strategy._open_position(1)

        assert client.orders == []
        assert strategy.trades == []


class TestTechnicalCheckTrade:
    @pytest.fixture
    def strategy(self, client):
        strategy = TechnicalStrategy(client, client.contracts["BTCUSDT"], "Binance", "1m", 5.0, 2.0, 1.0,
                                     TECHNICAL_PARAMS)
        strategy.candles = make_candles(LONG_SETUP + [LONG_SETUP[-1]])  # Last candle: the one just opened
        return strategy

    def test_enters_on_a_new_candle(self, strategy, client):
        strategy.check_trade("new_candle")

        assert [o["side"] for o in client.orders] == ["buy"]

    def test_does_not_evaluate_inside_a_candle(self, strategy, client):
        strategy.check_trade("same_candle")

        assert client.orders == []

    def test_does_not_enter_while_a_position_is_open(self, strategy, client):
        strategy.ongoing_position = True

        strategy.check_trade("new_candle")

        assert client.orders == []
