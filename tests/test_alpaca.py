"""
Alpaca connector tests. HTTP is faked at requests.request and websocket
messages are fed straight into the handlers, so nothing leaves the machine.
Payload shapes follow Alpaca's API responses.
"""

import json
from types import SimpleNamespace

import pytest

from engine.connectors import alpaca
from engine.connectors.alpaca import AlpacaClient, to_ms
from engine.factory import build_strategy, start_strategy
from engine.models import Trade
from tests.helpers import START_MS, make_candles

TRADING = alpaca.PAPER_TRADING_URL
DATA = alpaca.DATA_URL

ASSETS = [
    {"symbol": "BTC/USD", "class": "crypto", "tradable": True, "shortable": False, "min_order_size": "0.0001",
     "min_trade_increment": "0.000000001", "price_increment": "0.01"},
    {"symbol": "ETH/USD", "class": "crypto", "tradable": True, "shortable": False, "min_order_size": "0.001",
     "min_trade_increment": "0.000000001", "price_increment": "0.01"},
    {"symbol": "OLD/USD", "class": "crypto", "tradable": False, "shortable": False, "min_order_size": "1",
     "min_trade_increment": "1", "price_increment": "1"},
]


def order(status="filled", filled_qty="0.01", filled_avg_price="50000.5"):
    return {"id": "61e69015-8549-4bfd-b9c3-01e75843f47d", "status": status, "filled_qty": filled_qty,
            "filled_avg_price": filled_avg_price}


class FakeHttp:
    """Answers requests.request from a table of (method, url) -> (status, json body), and records the calls."""

    def __init__(self):
        self.routes = {("GET", TRADING + "/v2/assets"): (200, ASSETS)}
        self.calls = []

    def __call__(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append(SimpleNamespace(method=method, url=url, params=params, json=json, headers=headers))
        status, body = self.routes.get((method, url), (404, {"message": "not found"}))
        return SimpleNamespace(status_code=status, ok=200 <= status < 300, json=lambda: body, text=str(body))

    def last(self, method, url):
        return [c for c in self.calls if (c.method, c.url) == (method, url)][-1]


@pytest.fixture
def http(monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr(alpaca.requests, "request", fake)
    return fake


@pytest.fixture
def client(http):
    return AlpacaClient("key-id", "secret", paper=True, stream=False)


@pytest.fixture
def ws(client):
    sent = []
    client.ws = SimpleNamespace(send=lambda text: sent.append(json.loads(text)))
    return sent


class TestRest:
    def test_uses_the_paper_api_with_key_headers(self, client, http):
        call = http.last("GET", TRADING + "/v2/assets")

        assert call.headers == {"APCA-API-KEY-ID": "key-id", "APCA-API-SECRET-KEY": "secret"}
        assert call.params == {"asset_class": "crypto", "status": "active"}

    def test_contracts_are_the_tradable_crypto_pairs(self, client):
        btc = client.contracts["BTC/USD"]

        assert sorted(client.contracts) == ["BTC/USD", "ETH/USD"]
        assert (btc.base_asset, btc.quote_asset, btc.shortable) == ("BTC", "USD", False)
        assert (btc.lot_size, btc.quantity_decimals, btc.price_decimals, btc.min_order_size) == (1e-9, 9, 2, 0.0001)

    def test_historical_candles_are_the_latest_bars_oldest_first(self, client, http):
        http.routes[("GET", DATA + "/v1beta3/crypto/us/bars")] = (200, {"bars": {"BTC/USD": [
            {"t": "2026-12-10T22:01:00Z", "o": 2, "h": 3, "l": 1, "c": 2.5, "v": 0.2},
            {"t": "2026-12-10T22:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 0.1},
        ]}, "next_page_token": None})

        candles = client.get_historical_candles(client.contracts["BTC/USD"], "1m")

        params = http.last("GET", DATA + "/v1beta3/crypto/us/bars").params
        assert (params["symbols"], params["timeframe"], params["sort"], params["limit"]) == ("BTC/USD", "1Min",
                                                                                             "desc", 1000)
        assert [c.timestamp for c in candles] == [to_ms("2026-12-10T22:00:00Z"), to_ms("2026-12-10T22:01:00Z")]
        assert (candles[1].open, candles[1].high, candles[1].low, candles[1].close, candles[1].volume) == (
            2, 3, 1, 2.5, 0.2)

    def test_historical_candles_follow_page_tokens(self, client, http, monkeypatch):
        monkeypatch.setattr(alpaca, "HISTORY_CANDLES", 3)
        pages = iter([
            {"bars": {"BTC/USD": [{"t": f"2026-12-10T22:0{m}:00Z", "o": m, "h": m, "l": m, "c": m, "v": 0}
                                  for m in (5, 4)]}, "next_page_token": "page2"},
            {"bars": {"BTC/USD": [{"t": f"2026-12-10T22:0{m}:00Z", "o": m, "h": m, "l": m, "c": m, "v": 0}
                                  for m in (3, 2)]}, "next_page_token": "page3"},
        ])
        url = DATA + "/v1beta3/crypto/us/bars"
        original = http.__call__

        def paged(method, called_url, **kwargs):
            if called_url == url:
                http.routes[(method, url)] = (200, next(pages))
            return original(method, called_url, **kwargs)

        monkeypatch.setattr(alpaca.requests, "request", paged)

        candles = client.get_historical_candles(client.contracts["BTC/USD"], "1m")

        bar_calls = [c for c in http.calls if c.url == url]
        assert [c.params.get("page_token") for c in bar_calls] == [None, "page2"]  # Stops once it has 3
        assert [c.close for c in candles] == [3, 4, 5]

    def test_historical_candles_empty_on_error(self, client):
        assert client.get_historical_candles(client.contracts["BTC/USD"], "15m") == []

    def test_market_order_body(self, client, http):
        http.routes[("POST", TRADING + "/v2/orders")] = (200, order(status="pending_new", filled_qty="0",
                                                                    filled_avg_price=None))

        status = client.place_order(client.contracts["BTC/USD"], "MARKET", 0.0123456789, "BUY")

        assert http.last("POST", TRADING + "/v2/orders").json == {
            "symbol": "BTC/USD", "qty": "0.012345679", "side": "buy", "type": "market", "time_in_force": "gtc"}
        assert (status.status, status.avg_price, status.executed_qty) == ("pending_new", None, 0.0)

    def test_rejected_order_returns_none(self, client, http):
        http.routes[("POST", TRADING + "/v2/orders")] = (403, {"message": "insufficient balance"})

        assert client.place_order(client.contracts["BTC/USD"], "MARKET", 0.01, "sell") is None

    def test_order_status(self, client, http):
        http.routes[("GET", TRADING + "/v2/orders/abc")] = (200, order())

        status = client.get_order_status(client.contracts["BTC/USD"], "abc")

        assert (status.order_id, status.status, status.avg_price, status.executed_qty) == (
            "61e69015-8549-4bfd-b9c3-01e75843f47d", "filled", 50000.5, 0.01)

    def test_cancel_order_reads_back_the_status(self, client, http):
        http.routes[("DELETE", TRADING + "/v2/orders/abc")] = (204, None)
        http.routes[("GET", TRADING + "/v2/orders/abc")] = (200, order(status="canceled"))

        assert client.cancel_order(client.contracts["BTC/USD"], "abc").status == "canceled"

    def test_balances_cash_and_positions_by_base_asset(self, client, http):
        http.routes[("GET", TRADING + "/v2/account")] = (200, {"cash": "95000.5"})
        http.routes[("GET", TRADING + "/v2/positions")] = (200, [
            {"symbol": "BTCUSD", "qty": "0.0995", "qty_available": "0.0995"},
            {"symbol": "AAPL", "qty": "3", "qty_available": "3"},  # Not a crypto contract: ignored
        ])

        balances = client.get_balances()

        assert sorted(balances) == ["BTC", "USD"]
        assert (balances["USD"].free, balances["BTC"].free, balances["BTC"].locked) == (95000.5, 0.0995, 0)

    def test_positions_use_contract_symbols(self, client, http):
        http.routes[("GET", TRADING + "/v2/positions")] = (200, [
            {"symbol": "BTCUSD", "side": "long", "qty": "0.107187356", "avg_entry_price": "46545.7",
             "current_price": "46456.4", "unrealized_pl": "-9.57"},
            {"symbol": "AAPL", "side": "long", "qty": "3", "avg_entry_price": "190", "current_price": "191",
             "unrealized_pl": "3"},  # Not a crypto contract: listed with Alpaca's symbol
        ])

        btc, aapl = client.get_positions()

        assert (btc.symbol, btc.side, btc.quantity, btc.entry_price, btc.market_price, btc.unrealized_pnl) == \
            ("BTC/USD", "long", 0.107187356, 46545.7, 46456.4, -9.57)
        assert aapl.symbol == "AAPL"

    def test_positions_none_on_error(self, client):
        assert client.get_positions() is None

    def test_close_position_uses_the_symbol_without_slash(self, client, http):
        http.routes[("DELETE", TRADING + "/v2/positions/BTCUSD")] = (200, order(status="pending_new"))

        status = client.close_position(client.contracts["BTC/USD"], None)

        assert (status.order_id, status.status) == ("61e69015-8549-4bfd-b9c3-01e75843f47d", "pending_new")

    def test_close_position_none_when_rejected(self, client):
        assert client.close_position(client.contracts["BTC/USD"], None) is None

    @pytest.mark.parametrize("buying_power, pct, expected", [
        ("10000", 5, 0.01),             # $500 at $50,000
        ("10000", 1, 0.002),            # $100
        ("1", 1, None),                 # $0.01 buys 2e-7 BTC, under the 0.0001 minimum
        ("900", 1, None),               # $9 buys 0.00018 BTC: above the minimum size but under the $10 minimum
        ("1000", 1, 0.0002),            # $10 is accepted
    ])
    def test_trade_size(self, client, http, buying_power, pct, expected):
        http.routes[("GET", TRADING + "/v2/account")] = (200, {"non_marginable_buying_power": buying_power})

        assert client.get_trade_size(client.contracts["BTC/USD"], 50_000, pct) == expected

    def test_bid_ask(self, client, http):
        http.routes[("GET", DATA + "/v1beta3/crypto/us/latest/quotes")] = (200, {"quotes": {
            "BTC/USD": {"bp": 49990.5, "ap": 50010.25, "t": "2026-12-10T22:07:48.218018773Z"}}})

        assert client.get_bid_ask(client.contracts["BTC/USD"]) == {"bid": 49990.5, "ask": 50010.25}


class TestStream:
    def test_open_sends_auth(self, client, ws):
        client._on_open(client.ws)

        assert ws == [{"action": "auth", "key": "key-id", "secret": "secret"}]

    def test_connected_only_once_authenticated(self, client, ws):
        client._on_open(client.ws)
        client._on_message(client.ws, '[{"T":"success","msg":"connected"}]')
        assert client.ws_connected is False

        client._on_message(client.ws, '[{"T":"success","msg":"authenticated"}]')
        assert client.ws_connected is True

    def test_subscribe(self, client, ws):
        client.subscribe_channel([client.contracts["BTC/USD"]], "trades")
        client.subscribe_channel([client.contracts["BTC/USD"]], "trades")  # Already subscribed: nothing sent

        assert ws == [{"action": "subscribe", "trades": ["BTC/USD"]}]

    def test_reauthentication_restores_subscriptions(self, client, ws):
        client.subscribe_channel([client.contracts["BTC/USD"]], "trades")
        client.subscribe_channel([client.contracts["ETH/USD"]], "quotes")
        ws.clear()

        client._on_message(client.ws, '[{"T":"success","msg":"authenticated"}]')

        assert ws == [{"action": "subscribe", "trades": ["BTC/USD"]}, {"action": "subscribe", "quotes": ["ETH/USD"]}]

    def test_trades_feed_the_matching_strategy(self, client):
        calls = []
        stub = SimpleNamespace(contract=client.contracts["BTC/USD"],
                               parse_trades=lambda p, s, t: calls.append(("parse", p, s, t)) or "same_candle",
                               check_trade=lambda result: calls.append(("check", result)))
        other = SimpleNamespace(contract=client.contracts["ETH/USD"], parse_trades=None, check_trade=None)
        client.strategies = {0: stub, 1: other}

        client._on_message(None, json.dumps([
            {"T": "t", "S": "BTC/USD", "p": 50000.5, "s": 0.002, "t": "2026-12-10T22:07:48.218018773Z"}]))

        assert calls == [("parse", 50000.5, 0.002, 1796940468218), ("check", "same_candle")]

    def test_quotes_update_prices_and_open_trade_pnl(self, client):
        trade = Trade({"time": START_MS, "entry_price": 50000.0, "contract": client.contracts["BTC/USD"],
                       "strategy": "Breakout", "side": "long", "status": "open", "pnl": 0, "quantity": 0.01,
                       "entry_id": "x"})
        client.strategies = {0: SimpleNamespace(contract=client.contracts["BTC/USD"], trades=[trade])}

        client._on_message(None, '[{"T":"q","S":"BTC/USD","bp":50500,"ap":50510,"t":"2026-12-10T22:07:48Z"}]')

        assert client.prices["BTC/USD"] == {"bid": 50500.0, "ask": 50510.0}
        assert trade.pnl == pytest.approx(5.0)

    def test_nanosecond_timestamps(self):
        assert to_ms("2026-12-10T22:07:48.218018773Z") == 1796940468218
        assert to_ms("2026-12-10T22:07:48Z") == 1796940468000


class TestWithTheEngine:
    """The factory and the strategy code paths that Alpaca relies on."""

    def config(self, **overrides):
        return {"strategy_type": "Breakout", "exchange": "Alpaca", "symbol": "BTC/USD", "timeframe": "1m",
                "balance_pct": 5, "take_profit": 2, "stop_loss": 1, "params": {"min_volume": 0.003}, **overrides}

    def test_start_subscribes_to_trades_and_quotes(self, client, http, ws, monkeypatch):
        monkeypatch.setattr(client, "get_historical_candles", lambda contract, interval: make_candles([1.0, 2.0]))
        strategy = build_strategy(self.config(), {"Alpaca": client})

        start_strategy(strategy, key=0)

        assert ws == [{"action": "subscribe", "trades": ["BTC/USD"]}, {"action": "subscribe", "quotes": ["BTC/USD"]}]
        assert client.strategies == {0: strategy}

    def test_short_signal_is_skipped_without_asking_for_a_trade_size(self, client, http):
        strategy = build_strategy(self.config(), {"Alpaca": client})
        strategy.candles = make_candles([50_000.0])

        strategy._open_position(-1)

        assert [c for c in http.calls if c.url.endswith("/v2/account") or c.url.endswith("/v2/orders")] == []
        assert strategy.trades == []

    def test_order_acknowledged_before_fill_gets_its_quantity_from_the_status_check(self, client, http,
                                                                                     monkeypatch):
        timers = []
        monkeypatch.setattr("engine.strategies.Timer",
                            lambda delay, fn: SimpleNamespace(start=lambda: timers.append(fn)))
        http.routes[("GET", TRADING + "/v2/account")] = (200, {"non_marginable_buying_power": "10000"})
        http.routes[("POST", TRADING + "/v2/orders")] = (200, order(status="accepted", filled_qty="0",
                                                                    filled_avg_price=None))
        http.routes[("GET", TRADING + "/v2/orders/61e69015-8549-4bfd-b9c3-01e75843f47d")] = (
            200, order(filled_qty="0.00997", filled_avg_price="50001"))
        strategy = build_strategy(self.config(), {"Alpaca": client})
        strategy.candles = make_candles([50_000.0])

        strategy._open_position(1)
        [trade] = strategy.trades
        assert (trade.entry_price, trade.quantity) == (None, 0.0)

        timers.pop()()  # The 2-second order status check

        assert (trade.entry_price, trade.quantity) == (50001.0, 0.00997)
