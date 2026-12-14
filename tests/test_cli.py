import http.client
import json
import socket
import threading
import time
from pathlib import Path

import pytest

import cli
from engine.api import read_token
from engine.factory import StrategyConfigError, build_strategy
from tests.helpers import FakeClient, FakeExchange, make_contract, make_service

EXAMPLE_CONFIG = Path(__file__).parent.parent / "config.example.toml"
ALPACA_EXAMPLE_CONFIG = Path(__file__).parent.parent / "config.alpaca.example.toml"


class TestLoadConfig:
    def test_reads_every_strategy_and_sets_the_exchange(self, tmp_path):
        path = tmp_path / "bot.toml"
        path.write_text('''
[[strategies]]
strategy_type = "Breakout"
symbol = "BTCUSDT"

[[strategies]]
strategy_type = "Technical"
symbol = "ETHUSDT"
params = { rsi_length = 14 }
''')

        configs = cli.load_config(str(path))

        assert [(c["strategy_type"], c["symbol"], c["exchange"]) for c in configs] == [
            ("Breakout", "BTCUSDT", "Binance"), ("Technical", "ETHUSDT", "Binance")]
        assert configs[1]["params"] == {"rsi_length": 14}

    def test_exchange_can_be_set_per_strategy(self, tmp_path):
        path = tmp_path / "mixed.toml"
        path.write_text('[[strategies]]\nsymbol = "BTCUSDT"\n\n[[strategies]]\nexchange = "Alpaca"\nsymbol = "BTC/USD"\n')

        assert [c["exchange"] for c in cli.load_config(str(path))] == ["Binance", "Alpaca"]

    def test_unknown_exchange_is_an_error(self, tmp_path):
        path = tmp_path / "bad.toml"
        path.write_text('[[strategies]]\nexchange = "Kraken"\nsymbol = "BTC/USD"\n')

        with pytest.raises(StrategyConfigError, match="Unknown exchange 'Kraken' \\(choose from Binance, Alpaca\\)"):
            cli.load_config(str(path))

    def test_file_without_strategies_is_an_error(self, tmp_path):
        path = tmp_path / "empty.toml"
        path.write_text("# nothing here\n")

        with pytest.raises(StrategyConfigError, match="defines no"):
            cli.load_config(str(path))

    def test_example_config_builds(self):
        # Keeps config.example.toml in step with the factory
        client = FakeClient(contracts={s: make_contract(s) for s in ("BTCUSDT", "ETHUSDT")})

        strategies = [build_strategy(c, {"Binance": client}) for c in cli.load_config(str(EXAMPLE_CONFIG))]

        assert [s.strat_name for s in strategies] == ["Breakout", "Technical"]

    def test_alpaca_example_config_builds(self):
        alpaca_contracts = {s: make_contract(s) for s in ("BTC/USD", "ETH/USD")}
        client = FakeClient(contracts=alpaca_contracts)

        configs = cli.load_config(str(ALPACA_EXAMPLE_CONFIG))
        strategies = [build_strategy(c, {"Alpaca": client}) for c in configs]

        assert [(s.exchange, s.contract.symbol) for s in strategies] == [("Alpaca", "BTC/USD"), ("Alpaca", "ETH/USD")]


class TestParseArgs:
    def test_run(self):
        args = cli.parse_args(["run", "bot.toml", "-v", "--status-interval", "5"])

        assert (args.command, args.config, args.verbose, args.status_interval) == ("run", "bot.toml", True, 5)

    def test_gui(self):
        args = cli.parse_args(["gui"])

        assert (args.command, args.verbose) == ("gui", False)

    def test_daemon(self):
        args = cli.parse_args(["daemon", "--config", "bot.toml", "--port", "9000"])

        assert (args.command, args.config, args.host, args.port) == ("daemon", "bot.toml", "127.0.0.1", 9000)

    @pytest.mark.parametrize("argv", [[], ["run"], ["trade"]])
    def test_usage_errors_exit_1(self, argv):
        with pytest.raises(SystemExit) as exc:
            cli.parse_args(argv)

        assert exc.value.code == 1  # 2 is kept for authentication problems


class TestDaemon:
    def free_port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def get(self, port, path):
        token = read_token()  # What a client finds: the file the daemon created
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_serves_the_api_with_the_config_preloaded_until_stopped(self, tmp_path, isolated_config):
        config = tmp_path / "bot.toml"
        config.write_text('''
[[strategies]]
exchange = "Alpaca"
strategy_type = "Breakout"
symbol = "BTC/USD"
timeframe = "1m"
balance_pct = 5
take_profit = 2
stop_loss = 1
params = { min_volume = 0 }
''')
        service, exchanges = make_service(Alpaca=FakeExchange(contracts={"BTC/USD": make_contract("BTC/USD")}))
        port = self.free_port()
        args = cli.parse_args(["daemon", "--config", str(config), "--port", str(port)])
        stop = threading.Event()
        result = {}
        thread = threading.Thread(target=lambda: result.update(code=cli.run_daemon(args, service, stop)))
        thread.start()

        try:
            for _ in range(50):
                try:
                    status, body = self.get(port, "/v1/strategies")
                    break
                except OSError:
                    time.sleep(0.05)
            assert status == 200
            assert [(s["id"], s["symbol"], s["status"]) for s in body["strategies"]] == [(1, "BTC/USD", "running")]
        finally:
            stop.set()
            thread.join(timeout=5)

        assert result == {"code": 0}
        assert (isolated_config / "tradingbot" / "api-token").exists()
        assert exchanges["Alpaca"].clients[0].ws.closed
        with pytest.raises(OSError):
            self.get(port, "/v1/health")
