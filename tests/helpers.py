"""
Builders for test data and a fake exchange client. Nothing here touches the
network: strategies get a client that records orders instead of sending them.
"""

from types import SimpleNamespace

from engine.credentials import MissingCredentialsError
from engine.models import Candle, Contract
from engine.service import BotService

MINUTE_MS = 60_000
START_MS = 1_700_000_040_000  # A round minute, so candle boundaries are easy to read

# Close series for the Technical strategy (RSI 14, MACD 12/26/9).
# A steady 60-candle fall makes RSI 0 with MACD sliding under its signal line. A 2-point bounce on the
# candle before the last one keeps RSI oversold but turns MACD up through the signal line. Mirrored for short.
FALL = [200.0 - i for i in range(60)]
LONG_SETUP = FALL + [FALL[-1] + 2]
RISE = [100.0 + i for i in range(60)]
SHORT_SETUP = RISE + [RISE[-1] - 2]


def make_contract(symbol="BTCUSDT"):
    return Contract({"symbol": symbol, "baseAsset": symbol[:-4], "quoteAsset": symbol[-4:],
                     "pricePrecision": 1, "quantityPrecision": 3}, "binance_futures")


def make_candle(timestamp, close, open_=None, high=None, low=None, volume=1.0):
    open_ = close if open_ is None else open_
    return Candle({"ts": timestamp, "open": open_, "high": max(open_, close) if high is None else high,
                   "low": min(open_, close) if low is None else low, "close": close, "volume": volume},
                  "1m", "parse_trade")


def make_candles(closes, start=START_MS, step=MINUTE_MS):
    return [make_candle(start + i * step, c) for i, c in enumerate(closes)]


class FakeClient:
    """Stands in for BinanceFuturesClient: records orders, fills them immediately at a set price."""

    futures = True
    paper = True  # BotService refuses clients that aren't on a paper or testnet account

    def __init__(self, contracts=None, historical=None, fill_price=100.0, trade_size=0.5):
        self.contracts = contracts if contracts is not None else {"BTCUSDT": make_contract()}
        self.strategies = {}
        self.historical = historical if historical is not None else []
        self.fill_price = fill_price
        self.trade_size = trade_size
        self.orders = []
        self.subscriptions = []
        # What BotService checks and closes; the fake is connected from the start
        self.ws_connected = True
        self.reconnect = True
        self.ws = SimpleNamespace(closed=False)
        self.ws.close = lambda: setattr(self.ws, "closed", True)
        self.positions = []  # engine.models.Position objects, as the exchange would report them
        self.closed_positions = []

    def get_positions(self):
        return list(self.positions)

    def close_position(self, contract, position):
        self.closed_positions.append(contract.symbol)
        self.positions = [p for p in self.positions if p.symbol != contract.symbol]
        return SimpleNamespace(order_id="close-1", status="filled", avg_price=self.fill_price,
                               executed_qty=position.quantity)

    def get_trade_size(self, contract, price, balance_pct):
        return self.trade_size

    def place_order(self, contract, order_type, quantity, side, price=None, timeInForce=None):
        self.orders.append({"symbol": contract.symbol, "type": order_type, "quantity": quantity, "side": side})
        return SimpleNamespace(order_id=len(self.orders), status="filled", avg_price=self.fill_price,
                               executed_qty=quantity)

    def get_historical_candles(self, contract, interval):
        return list(self.historical)

    def subscribe_channel(self, contracts, channel):
        self.subscriptions.append((tuple(c.symbol for c in contracts), channel))


# BotService with fake exchanges

HISTORY = make_candles([100.0] * 30)


def spec(exchange="Fake", symbol="BTCUSDT", **overrides):
    return {"exchange": exchange, "strategy_type": "Breakout", "symbol": symbol, "timeframe": "1m",
            "balance_pct": 5, "take_profit": 2, "stop_loss": 1, "params": {"min_volume": 0}, **overrides}


class FakeExchange:
    """An entry for BotService's exchanges mapping that hands out FakeClients and counts connections."""

    def __init__(self, credentials=("key", "secret"), **client_kwargs):
        self.credentials = credentials
        self.client_kwargs = {"historical": HISTORY, **client_kwargs}
        self.clients = []

    def load_credentials(self):
        if self.credentials is None:
            raise MissingCredentialsError("FAKE_KEY must be set")
        return self.credentials

    def connect(self, key, secret):
        self.clients.append(FakeClient(**self.client_kwargs))
        return self.clients[-1]

    def entry(self):
        return self.load_credentials, self.connect


def make_service(**exchanges):
    exchanges = exchanges or {"Fake": FakeExchange()}
    return BotService({name: e.entry() for name, e in exchanges.items()}, ws_timeout_s=0), exchanges
