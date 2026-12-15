"""
Alpaca connector: crypto on the paper-trading API, with the same interface
the strategies use on Binance (contracts, historical candles, balances, order
placement and status, trade size, and a websocket that feeds trades into the
running strategies).

REST:      https://paper-api.alpaca.markets/v2     (orders, account, assets)
Data:      https://data.alpaca.markets/v1beta3     (bars, latest quotes)
Websocket: wss://stream.data.alpaca.markets/v1beta3/crypto/us

Crypto on Alpaca is spot only: it cannot be shorted, so contracts are marked
shortable=False and the strategies skip short signals. Fees are taken from
the asset received, so an exit sells at most the quantity actually held.
"""

import json
import logging
import threading
import time
import typing
from datetime import datetime, timedelta, timezone

import dateutil.parser
import requests
import websocket

from engine.models import Balance, Candle, Contract, OrderStatus, Position

logger = logging.getLogger()

PAPER_TRADING_URL = "https://paper-api.alpaca.markets"
LIVE_TRADING_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
CRYPTO_STREAM_URL = "wss://stream.data.alpaca.markets/v1beta3/crypto/us"

# Engine timeframe -> Alpaca bar timeframe
TIMEFRAMES = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "30m": "30Min", "1h": "1Hour", "4h": "4Hour",
              "1d": "1Day", "1w": "1Week"}
TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400,
                     "1d": 86400, "1w": 604800}

HISTORY_CANDLES = 1000  # Same history length the Binance connector loads
# Intraday pages hold about one week of bars; 4h is the worst case (43 per page, ~24 pages for 1000)
MAX_HISTORY_PAGES = 30
REQUEST_TIMEOUT_S = 10
# Alpaca rejects crypto buys under $10 ("cost basis must be >= minimal amount of order 10"), whatever the asset's
# min_order_size says. Sells of any size are accepted, so a position can always be closed.
MIN_ORDER_NOTIONAL_USD = 10

# Stream channel names, as used by subscribe_channel() and engine.factory
CHANNELS = ("trades", "quotes")


class AlpacaClient:
    def __init__(self, api_key: str, api_secret: str, paper: bool = True, stream: bool = True):
        """
        :param paper: Use the paper-trading API. Nothing in this project passes False.
        :param stream: Start the market data websocket. Tests pass False.
        """

        self.platform = "alpaca"
        self.futures = False  # Spot semantics: exits are capped at the quantity held (see Strategy._check_tp_sl)

        self._trading_url = PAPER_TRADING_URL if paper else LIVE_TRADING_URL
        self._api_key = api_key
        self._api_secret = api_secret
        self._headers = {"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": api_secret}

        self.contracts = self.get_contracts()

        self.prices: typing.Dict[str, typing.Dict[str, float]] = dict()
        self.strategies: typing.Dict[typing.Hashable, typing.Any] = dict()

        self.reconnect = True
        self.ws: websocket.WebSocketApp
        self.ws_connected = False  # True once authenticated, not merely once the socket is open
        self.ws_subscriptions: typing.Dict[str, typing.List[str]] = {channel: [] for channel in CHANNELS}

        if not self.contracts:
            # The assets request needs valid keys, so an empty list almost always means they were rejected
            logger.error("Alpaca returned no crypto contracts; check ALPACA_API_KEY and ALPACA_SECRET_KEY")
        else:
            logger.info("Alpaca client connected (%s, %s crypto contracts)", "paper" if paper else "LIVE",
                        len(self.contracts))
            if stream:
                threading.Thread(target=self._start_ws, daemon=True).start()

    ######
    # REST
    ######

    def _make_request(self, method: str, url: str, params: typing.Optional[typing.Dict] = None,
                      body: typing.Optional[typing.Dict] = None) -> typing.Any:
        try:
            response = requests.request(method, url, params=params, json=body, headers=self._headers,
                                        timeout=REQUEST_TIMEOUT_S)
        except requests.RequestException as e:
            logger.error("Connection error while making %s request to %s: %s", method, url, e)
            return None

        if response.status_code == 204:  # e.g. a cancelled order
            return {}
        if response.ok:
            return response.json()

        logger.error("Error while making %s request to %s: %s (status %s)", method, url, response.text,
                     response.status_code)
        return None

    @property
    def paper(self) -> bool:
        """True when orders go to the paper-trading API. Checked by engine/guardrails.py."""
        return self._trading_url == PAPER_TRADING_URL

    def get_contracts(self) -> typing.Dict[str, Contract]:
        assets = self._make_request("GET", self._trading_url + "/v2/assets",
                                    {"asset_class": "crypto", "status": "active"})

        contracts = dict()
        for asset in assets or []:
            if asset.get("tradable"):
                contracts[asset["symbol"]] = Contract(asset, self.platform)

        return contracts

    def get_historical_candles(self, contract: Contract, interval: str) -> typing.List[Candle]:
        """The most recent HISTORY_CANDLES bars, oldest first; the last one may still be forming."""

        # Look back twice as far as needed, since bars with no trades can be missing
        lookback = timedelta(seconds=TIMEFRAME_SECONDS[interval] * HISTORY_CANDLES * 2)
        start = datetime.now(timezone.utc) - lookback

        params = {
            "symbols": contract.symbol,
            "timeframe": TIMEFRAMES[interval],
            "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": HISTORY_CANDLES,
            "sort": "desc",  # Newest first, so paging can stop once there are enough
        }

        # Alpaca ends a page after about a week of bars whatever the limit, so follow next_page_token
        bars: typing.List[typing.Dict] = []
        for _ in range(MAX_HISTORY_PAGES):
            data = self._make_request("GET", DATA_URL + "/v1beta3/crypto/us/bars", params)
            if data is None:
                break

            bars.extend(data.get("bars", {}).get(contract.symbol, []))

            if len(bars) >= HISTORY_CANDLES or not data.get("next_page_token"):
                break
            params = {**params, "page_token": data["next_page_token"]}

        return [Candle(bar, interval, self.platform) for bar in reversed(bars[:HISTORY_CANDLES])]

    def get_bid_ask(self, contract: Contract) -> typing.Optional[typing.Dict[str, float]]:
        data = self._make_request("GET", DATA_URL + "/v1beta3/crypto/us/latest/quotes",
                                  {"symbols": contract.symbol})

        if data is None or contract.symbol not in data.get("quotes", {}):
            return None

        quote = data["quotes"][contract.symbol]
        self.prices[contract.symbol] = {"bid": float(quote["bp"]), "ask": float(quote["ap"])}
        return self.prices[contract.symbol]

    def get_balances(self) -> typing.Dict[str, Balance]:
        """Cash as "USD", plus one entry per crypto position keyed by base asset (e.g. "BTC")."""

        balances = dict()

        account = self._make_request("GET", self._trading_url + "/v2/account")
        if account is not None:
            balances["USD"] = Balance({"qty": account["cash"], "qty_available": account["cash"]}, self.platform)

        # Positions use the symbol without the slash, e.g. BTCUSD for BTC/USD
        base_assets = {c.symbol.replace("/", ""): c.base_asset for c in self.contracts.values()}

        for position in self._make_request("GET", self._trading_url + "/v2/positions") or []:
            if position["symbol"] in base_assets:
                balances[base_assets[position["symbol"]]] = Balance(position, self.platform)

        return balances

    def get_positions(self) -> typing.Optional[typing.List[Position]]:
        """Every open position on the account, or None if the request failed. Crypto positions get the contract
        symbol (BTC/USD); anything else (e.g. stocks bought outside this bot) keeps Alpaca's symbol."""

        positions = self._make_request("GET", self._trading_url + "/v2/positions")
        if positions is None:
            return None

        symbols = {c.symbol.replace("/", ""): c.symbol for c in self.contracts.values()}
        return [Position(p, self.platform, symbols.get(p["symbol"])) for p in positions]

    def close_position(self, contract: Contract, position: Position) -> typing.Optional[OrderStatus]:
        """
        Close the whole position in the contract with a market order. Alpaca sells the quantity actually held,
        so the fee taken in coin on the way in doesn't leave dust or make the order too large.
        """

        # The position endpoints use the symbol without the slash
        order = self._make_request("DELETE", self._trading_url + f"/v2/positions/{contract.symbol.replace('/', '')}")
        return OrderStatus(order, self.platform) if order else None

    def place_order(self, contract: Contract, order_type: str, quantity: float, side: str, price=None,
                    timeInForce=None) -> typing.Optional[OrderStatus]:
        body = {
            "symbol": contract.symbol,
            "qty": "%.*f" % (contract.quantity_decimals, quantity),  # A string avoids float noise and exponents
            "side": side.lower(),
            "type": order_type.lower(),
            "time_in_force": (timeInForce or "gtc").lower(),  # Crypto accepts gtc or ioc only
        }

        if price is not None:
            body["limit_price"] = "%.*f" % (contract.price_decimals, price)

        order = self._make_request("POST", self._trading_url + "/v2/orders", body=body)
        return OrderStatus(order, self.platform) if order is not None else None

    def cancel_order(self, contract: Contract, order_id: str) -> typing.Optional[OrderStatus]:
        if self._make_request("DELETE", self._trading_url + f"/v2/orders/{order_id}") is None:
            return None
        return self.get_order_status(contract, order_id)

    def get_order_status(self, contract: Contract, order_id: str) -> typing.Optional[OrderStatus]:
        order = self._make_request("GET", self._trading_url + f"/v2/orders/{order_id}")
        return OrderStatus(order, self.platform) if order is not None else None

    def get_trade_size(self, contract: Contract, price: float, balance_pct: float) -> typing.Optional[float]:
        """Quantity worth balance_pct of the buying power, rounded down to the contract's lot size."""

        account = self._make_request("GET", self._trading_url + "/v2/account")
        if account is None:
            return None

        # Crypto can't be bought on margin, so only the non-marginable buying power counts
        buying_power = float(account["non_marginable_buying_power"])

        lots = int(buying_power * balance_pct / 100 / price / contract.lot_size)
        trade_size = round(lots * contract.lot_size, contract.quantity_decimals)

        if trade_size < contract.min_order_size:
            logger.warning("Alpaca %s trade size %s is below the minimum order size %s", contract.symbol, trade_size,
                           contract.min_order_size)
            return None

        if trade_size * price < MIN_ORDER_NOTIONAL_USD:
            logger.warning("Alpaca %s order of %s %s is worth less than the $%s minimum", contract.symbol, trade_size,
                           contract.base_asset, MIN_ORDER_NOTIONAL_USD)
            return None

        logger.info("Alpaca buying power = %s, trade size = %s %s", buying_power, trade_size, contract.base_asset)
        return trade_size

    ###########
    # Websocket
    ###########

    def _start_ws(self):
        self.ws = websocket.WebSocketApp(CRYPTO_STREAM_URL, on_open=self._on_open, on_close=self._on_close,
                                         on_error=self._on_error, on_message=self._on_message)
        while self.reconnect:  # Reconnect until the front end shuts down
            try:
                self.ws.run_forever()  # Blocks until the connection drops
            except Exception as e:
                logger.error("Alpaca websocket error: %s", e)
            if self.reconnect:
                time.sleep(2)

    def _on_open(self, ws):
        logger.info("Alpaca websocket opened, authenticating")
        ws.send(json.dumps({"action": "auth", "key": self._api_key, "secret": self._api_secret}))

    def _on_close(self, ws, close_status_code, close_msg):
        self.ws_connected = False
        logger.info("Alpaca websocket closed (code=%s, reason=%s)", close_status_code, close_msg)

    def _on_error(self, ws, msg):
        logger.error("Alpaca websocket error: %s", msg)

    def _on_message(self, ws, msg: str):
        for event in json.loads(msg):  # Alpaca sends a list of events per message
            event_type = event.get("T")

            if event_type == "t":
                self._on_trade(event)
            elif event_type == "q":
                self._on_quote(event)
            elif event_type == "success" and event.get("msg") == "authenticated":
                self._on_authenticated()
            elif event_type == "error":
                logger.error("Alpaca websocket: %s (code %s)", event.get("msg"), event.get("code"))
            elif event_type == "subscription":
                logger.info("Alpaca subscriptions: trades %s, quotes %s", event.get("trades"), event.get("quotes"))

    def _on_authenticated(self):
        logger.info("Alpaca websocket authenticated")
        self.ws_connected = True

        # After a reconnect, restore what was subscribed before
        subscribed = {channel: list(symbols) for channel, symbols in self.ws_subscriptions.items()}
        self.ws_subscriptions = {channel: [] for channel in CHANNELS}
        for channel, symbols in subscribed.items():
            if symbols:
                self.subscribe_channel([self.contracts[s] for s in symbols], channel)

    def _on_trade(self, event: typing.Dict):
        symbol = event["S"]
        timestamp = to_ms(event["t"])

        try:
            for strategy in list(self.strategies.values()):
                if strategy.contract.symbol == symbol:
                    result = strategy.parse_trades(float(event["p"]), float(event["s"]), timestamp)
                    strategy.check_trade(result)
        except Exception:
            logger.exception("Error while handling an Alpaca trade for %s", symbol)

    def _on_quote(self, event: typing.Dict):
        symbol = event["S"]
        bid, ask = float(event["bp"]), float(event["ap"])
        self.prices[symbol] = {"bid": bid, "ask": ask}

        # Unrealised PnL of open trades, as the Binance connector does on bookTicker
        for strategy in list(self.strategies.values()):
            if strategy.contract.symbol != symbol:
                continue
            for trade in strategy.trades:
                if trade.status == "open" and trade.entry_price is not None:
                    if trade.side == "long":
                        trade.pnl = (bid - trade.entry_price) * trade.quantity
                    elif trade.side == "short":
                        trade.pnl = (trade.entry_price - ask) * trade.quantity

    def subscribe_channel(self, contracts: typing.List[Contract], channel: str):
        """Subscribe to "trades" or "quotes" for the given contracts."""

        if channel not in CHANNELS:
            raise ValueError(f"Unknown Alpaca channel {channel!r}")

        symbols = [c.symbol for c in contracts if c.symbol not in self.ws_subscriptions[channel]]
        if not symbols:
            return

        self.ws_subscriptions[channel].extend(symbols)

        try:
            self.ws.send(json.dumps({"action": "subscribe", channel: symbols}))
            logger.info("Alpaca: subscribing to %s for %s", channel, ", ".join(symbols))
        except Exception as e:
            logger.error("Error while subscribing to Alpaca %s for %s: %s", channel, symbols, e)



def to_ms(timestamp: str) -> int:
    """Alpaca RFC 3339 timestamp (with up to nanosecond precision) to epoch milliseconds."""
    return int(dateutil.parser.isoparse(timestamp).timestamp() * 1000)
