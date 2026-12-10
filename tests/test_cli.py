from pathlib import Path

import pytest

import cli
from engine.factory import StrategyConfigError, build_strategy
from tests.helpers import FakeClient, make_contract

EXAMPLE_CONFIG = Path(__file__).parent.parent / "config.example.toml"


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


class TestParseArgs:
    def test_run(self):
        args = cli.parse_args(["run", "bot.toml", "-v", "--status-interval", "5"])

        assert (args.command, args.config, args.verbose, args.status_interval) == ("run", "bot.toml", True, 5)

    def test_gui(self):
        args = cli.parse_args(["gui"])

        assert (args.command, args.verbose) == ("gui", False)

    @pytest.mark.parametrize("argv", [[], ["run"], ["trade"]])
    def test_usage_errors_exit_2(self, argv):
        with pytest.raises(SystemExit) as exc:
            cli.parse_args(argv)

        assert exc.value.code == 2
