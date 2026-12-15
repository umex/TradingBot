"""
The strategy, position and trade commands, run through cli.main against a real
API server on a random port over a BotService with a fake Alpaca exchange.
"""

import json
import socket
import threading

import pytest

import cli
from engine.api import ApiServer, resolve_token
from engine.models import Position
from tests.helpers import FakeExchange, make_contract, make_service

START = ["strategy", "start", "--exchange", "Alpaca", "--type", "Breakout", "--symbol", "BTC/USD",
         "--timeframe", "1m", "--balance-pct", "1", "--take-profit", "2", "--stop-loss", "1",
         "--param", "min_volume=0"]


@pytest.fixture
def daemon():
    """A running API, with the token in the file the daemon creates, so the commands find it like they would."""
    service, exchanges = make_service(Alpaca=FakeExchange(contracts={"BTC/USD": make_contract("BTC/USD")}))
    token, _ = resolve_token()
    server = ApiServer(service, token, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", exchanges
    server.shutdown()
    server.server_close()


@pytest.fixture
def run(capsys):
    """Run one command; returns (exit code, stdout as JSON or None, stderr as JSON or None)."""

    def run(*argv, url=None):
        code = cli.main(list(argv) + (["--url", url] if url else []))
        out, err = capsys.readouterr()
        return code, json.loads(out) if out else None, json.loads(err) if err else None

    return run


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class TestStrategyCommands:
    def test_types(self, daemon, run):
        url, _ = daemon

        code, out, err = run("strategy", "types", url=url)

        assert (code, err) == (0, None)
        assert out["exchanges"] == ["Alpaca"]
        assert {"name": "Breakout", "params": {"min_volume": "float"}} in out["strategy_types"]

    def test_start_list_stop(self, daemon, run):
        url, exchanges = daemon

        code, started, _ = run(*START, url=url)
        assert (code, started["id"], started["symbol"], started["status"]) == (0, 1, "BTC/USD", "running")

        code, listed, _ = run("strategy", "list", url=url)
        assert (code, [s["id"] for s in listed["strategies"]]) == (0, [1])

        code, stopped, _ = run("strategy", "stop", "1", url=url)
        assert (code, stopped["status"]) == (0, "stopped")
        assert exchanges["Alpaca"].clients[0].strategies == {}

    def test_stop_with_close_position_exits_the_open_trade(self, daemon, run):
        url, exchanges = daemon
        run(*START, url=url)
        client = exchanges["Alpaca"].clients[0]
        client.strategies[1]._open_position(1)

        code, stopped, _ = run("strategy", "stop", "1", "--close-position", url=url)

        assert (code, len(stopped["closed_trades"])) == (0, 1)
        assert [o["side"].lower() for o in client.orders] == ["buy", "sell"]

    def test_daemon_errors_go_to_stderr_with_exit_1(self, daemon, run):
        url, _ = daemon

        code, out, err = run(*START[:7], "DOGE/USD", *START[8:], url=url)

        assert (code, out) == (1, None)
        assert err == {"error": {"code": "invalid_request", "message": "Unknown symbol 'DOGE/USD' on Alpaca"}}

    def test_over_a_limit_exits_1(self, daemon, run):
        url, _ = daemon
        argv = list(START)
        argv[argv.index("--balance-pct") + 1] = "50"

        code, _, err = run(*argv, url=url)

        assert (code, err["error"]["code"]) == (1, "guardrail")

    def test_unknown_strategy(self, daemon, run):
        url, _ = daemon

        code, _, err = run("strategy", "stop", "7", url=url)

        assert (code, err["error"]["code"]) == (1, "not_found")


class TestPositionAndTradeCommands:
    def test_list_and_close_position(self, daemon, run):
        url, exchanges = daemon
        run(*START, url=url)
        exchanges["Alpaca"].clients[0].positions = [
            Position({"symbol": "BTC/USD", "side": "long", "qty": "0.5", "avg_entry_price": "100",
                      "current_price": "101", "unrealized_pl": "0.5"}, "alpaca")]

        code, listed, _ = run("position", "list", "--exchange", "Alpaca", url=url)
        assert (code, [(p["symbol"], p["quantity"]) for p in listed["positions"]]) == (0, [("BTC/USD", 0.5)])

        code, closed, _ = run("position", "close", "--exchange", "Alpaca", "--symbol", "BTC/USD", url=url)
        assert (code, closed["order_status"]) == (0, "filled")

    def test_trade_list(self, daemon, run):
        url, exchanges = daemon
        run(*START, url=url)
        exchanges["Alpaca"].clients[0].strategies[1]._open_position(1)

        code, out, _ = run("trade", "list", "--strategy-id", "1", url=url)

        assert (code, [(t["strategy_id"], t["side"]) for t in out["trades"]]) == (0, [(1, "long")])


class TestConnectionAndAuth:
    def test_wrong_token_exits_2(self, daemon, run, monkeypatch):
        url, _ = daemon
        monkeypatch.setenv("TRADINGBOT_API_TOKEN", "wrong")

        code, out, err = run("strategy", "list", url=url)

        assert (code, out, err["error"]["code"]) == (2, None, "unauthorized")

    def test_no_token_anywhere_exits_2(self, run):
        # No daemon has run, so there is no token file
        code, _, err = run("strategy", "list", url=f"http://127.0.0.1:{free_port()}")

        assert (code, err["error"]["code"]) == (2, "unauthorized")
        assert "start the daemon once" in err["error"]["message"]

    def test_daemon_not_running_exits_1(self, run, monkeypatch):
        monkeypatch.setenv("TRADINGBOT_API_TOKEN", "anything")
        url = f"http://127.0.0.1:{free_port()}"

        code, _, err = run("position", "list", url=url)

        assert (code, err["error"]["code"]) == (1, "daemon_unreachable")
        assert url in err["error"]["message"]

    def test_url_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("TRADINGBOT_API_URL", "http://127.0.0.1:9999")

        assert cli.parse_args(["strategy", "list"]).url == "http://127.0.0.1:9999"


class TestDryRun:
    def test_prints_the_request_without_a_token_or_daemon(self, run):
        code, out, err = run(*START, "--param", "note=x", "--dry-run", url="http://127.0.0.1:1")

        assert (code, err) == (0, None)
        assert (out["dry_run"], out["method"], out["url"]) == (True, "POST", "http://127.0.0.1:1/v1/strategies")
        assert out["body"] == {"exchange": "Alpaca", "strategy_type": "Breakout", "symbol": "BTC/USD",
                               "timeframe": "1m", "balance_pct": 1.0, "take_profit": 2.0, "stop_loss": 1.0,
                               "params": {"min_volume": 0, "note": "x"}}

    def test_stop_and_close(self, run):
        _, stop, _ = run("strategy", "stop", "3", "--close-position", "--dry-run", url="http://127.0.0.1:1")
        _, close, _ = run("position", "close", "--exchange", "Alpaca", "--symbol", "BTC/USD", "--dry-run",
                          url="http://127.0.0.1:1")

        assert (stop["method"], stop["url"]) == ("DELETE", "http://127.0.0.1:1/v1/strategies/3?close_position=true")
        assert (close["method"], close["body"]) == ("POST", {"exchange": "Alpaca", "symbol": "BTC/USD"})


class TestParam:
    @pytest.mark.parametrize("text, expected", [("a=1", ("a", 1)), ("a=1.5", ("a", 1.5)), ("a=x", ("a", "x")),
                                                ("a=", ("a", "")), ("a=b=c", ("a", "b=c"))])
    def test_values(self, text, expected):
        assert cli.key_value(text) == expected

    @pytest.mark.parametrize("bad", ["novalue", "=1"])
    def test_needs_key_and_equals_sign(self, bad):
        with pytest.raises(SystemExit) as exc:
            cli.parse_args([*START, "--param", bad])

        assert exc.value.code == 1
