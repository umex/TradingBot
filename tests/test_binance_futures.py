"""
Binance Futures client: order and position requests. The client is built without its constructor (which connects
and starts a websocket) and its request helper is faked, so nothing leaves the machine.
"""

import pytest

from engine.connectors.binance_futures import BinanceFuturesClient
from engine.models import Position
from engine.strategies import Strategy
from tests.helpers import make_candles, make_contract

POSITION_RISK = [
    {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "-0.2009", "entryPrice": "50893.28",
     "markPrice": "46703.5", "unRealizedProfit": "841.7269"},
    {"symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "0", "entryPrice": "0",
     "markPrice": "1440", "unRealizedProfit": "0"},  # v3 lists symbols with only open orders too
]


@pytest.fixture
def client(monkeypatch):
    client = BinanceFuturesClient.__new__(BinanceFuturesClient)
    client.futures = True
    client.platform = "binance_futures"
    client._secret_key = "secret"
    client.requests = []

    def make_request(method, endpoint, data):
        client.requests.append((method, endpoint, dict(data)))
        return client.answer

    client._make_request = make_request
    return client


def test_positions_skip_zero_amounts(client):
    client.answer = POSITION_RISK

    [btc] = client.get_positions()

    assert client.requests[0][:2] == ("GET", "/fapi/v3/positionRisk")
    assert (btc.symbol, btc.side, btc.quantity, btc.entry_price, btc.market_price, btc.unrealized_pnl) == \
        ("BTCUSDT", "short", 0.2009, 50893.28, 46703.5, 841.7269)


def test_positions_none_on_error(client):
    client.answer = None

    assert client.get_positions() is None


@pytest.mark.parametrize("amount, side", [("-0.2009", "BUY"), ("0.2009", "SELL")])
def test_close_is_a_reduce_only_market_order_the_other_way(client, amount, side):
    client.answer = {"orderId": 42, "status": "NEW", "avgPrice": "0", "executedQty": "0"}
    position = Position({**POSITION_RISK[0], "positionAmt": amount}, "binance_futures")

    status = client.close_position(make_contract("BTCUSDT"), position)

    method, endpoint, data = client.requests[0]
    assert (method, endpoint) == ("POST", "/fapi/v1/order")
    assert (data["side"], data["type"], data["quantity"], data["reduceOnly"]) == (side, "MARKET", "0.2009", "true")
    assert (status.order_id, status.status) == (42, "new")


def test_close_none_when_rejected(client):
    client.answer = None
    position = Position(POSITION_RISK[0], "binance_futures")

    assert client.close_position(make_contract("BTCUSDT"), position) is None


def test_place_order(client):
    client.answer = {"orderId": 42, "status": "FILLED", "avgPrice": "100.5", "executedQty": "0.5"}

    status = client.place_order(make_contract("BTCUSDT"), "MARKET", 0.5, "buy")

    method, endpoint, data = client.requests[0]
    assert (method, endpoint) == ("POST", "/fapi/v1/order")
    assert (data["symbol"], data["side"], data["type"], data["quantity"]) == ("BTCUSDT", "BUY", "MARKET", 0.5)
    assert (status.order_id, status.status, status.avg_price, status.executed_qty) == (42, "filled", 100.5, 0.5)


def test_place_order_none_when_rejected(client):
    client.answer = None

    assert client.place_order(make_contract("BTCUSDT"), "MARKET", 0.5, "buy") is None


def test_strategy_survives_rejected_orders(client):
    # The real client under a strategy: the fake client in tests/helpers.py can't show what place_order returns
    client.get_trade_size = lambda contract, price, balance_pct: 0.5
    strategy = Strategy(client, make_contract("BTCUSDT"), "Binance", "1m", 5.0, 2.0, 1.0, "Test")
    strategy.candles = make_candles([100.0])

    client.answer = None
    strategy._open_position(1)
    assert (strategy.trades, strategy.ongoing_position) == ([], False)

    client.answer = {"orderId": 42, "status": "FILLED", "avgPrice": "100", "executedQty": "0.5"}
    strategy._open_position(1)
    client.answer = None
    assert strategy.close_trade(strategy.trades[0]) is False
    assert (strategy.trades[0].status, strategy.ongoing_position) == ("open", True)
