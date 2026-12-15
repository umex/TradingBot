"""
BotService runs strategies on one or more exchanges and reports on them.

It owns the exchange clients and the running strategies. A client is created
the first time a strategy needs its exchange, and each strategy gets a
numeric id. `cli.py run` uses it today. The planned local JSON API and the
command-line client will use it too, so every front end starts, stops and
lists strategies the same way.

Everything the service returns is plain data (dicts, lists, numbers and
strings) that can go straight into JSON.

Every strategy start goes through the limits in engine/guardrails.py
(paper and testnet only, balance_pct per strategy, running strategies).

Stopping a strategy does not close its position. Positions belong to the
exchange and stay open there; list_positions() shows them and
close_position() closes one.
"""

import itertools
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from engine.connectors.alpaca import AlpacaClient
from engine.connectors.binance_futures import BinanceFuturesClient
from engine.credentials import alpaca_paper_credentials, binance_testnet_credentials
from engine.factory import (BASE_PARAMS, STRATEGY_PARAMS, StrategyConfigError, build_strategy, start_strategy,
                            stop_strategy)
from engine.guardrails import Limits
from engine.models import Position, Trade
from engine.strategies import TF_EQUIV, Strategy

logger = logging.getLogger("service")

WS_CONNECT_TIMEOUT_S = 15

# (credentials loader, client constructor)
ExchangeSpec = Tuple[Callable[[], Tuple[str, str]], Callable[[str, str], Any]]

# Exchange name in a strategy spec -> how to connect to it. Test and paper environments only.
EXCHANGES: Dict[str, ExchangeSpec] = {
    "Binance": (binance_testnet_credentials, lambda key, secret: BinanceFuturesClient(key, secret, testnet=True,
                                                                                      futures=True)),
    "Alpaca": (alpaca_paper_credentials, lambda key, secret: AlpacaClient(key, secret, paper=True)),
}


class ExchangeConnectError(RuntimeError):
    """An exchange client was created but is not usable (no contracts, or the websocket did not connect)."""


class UnknownStrategyError(LookupError):
    """No running strategy has the given id."""


class PositionNotFoundError(LookupError):
    """The exchange has no open position in the symbol."""


class ExchangeRequestError(RuntimeError):
    """The exchange did not answer a request or rejected it (the log has its reply)."""


def wait_for_websocket(client: Any, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while not client.ws_connected:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)
    return True


def close_client(client: Any) -> None:
    client.reconnect = False  # Stops the reconnect loop in _start_ws()
    if hasattr(client, "ws"):
        client.ws.close()


def describe(info: Mapping[str, Any]) -> str:
    """One-line label for a strategy as returned by list_strategies(), e.g. 'Breakout Alpaca BTC/USD 1m'."""
    return f"{info['strategy_type']} {info['exchange']} {info['symbol']} {info['timeframe']}"


def _iso(timestamp_s: Optional[float]) -> Optional[str]:
    if timestamp_s is None:
        return None
    return datetime.fromtimestamp(timestamp_s, timezone.utc).isoformat(timespec="seconds")


def _trade_info(strategy_id: int, trade: Trade) -> Dict[str, Any]:
    return {"strategy_id": strategy_id, "opened_at": _iso(trade.time / 1000), "symbol": trade.contract.symbol,
            "side": trade.side, "status": trade.status, "entry_price": trade.entry_price,
            "quantity": trade.quantity, "pnl": trade.pnl, "entry_id": trade.entry_id}


@dataclass
class _Entry:
    id: int
    spec: Dict[str, Any]
    strategy: Strategy
    status: str = "running"
    started_at: float = field(default_factory=time.time)
    stopped_at: Optional[float] = None


class BotService:
    def __init__(self, exchanges: Mapping[str, ExchangeSpec] = EXCHANGES,
                 ws_timeout_s: float = WS_CONNECT_TIMEOUT_S, limits: Optional[Limits] = None):
        """:raises GuardrailError: limits is None and a limit's environment variable has an invalid value."""
        self._exchanges = exchanges
        self._limits = limits or Limits.from_env()
        self._ws_timeout_s = ws_timeout_s
        self._clients: Dict[str, Any] = {}
        self._entries: Dict[int, _Entry] = {}
        self._ids = itertools.count(1)
        # Starting a strategy can block for seconds (connecting, loading history), so it has its own lock and
        # list/stop calls only wait for the short state updates
        self._start_lock = threading.Lock()
        self._lock = threading.Lock()

    def connect(self, exchanges: Iterable[str]) -> None:
        """
        Create the clients for the given exchanges that are not connected yet. Credentials for all of them are
        read before any client is created, so a missing key fails before anything connects.
        :raises StrategyConfigError: An exchange name is unknown.
        :raises MissingCredentialsError: A credential environment variable is not set.
        :raises GuardrailError: A client is not on a paper or testnet account.
        :raises ExchangeConnectError: A client returned no contracts or its websocket did not connect.
        """
        names = [name for name in dict.fromkeys(exchanges) if name not in self._clients]

        unknown = [name for name in names if name not in self._exchanges]
        if unknown:
            raise StrategyConfigError(f"Unknown exchange {', '.join(map(repr, unknown))} "
                                      f"(choose from {', '.join(self._exchanges)})")

        credentials = {name: self._exchanges[name][0]() for name in names}

        for name in names:
            self._clients[name] = self._connect_one(name, *credentials[name])

    def _connect_one(self, name: str, key: str, secret: str) -> Any:
        client = self._exchanges[name][1](key, secret)

        try:
            self._limits.check_paper(name, client)
        except Exception:
            close_client(client)
            raise

        if not client.contracts:
            close_client(client)
            raise ExchangeConnectError(f"{name} returned no contracts, so no strategy can start")

        # Wait before anything else: closing a websocket while it is still connecting races its thread
        if not wait_for_websocket(client, self._ws_timeout_s):
            close_client(client)
            raise ExchangeConnectError(f"{name} websocket did not connect within {self._ws_timeout_s} seconds")

        return client

    def strategy_types(self) -> Dict[str, Any]:
        """What a strategy spec can contain: exchanges, timeframes, and each strategy type's parameters."""
        return {
            "exchanges": list(self._exchanges),
            "timeframes": list(TF_EQUIV),
            "base_params": list(BASE_PARAMS),
            "strategy_types": [{"name": name, "params": {param: data_type.__name__ for param, data_type in
                                                         params.items()}}
                               for name, params in STRATEGY_PARAMS.items()],
            "limits": self._limits.as_dict(),
        }

    def start_strategy(self, spec: Mapping[str, Any]) -> int:
        """Start one strategy from a factory config dict (see engine/factory.py) and return its id."""
        return self.start_strategies([spec])[0]

    def start_strategies(self, specs: Iterable[Mapping[str, Any]]) -> List[int]:
        """
        Start several strategies and return their ids. Every spec is validated before any strategy starts, so a
        typo in the last one doesn't leave the first ones running. A strategy that fails to start (e.g. no
        historical data) raises StrategyStartError; the ones started before it keep running.
        :raises GuardrailError: The strategies would go over a limit (see engine/guardrails.py); none start.
        """
        specs = [dict(spec) for spec in specs]

        # Held until the strategies are registered, so two requests can't both pass the count check
        with self._start_lock:
            with self._lock:
                running = sum(entry.status == "running" for entry in self._entries.values())
            self._limits.check_count(running, len(specs))

            self.connect(spec.get("exchange") for spec in specs)
            strategies = [build_strategy(spec, self._clients) for spec in specs]
            for strategy in strategies:
                self._limits.check_balance_pct(strategy.balance_pct)

            ids = []
            for spec, strategy in zip(specs, strategies):
                strategy_id = next(self._ids)
                start_strategy(strategy, strategy_id)
                with self._lock:
                    self._entries[strategy_id] = _Entry(strategy_id, spec, strategy)
                ids.append(strategy_id)
                logger.info("Started strategy %s: %s %s %s %s", strategy_id, strategy.strat_name, strategy.exchange,
                            strategy.contract.symbol, strategy.tf)

        return ids

    def stop_strategy(self, strategy_id: int, close_position: bool = False) -> Dict[str, Any]:
        """
        Stop a running strategy and return its final state. By default its open trade stays open on the exchange.
        With close_position, each of its own open trades is exited with a market order, the same way take profit
        and stop loss exit; other strategies or manual trades in the same symbol are left alone. A trade that
        cannot be closed (its entry hasn't filled yet, or the exchange rejects the order) stays in open_trades.
        :raises UnknownStrategyError: No running strategy has this id.
        """
        with self._lock:
            entry = self._entries.get(strategy_id)
            if entry is None or entry.status != "running":
                raise UnknownStrategyError(f"No running strategy with id {strategy_id}")

            # Unregister first, so no incoming trade can trigger take profit / stop loss while we close
            stop_strategy(entry.strategy.client, strategy_id)
            entry.status = "stopped"
            entry.stopped_at = time.time()

        closed = []
        if close_position:
            # Outside the lock: each exit is a REST call
            for trade in [t for t in list(entry.strategy.trades) if t.status == "open"]:
                if trade.entry_price is None or not trade.quantity:
                    logger.warning("Strategy %s: trade %s has not filled yet, so it was not closed", strategy_id,
                                   trade.entry_id)
                elif entry.strategy.close_trade(trade):
                    closed.append(_trade_info(strategy_id, trade))
                else:
                    logger.warning("Strategy %s: the exchange rejected the exit order for trade %s", strategy_id,
                                   trade.entry_id)

        with self._lock:
            info = self._info(entry)
        if close_position:
            info["closed_trades"] = closed

        logger.info("Stopped strategy %s: %s", strategy_id, describe(info))
        return info

    def list_strategies(self) -> List[Dict[str, Any]]:
        """Every strategy started since the service was created, running and stopped, oldest first."""
        with self._lock:
            return [self._info(entry) for entry in self._entries.values()]

    def trades(self, strategy_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Trades of every strategy, or of one, oldest first."""
        with self._lock:
            if strategy_id is not None and strategy_id not in self._entries:
                raise UnknownStrategyError(f"No strategy with id {strategy_id}")
            entries = [self._entries[strategy_id]] if strategy_id is not None else list(self._entries.values())
            trades = [_trade_info(entry.id, trade) for entry in entries for trade in list(entry.strategy.trades)]

        return sorted(trades, key=lambda t: t["opened_at"])

    def list_positions(self, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Open positions as the exchanges report them, each with the ids of the strategies that hold an open trade
        in it. Without an exchange, asks every connected exchange; naming one connects to it if needed.
        """
        if exchange is not None:
            with self._start_lock:
                self.connect([exchange])
        names = [exchange] if exchange is not None else list(self._clients)

        result = []
        for name in names:
            positions = self._clients[name].get_positions()
            if positions is None:
                raise ExchangeRequestError(f"{name} did not return its positions")
            result.extend(self._position_info(name, position) for position in positions)
        return result

    def close_position(self, exchange: str, symbol: str) -> Dict[str, Any]:
        """
        Close the whole position in a symbol with a market order, and mark the open trades of the strategies on
        that symbol as closed so they don't try to exit it again. Those strategies keep running and can open a
        new trade on their next signal.
        :raises PositionNotFoundError: There is no open position in the symbol.
        :raises ExchangeRequestError: The exchange did not return its positions or rejected the order.
        """
        with self._start_lock:
            self.connect([exchange])
        client = self._clients[exchange]

        contract = client.contracts.get(symbol)
        if contract is None:
            raise StrategyConfigError(f"Unknown symbol {symbol!r} on {exchange}")

        positions = client.get_positions()
        if positions is None:
            raise ExchangeRequestError(f"{exchange} did not return its positions")
        position = next((p for p in positions if p.symbol == symbol), None)
        if position is None:
            raise PositionNotFoundError(f"No open position in {symbol} on {exchange}")

        order = client.close_position(contract, position)
        if order is None:
            raise ExchangeRequestError(f"{exchange} rejected the order closing {symbol}")

        info = self._position_info(exchange, position)
        with self._lock:
            for entry in self._holders(exchange, symbol):
                for trade in entry.strategy.trades:
                    if trade.status == "open" and trade.contract.symbol == symbol:
                        trade.status = "closed"
                entry.strategy.ongoing_position = False

        logger.info("Closed %s %s %s on %s (order %s, %s)", position.side, position.quantity, symbol, exchange,
                    order.order_id, order.status)
        return {**info, "order_id": order.order_id, "order_status": order.status}

    def shutdown(self) -> List[Dict[str, Any]]:
        """Stop every running strategy, close the clients, and return the final state of all strategies."""
        with self._lock:
            running = [entry.id for entry in self._entries.values() if entry.status == "running"]

        for strategy_id in running:
            self.stop_strategy(strategy_id)

        for client in self._clients.values():
            close_client(client)
        self._clients.clear()

        return self.list_strategies()

    def _holders(self, exchange: str, symbol: str) -> List[_Entry]:
        """Strategies with an open trade in the symbol on the exchange."""
        return [entry for entry in self._entries.values()
                if entry.strategy.exchange == exchange and entry.strategy.contract.symbol == symbol
                and any(t.status == "open" for t in list(entry.strategy.trades))]

    def _position_info(self, exchange: str, position: Position) -> Dict[str, Any]:
        with self._lock:
            strategy_ids = [entry.id for entry in self._holders(exchange, position.symbol)]
        return {"exchange": exchange, "symbol": position.symbol, "side": position.side,
                "quantity": position.quantity, "entry_price": position.entry_price,
                "market_price": position.market_price, "unrealized_pnl": position.unrealized_pnl,
                "strategy_ids": strategy_ids}

    def _info(self, entry: _Entry) -> Dict[str, Any]:
        strategy = entry.strategy
        trades = list(strategy.trades)  # The websocket thread appends to it
        return {
            "id": entry.id,
            "status": entry.status,
            "strategy_type": strategy.strat_name,
            "exchange": strategy.exchange,
            "symbol": strategy.contract.symbol,
            "timeframe": strategy.tf,
            "balance_pct": strategy.balance_pct,
            "take_profit": strategy.take_profit,
            "stop_loss": strategy.stop_loss,
            "params": dict(entry.spec.get("params") or {}),
            "started_at": _iso(entry.started_at),
            "stopped_at": _iso(entry.stopped_at),
            "candles": len(strategy.candles),
            "last_close": strategy.candles[-1].close if strategy.candles else None,
            "trade_count": len(trades),
            "open_trades": [_trade_info(entry.id, t) for t in trades if t.status == "open"],
        }
