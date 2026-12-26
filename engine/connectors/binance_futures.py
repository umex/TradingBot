import logging
import requests
import time
import hmac
import hashlib
import websocket
import threading
import json
import typing
from decimal import Decimal

from engine.models import *

from urllib.parse import urlencode

from engine.strategies import TechnicalStrategy, BreakoutStrategy

logger = logging.getLogger()


TESTNET_URLS = ("https://testnet.binancefuture.com", "https://testnet.binance.vision")


class BinanceFuturesClient:
    def __init__(self, public_key: str, secret_key: str, testnet: bool, futures: bool):

        self.futures = futures
        if self.futures:
            self.platform = "binance_futures"
            if testnet:
                self._base_url = "https://testnet.binancefuture.com"
                self._wss_url = "wss://stream.binancefuture.com/ws"
            else:
                self._base_url = "https://fapi.binance.com"
                self._wss_url = "wss://fstream.binance.com/ws"
        else:
            self.platform = "binance_spot"
            if testnet:
                self._base_url = "https://testnet.binance.vision"
                self._wss_url = "wss://testnet.binance.vision/ws"
            else:
                self._base_url = "https://api.binance.com"
                self._wss_url = "wss://stream.binance.com:9443/ws"

        self._public_key = public_key
        self._secret_key = secret_key

        self._headers = {"X-MBX-APIKEY": self._public_key}

        self.contracts = self.get_contracts()
        self.balances = self.get_balances()

        self.prices = dict()
        self.strategies: typing.Dict[int, typing.Union[TechnicalStrategy, BreakoutStrategy]] = dict()

        self._ws_id = 1
        self.reconnect = True
        self.ws: websocket.WebSocketApp
        self.ws_connected = False
        self.ws_subscriptions = {"bookTicker": [], "aggTrade": []}

        t = threading.Thread(target=self._start_ws)
        t.start()

        logger.info("Binance Futures Client successfully connected")

    def _generate_signature(self, data: typing.Dict) -> str:
        return hmac.new(self._secret_key.encode(), urlencode(data).encode(), hashlib.sha256).hexdigest()

    def _make_request(self, method: str, endpoint: str, data: typing.Dict):
        if method == "GET":
            try:
                response = requests.get(self._base_url + endpoint, params=data, headers=self._headers)
            except Exception as e:
                logger.error("Connection error while making %s request to %s: %s", method, endpoint, e)
                return None

        elif method == "POST":
            try:
                response = requests.post(self._base_url + endpoint, params=data, headers=self._headers)
            except Exception as e:
                logger.error("Connection error while making %s request to %s: %s", method, endpoint, e)
                return None

        elif method == "DELETE":
            try:
                response = requests.delete(self._base_url + endpoint, params=data, headers=self._headers)
            except Exception as e:
                logger.error("Connection error while making %s request to %s: %s", method, endpoint, e)
                return None

        else:
            raise ValueError()

        if response.status_code == 200:
            return response.json()
        else:
            logger.error("Error while making request %s to %s: %s (errorcode %s)",
                         method, endpoint, response.json(), response.status_code)
            return None

    @property
    def paper(self) -> bool:
        """True when orders go to a testnet. Checked by engine/guardrails.py."""
        return self._base_url in TESTNET_URLS

    def get_contracts(self) -> typing.Dict[str, Contract]:

        if self.futures:
            exchange_info = self._make_request("GET", "/fapi/v1/exchangeInfo", dict())
        else:
            exchange_info = self._make_request("GET", "/api/v3/exchangeInfo", dict())

        contracts = dict()

        if exchange_info is not None:
            for contract_data in exchange_info['symbols']:
                contracts[contract_data['symbol']] = Contract(contract_data, self.platform)
        return contracts

    def get_historical_candles(self, contract: Contract, interval: str) -> typing.List[Candle]:
        data = dict()
        data['symbol'] = contract.symbol
        data['interval'] = interval
        data['limit'] = 1000

        if self.futures:
            raw_candles = self._make_request("GET", "/fapi/v1/klines", data)
        else:
            raw_candles = self._make_request("GET", "/api/v3/klines", data)

        candles = []

        if raw_candles is not None:
            for candle in raw_candles:
                candles.append(Candle(candle, interval, "binance_futures"))

        return candles

    def get_bid_ask(self, contract: Contract) -> typing.Dict[str, float]:
        data = dict()
        data['symbol'] = contract.symbol

        if self.futures:
            ob_data = self._make_request("GET", "/fapi/v1/ticker/bookTicker", data)
        else:
            ob_data = self._make_request("GET", "/api/v3/ticker/bookTicker", data)

        if ob_data is not None:
            if contract.symbol not in self.prices:
                self.prices[contract.symbol] = {'bid': float(ob_data['bidPrice']), 'ask': float(ob_data['askPrice'])}
            else:
                self.prices[contract.symbol]['bid'] = float(ob_data['bidPrice'])
                self.prices[contract.symbol]['ask'] = float(ob_data['askPrice'])

            return self.prices[contract.symbol]

    def get_balances(self) -> typing.Dict[str, Balance]:
        data = dict()
        data['timestamp'] = int(time.time() * 1000)
        data['signature'] = self._generate_signature(data)

        balances = dict()

        if self.futures:
            account_data = self._make_request("GET", "/fapi/v3/account", data)
        else:
            account_data = self._make_request("GET", "/api/v3/account", data)

        if account_data is not None:
            for a in account_data["assets"]:
                balances[a['asset']] = Balance(a, self.platform)

        return balances

    def place_order(self, contract: Contract, order_type: str, quantity: float, side: str, price=None, timeInForce=None) -> typing.Optional[OrderStatus]:
        """Place an order. Returns None if the request failed or the exchange rejected it (the log has its reply)."""

        data = dict()
        data['symbol'] = contract.symbol
        data['side'] = side.upper()
        data['quantity'] = round(round(quantity / contract.lot_size) * contract.lot_size, 8)
        data['type'] = order_type.upper()

        if price is not None:
            data['price'] = round(round(price / contract.tick_size) * contract.tick_size, 8)
            data['price'] = '%.*f' % (contract.price_decimals, data['price'])  # Avoids scientific notation

        if timeInForce is not None:
            data['timeInForce'] = timeInForce

        data['timestamp'] = int(time.time() * 1000)
        data['signature'] = self._generate_signature(data)

        if self.futures:
            order_status = self._make_request("POST", "/fapi/v1/order", data)
        else:
            order_status = self._make_request("POST", "/api/v3/order", data)

        return OrderStatus(order_status, self.platform) if order_status is not None else None

    def cancel_order(self, contract: Contract, order_id: int) -> typing.Dict[str, OrderStatus]:
        data = dict()
        data['symbol'] = contract.symbol
        data['orderId'] = order_id
        data['timestamp'] = int(time.time() * 1000)
        data['signature'] = self._generate_signature(data)

        if self.futures:
            order_status = self._make_request("DELETE", "/fapi/v1/order", data)
        else:
            order_status = self._make_request("DELETE", "/api/v3/order", data)

        if order_status is not None:
            order_status = OrderStatus(order_status)

        return order_status

    def get_positions(self) -> typing.Optional[typing.List[Position]]:
        """Open futures positions (one-way mode), or None if the request failed."""

        data = dict()
        data['timestamp'] = int(time.time() * 1000)
        data['signature'] = self._generate_signature(data)

        positions = self._make_request("GET", "/fapi/v3/positionRisk", data)
        if positions is None:
            return None

        # v3 also lists symbols that only have open orders, with a position amount of 0
        return [Position(p, self.platform) for p in positions if float(p['positionAmt']) != 0]

    def close_position(self, contract: Contract, position: Position) -> typing.Optional[OrderStatus]:
        """Close the position with a reduce-only market order, so it can never open one in the other direction."""

        data = dict()
        data['symbol'] = contract.symbol
        data['side'] = "SELL" if position.side == "long" else "BUY"
        data['type'] = "MARKET"
        # The amount exactly as the exchange reported it: rounding to the lot size could leave a remainder open
        data['quantity'] = format(Decimal(str(position.quantity)), 'f')
        data['reduceOnly'] = "true"
        data['timestamp'] = int(time.time() * 1000)
        data['signature'] = self._generate_signature(data)

        order_status = self._make_request("POST", "/fapi/v1/order", data)
        return OrderStatus(order_status, self.platform) if order_status is not None else None

    def get_order_status(self, contract: Contract, order_id: int) -> typing.Dict[str, OrderStatus]:
        data = dict()

        data['symbol'] = contract.symbol
        data['orderId'] = order_id
        data['timestamp'] = int(time.time() * 1000)
        data['signature'] = self._generate_signature(data)

        if self.futures:
            order_status = self._make_request("GET", "/fapi/v1/order", data)
        else:
            order_status = self._make_request("GET", "/api/v3/order", data)

        return OrderStatus(order_status, self.platform) if order_status is not None else order_status

    ###########
    # Websocket#
    ###########
    def _start_ws(self):
        self.ws = websocket.WebSocketApp(self._wss_url, on_open=self._on_open, on_close=self._on_close,
                                         on_error=self._on_error, on_message=self._on_message)
        while True:
            try:
                if self.reconnect:  # Reconnect unless the interface is closed by the user
                    self.ws.run_forever()  # Blocking method that ends only if the websocket connection drops
                else:
                    break
            except Exception as e:
                logger.error("Binance connection error to websocket: %s", e)
            # 2 second pause
            time.sleep(2)

    def _on_open(self, ws):
        logger.info("binance websocket opened")
        # the binance websocket supports a maximum of 200 streams in a single connection. An alternative to
        # subscribing to all the bookTicker channels is to subscribe to: !bookTicker channel without specifiying a
        # symbol. it is a single stream for all the symbols

        """
        self.subscribe_channel([self.contracts["BTCUSDT"]], "bookTicker")
        self.subscribe_channel([self.contracts["BTCUSDT"]], "aggTrade")
        """
        self.ws_connected = True
        for channel in ["bookTicker", "aggTrade"]:
            for symbol in self.ws_subscriptions[channel]:
                self.subscribe_channel([self.contracts[symbol]], channel)

        if "BTCUSDT" not in self.ws_subscriptions["bookTicker"]:
            self.subscribe_channel([self.contracts["BTCUSDT"]], "bookTicker")


    def _on_close(self, ws, close_status_code, close_msg):
        self.ws_connected = False
        logger.info("binance websocket closed (code=%s, reason=%s)", close_status_code, close_msg)

    def _on_error(self, ws, msg: str):
        logger.info("binance connection error %s", msg)

    def _on_message(self, ws, msg: str):
        data = json.loads(msg)

        if "e" in data:
            if data['e'] == "bookTicker":
                symbol = data['s']
                if symbol not in self.prices:
                    self.prices[symbol] = {'bid': float(data['b']), 'ask': float(data['a'])}
                else:
                    self.prices[symbol]['bid'] = float(data['b'])
                    self.prices[symbol]['ask'] = float(data['a'])

                # PNL Calculation
                #try-catch cause strategies dict can change
                try:
                    for b_index, strat in self.strategies.items():
                        if strat.contract.symbol == symbol:
                            for trade in strat.trades:
                                if trade.status == "open" and trade.entry_price is not None:
                                    if trade.side == "long":
                                        trade.pnl = (self.prices[symbol]['bid'] - trade.entry_price) * trade.quantity
                                    elif trade.side == "short":
                                        trade.pnl = (trade.entry_price - self.prices[symbol][ 'ask']) * trade.quantity
                except RuntimeError as e:  # Handles the case  the dictionary is modified while loop through it
                    logger.error("Error while looping through the Binance strategies: %s", e)
            if data['e'] == "aggTrade":
                symbol = data['s']

                for key, strat in self.strategies.items():
                    if strat.contract.symbol == symbol:
                        res = strat.parse_trades(float(data['p']), float(data['q']), data['T'])  # Updates candlesticks
                        strat.check_trade(res)

    def subscribe_channel(self, contracts: typing.List[Contract], channel: str):

        if len(contracts) > 200:
            logger.warning("Subscribing to more than 200 symbols will most likely fail. "
                           "Consider subscribing only when adding a symbol to your Watchlist or when starting a "
                           "strategy for a symbol.")

        data = dict()
        data['method'] = "SUBSCRIBE"
        data['params'] = []

        for contract in contracts:
            if contract.symbol not in self.ws_subscriptions[channel]:
                data['params'].append(contract.symbol.lower() + "@" + channel)
                self.ws_subscriptions[channel].append(contract.symbol)

        if len(data['params']) == 0:
            return

        data['id'] = self._ws_id

        try:
            self.ws.send(json.dumps(data))
            logger.info("Binance: subscribing to: %s", ','.join(data['params']))
        except Exception as e:
            logger.error("Connection error while subscribing to a websocket. %s %s updates: %s", len(contracts),
                         channel, e)

        self._ws_id += 1

    def get_trade_size(self, contract: Contract, price: float, balance_pct: float):

        """
        Compute the trade size for the strategy module based on the percentage of the balance to use
        that was defined in the strategy component.
        :param contract:
        :param price: Used to convert the amount to invest into an amount to buy/sell
        :param balance_pct:
        :return:
        """

        logger.info("Getting Binance trade size...")

        balance = self.get_balances()

        if balance is not None:
            """
            if contract.quote_asset in balance:  # On Binance Spot, the quote asset isn't necessarily USDT
                if self.futures:
                    balance = balance[contract.quote_asset].wallet_balance
                else:
                    balance = balance[contract.quote_asset].free
                    
            """
            if 'USDT' in balance:
                balance = balance['USDT'].wallet_balance
            else:
                return None
        else:
            return None

        trade_size = (balance * balance_pct / 100) / price

        trade_size = round(round(trade_size / contract.lot_size) * contract.lot_size, 8)  # Removes extra decimals

        logger.info("Binance current %s balance = %s, trade size = %s", contract.quote_asset, balance, trade_size)

        return trade_size
