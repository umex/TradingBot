import pytest

import cli
from engine.credentials import MissingCredentialsError
from engine.factory import StrategyConfigError, StrategyStartError
from engine.models import Position
from engine.service import (BotService, ExchangeConnectError, ExchangeRequestError, PositionNotFoundError,
                            UnknownStrategyError)
from tests.helpers import FakeClient, make_candles, make_contract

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


class TestStart:
    def test_returns_an_id_and_registers_with_the_client(self):
        service, exchanges = make_service()

        strategy_id = service.start_strategy(spec())

        client = exchanges["Fake"].clients[0]
        assert strategy_id == 1
        assert client.strategies[1].strat_name == "Breakout"

    def test_one_client_per_exchange_created_on_first_use(self):
        service, exchanges = make_service(Fake=FakeExchange(), Other=FakeExchange())

        assert exchanges["Fake"].clients == []
        service.start_strategy(spec())
        service.start_strategy(spec(symbol="BTCUSDT", timeframe="5m"))

        assert len(exchanges["Fake"].clients) == 1
        assert exchanges["Other"].clients == []

    def test_unknown_exchange(self):
        service, _ = make_service()

        with pytest.raises(StrategyConfigError, match="Unknown exchange 'Kraken' \\(choose from Fake\\)"):
            service.start_strategy(spec(exchange="Kraken"))

    def test_credentials_are_all_read_before_anything_connects(self):
        service, exchanges = make_service(Fake=FakeExchange(), Other=FakeExchange(credentials=None))

        with pytest.raises(MissingCredentialsError):
            service.start_strategies([spec(), spec(exchange="Other")])

        assert exchanges["Fake"].clients == []

    def test_every_spec_is_validated_before_any_starts(self):
        service, exchanges = make_service()

        with pytest.raises(StrategyConfigError, match="Unknown symbol"):
            service.start_strategies([spec(), spec(symbol="DOGEUSDT")])

        assert exchanges["Fake"].clients[0].strategies == {}
        assert service.list_strategies() == []

    def test_no_history_is_a_start_error(self):
        service, _ = make_service(Fake=FakeExchange(historical=[]))

        with pytest.raises(StrategyStartError):
            service.start_strategy(spec())

    def test_client_without_contracts_is_closed_and_not_kept(self):
        service, exchanges = make_service(Fake=FakeExchange(contracts={}))

        with pytest.raises(ExchangeConnectError, match="no contracts"):
            service.start_strategy(spec())

        assert exchanges["Fake"].clients[0].reconnect is False
        assert exchanges["Fake"].clients[0].ws.closed

    def test_websocket_that_never_connects(self):
        exchange = FakeExchange()
        connect = exchange.connect
        exchange.connect = lambda key, secret: setattr(connect(key, secret), "ws_connected", False) or \
            exchange.clients[-1]
        service = BotService({"Fake": exchange.entry()}, ws_timeout_s=0)

        with pytest.raises(ExchangeConnectError, match="websocket did not connect"):
            service.start_strategy(spec())

        assert exchange.clients[0].ws.closed


class TestListAndTrades:
    def test_list_describes_each_strategy(self):
        service, _ = make_service()
        service.start_strategy(spec())

        [info] = service.list_strategies()

        assert info["id"] == 1 and info["status"] == "running"
        assert (info["strategy_type"], info["exchange"], info["symbol"], info["timeframe"]) == \
            ("Breakout", "Fake", "BTCUSDT", "1m")
        assert (info["balance_pct"], info["take_profit"], info["stop_loss"]) == (5, 2, 1)
        assert info["params"] == {"min_volume": 0}
        assert (info["candles"], info["last_close"], info["trade_count"], info["open_trades"]) == (30, 100.0, 0, [])
        assert info["stopped_at"] is None

    def test_trades_carry_the_strategy_id(self):
        service, exchanges = make_service()
        first = service.start_strategy(spec())
        second = service.start_strategy(spec(timeframe="5m"))
        exchanges["Fake"].clients[0].strategies[second]._open_position(1)

        [trade] = service.trades()

        assert (trade["strategy_id"], trade["side"], trade["status"]) == (second, "long", "open")
        assert (trade["entry_price"], trade["quantity"]) == (100.0, 0.5)
        assert service.trades(first) == []
        assert service.list_strategies()[1]["open_trades"] == [trade]

    def test_trades_of_unknown_strategy(self):
        service, _ = make_service()

        with pytest.raises(UnknownStrategyError):
            service.trades(7)


class TestStop:
    def test_stop_unregisters_and_keeps_the_record(self):
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())

        info = service.stop_strategy(strategy_id)

        assert info["status"] == "stopped" and info["stopped_at"] is not None
        assert exchanges["Fake"].clients[0].strategies == {}
        assert service.list_strategies() == [info]

    @pytest.mark.parametrize("stop_twice", [False, True])
    def test_unknown_or_already_stopped(self, stop_twice):
        service, _ = make_service()
        strategy_id = service.start_strategy(spec())
        if stop_twice:
            service.stop_strategy(strategy_id)
        else:
            strategy_id = 99

        with pytest.raises(UnknownStrategyError, match=f"No running strategy with id {strategy_id}"):
            service.stop_strategy(strategy_id)

    def test_stop_leaves_the_position_open_by_default(self):
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())
        client = exchanges["Fake"].clients[0]
        client.strategies[strategy_id]._open_position(1)

        info = service.stop_strategy(strategy_id)

        assert [o["side"] for o in client.orders] == ["buy"]
        assert len(info["open_trades"]) == 1 and "closed_trades" not in info

    def test_stop_with_close_exits_only_its_own_trade(self):
        service, exchanges = make_service()
        mine = service.start_strategy(spec())
        other = service.start_strategy(spec(timeframe="5m"))  # Same symbol
        client = exchanges["Fake"].clients[0]
        client.strategies[mine]._open_position(1)
        client.strategies[other]._open_position(1)

        info = service.stop_strategy(mine, close_position=True)

        assert [o["side"] for o in client.orders] == ["buy", "buy", "SELL"]
        assert client.orders[-1]["quantity"] == 0.5
        assert info["open_trades"] == []
        assert [(t["strategy_id"], t["status"]) for t in info["closed_trades"]] == [(mine, "closed")]
        assert [t["status"] for t in service.trades(other)] == ["open"]
        assert client.closed_positions == []  # Not the whole exchange position

    def test_stop_with_close_skips_a_trade_that_has_not_filled(self, caplog):
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())
        client = exchanges["Fake"].clients[0]
        client.strategies[strategy_id]._open_position(1)
        client.strategies[strategy_id].trades[0].entry_price = None  # Acknowledged, fill not seen yet

        info = service.stop_strategy(strategy_id, close_position=True)

        assert info["closed_trades"] == [] and len(info["open_trades"]) == 1
        assert "has not filled yet" in caplog.text

    def test_stop_with_close_when_the_exit_is_rejected(self, caplog):
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())
        client = exchanges["Fake"].clients[0]
        client.strategies[strategy_id]._open_position(1)
        client.place_order = lambda *args, **kwargs: None

        info = service.stop_strategy(strategy_id, close_position=True)

        assert info["status"] == "stopped"
        assert info["closed_trades"] == [] and len(info["open_trades"]) == 1
        assert "rejected the exit order" in caplog.text

    def test_shutdown_stops_everything_and_closes_clients(self):
        service, exchanges = make_service()
        service.start_strategies([spec(), spec(timeframe="5m")])

        final = service.shutdown()

        client = exchanges["Fake"].clients[0]
        assert [info["status"] for info in final] == ["stopped", "stopped"]
        assert client.strategies == {} and client.ws.closed and client.reconnect is False


def btc_position(side="long", quantity=0.5):
    return Position({"symbol": "BTCUSDT", "side": side, "qty": str(quantity), "avg_entry_price": "100",
                     "current_price": "101", "unrealized_pl": "0.5"}, "alpaca")


class TestPositions:
    def test_list_joins_positions_with_the_strategies_holding_them(self):
        service, exchanges = make_service()
        holder = service.start_strategy(spec())
        service.start_strategy(spec(timeframe="5m"))  # Same symbol, no open trade
        client = exchanges["Fake"].clients[0]
        client.strategies[holder]._open_position(1)
        client.positions = [btc_position()]

        [position] = service.list_positions()

        assert position == {"exchange": "Fake", "symbol": "BTCUSDT", "side": "long", "quantity": 0.5,
                            "entry_price": 100.0, "market_price": 101.0, "unrealized_pnl": 0.5,
                            "strategy_ids": [holder]}

    def test_list_without_an_exchange_only_asks_connected_ones(self):
        service, exchanges = make_service()

        assert service.list_positions() == []
        assert exchanges["Fake"].clients == []

    def test_naming_an_exchange_connects_to_it(self):
        service, exchanges = make_service()

        assert service.list_positions("Fake") == []
        assert len(exchanges["Fake"].clients) == 1

    def test_list_fails_when_the_exchange_does_not_answer(self):
        service, exchanges = make_service()
        service.connect(["Fake"])
        exchanges["Fake"].clients[0].get_positions = lambda: None

        with pytest.raises(ExchangeRequestError):
            service.list_positions()

    def test_close_marks_the_strategy_trades_closed(self):
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())
        client = exchanges["Fake"].clients[0]
        strategy = client.strategies[strategy_id]
        strategy._open_position(1)
        client.positions = [btc_position()]

        result = service.close_position("Fake", "BTCUSDT")

        assert client.closed_positions == ["BTCUSDT"]
        assert (result["side"], result["quantity"], result["strategy_ids"]) == ("long", 0.5, [strategy_id])
        assert (result["order_id"], result["order_status"]) == ("close-1", "filled")
        assert [t["status"] for t in service.trades()] == ["closed"]
        assert strategy.ongoing_position is False
        assert service.list_strategies()[0]["status"] == "running"  # The strategy itself keeps running

    def test_close_without_a_position(self):
        service, _ = make_service()

        with pytest.raises(PositionNotFoundError, match="No open position in BTCUSDT on Fake"):
            service.close_position("Fake", "BTCUSDT")

    def test_close_unknown_symbol(self):
        service, _ = make_service()

        with pytest.raises(StrategyConfigError, match="Unknown symbol"):
            service.close_position("Fake", "DOGEUSDT")

    def test_close_rejected_leaves_trades_open(self):
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())
        client = exchanges["Fake"].clients[0]
        client.strategies[strategy_id]._open_position(1)
        client.positions = [btc_position()]
        client.close_position = lambda contract, position: None

        with pytest.raises(ExchangeRequestError, match="rejected"):
            service.close_position("Fake", "BTCUSDT")

        assert [t["status"] for t in service.trades()] == ["open"]


class TestRunHeadless:
    def test_missing_credentials_exit_1(self, tmp_path, caplog):
        path = tmp_path / "bot.toml"
        path.write_text('[[strategies]]\nexchange = "Binance"\nsymbol = "BTCUSDT"\n')
        service, _ = make_service(Binance=FakeExchange(credentials=None))

        code = cli.run_headless(cli.parse_args(["run", str(path)]), service)

        assert code == 1
        assert "FAKE_KEY must be set" in caplog.text

    def test_summary_warns_about_open_positions(self, caplog):
        caplog.set_level("INFO")
        service, exchanges = make_service()
        strategy_id = service.start_strategy(spec())
        exchanges["Fake"].clients[0].strategies[strategy_id]._open_position(1)

        cli.log_summary(service.shutdown())

        assert "Summary Breakout Fake BTCUSDT 1m: 1 trades (0 closed, 1 open)" in caplog.text
        assert "Position left open on the exchange: BTCUSDT long 0.5 @ 100.0" in caplog.text
