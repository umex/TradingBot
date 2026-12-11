"""
Command line entry point for the trading bot.

    python cli.py run config.example.toml   # headless: strategies from a TOML file
    python cli.py gui                       # optional tkinter desktop app (Binance only)

Strategies run on the Binance Futures testnet or Alpaca paper trading, chosen
per strategy in the config. Credentials come from the environment (see
.env.example). In headless mode, Ctrl+C or SIGTERM (e.g. docker stop) shuts
down cleanly.

The GUI is imported only by the gui command, so the headless runner and the
Docker image work without tkinter.
"""

import argparse
import logging
import signal
import sys
import threading
import time
import tomllib
from typing import Any, Dict, List

from engine.connectors.binance_futures import BinanceFuturesClient
from engine.credentials import MissingCredentialsError, binance_testnet_credentials
from engine.factory import StrategyConfigError, StrategyStartError
from engine.service import EXCHANGES, BotService, ExchangeConnectError, close_client, describe

DEFAULT_EXCHANGE = "Binance"

logger = logging.getLogger("cli")


def parse_args(argv: List[str]) -> argparse.Namespace:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true", help="Log at DEBUG level, including HTTP requests")

    parser = argparse.ArgumentParser(description="Run trading strategies on the Binance Futures testnet or "
                                                 "Alpaca paper trading.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    run = commands.add_parser("run", parents=[common], help="Run the strategies from a TOML config file headless")
    run.add_argument("config", help="Path to a TOML config file (see config.example.toml)")
    run.add_argument("--status-interval", type=float, default=60,
                     help="Seconds between status lines; 0 disables them (default: 60)")

    commands.add_parser("gui", parents=[common],
                        help="Open the tkinter desktop app, Binance only (not available in the Docker image)")

    return parser.parse_args(argv)


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s :: %(message)s")


def load_config(path: str) -> List[Dict[str, Any]]:
    """
    Read the config file and return one factory config dict per [[strategies]] entry.
    An entry without an exchange runs on Binance, as configs did before Alpaca was added.
    """
    with open(path, "rb") as f:
        config = tomllib.load(f)

    strategies = config.get("strategies", [])
    if not strategies:
        raise StrategyConfigError(f"{path} defines no [[strategies]]")

    configs = [{"exchange": DEFAULT_EXCHANGE, **s} for s in strategies]

    unknown = sorted({c["exchange"] for c in configs} - EXCHANGES.keys())
    if unknown:
        raise StrategyConfigError(f"Unknown exchange {', '.join(map(repr, unknown))} "
                                  f"(choose from {', '.join(EXCHANGES)})")

    return configs


def log_status(strategies: List[Dict[str, Any]]) -> None:
    for info in strategies:
        if info["status"] != "running":
            continue
        positions = ", ".join(f"{t['side']} {t['quantity']} @ {t['entry_price']} pnl {t['pnl']:.4f}"
                              for t in info["open_trades"]) or "none"
        logger.info("Status %s: %s candles, last close %s, open positions: %s",
                    describe(info), info["candles"], info["last_close"], positions)


def log_summary(strategies: List[Dict[str, Any]]) -> None:
    for info in strategies:
        still_open = info["open_trades"]
        logger.info("Summary %s: %s trades (%s closed, %s open)",
                    describe(info), info["trade_count"], info["trade_count"] - len(still_open), len(still_open))
        for t in still_open:
            logger.warning("Position left open on the exchange: %s %s %s @ %s",
                           info["symbol"], t["side"], t["quantity"], t["entry_price"])


def run_headless(args: argparse.Namespace, service: BotService = None) -> int:
    try:
        configs = load_config(args.config)
    except (OSError, tomllib.TOMLDecodeError, StrategyConfigError) as e:
        logger.error("%s", e)
        return 1

    service = service or BotService()
    stop_requested = threading.Event()

    def request_stop(signum, frame):
        logger.info("Received %s, shutting down", signal.Signals(signum).name)
        stop_requested.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        ids = service.start_strategies(configs)
        logger.info("Running %s strateg%s; press Ctrl+C to stop", len(ids), "y" if len(ids) == 1 else "ies")

        next_status = time.monotonic() + args.status_interval
        while not stop_requested.wait(timeout=1):
            if args.status_interval > 0 and time.monotonic() >= next_status:
                log_status(service.list_strategies())
                next_status = time.monotonic() + args.status_interval

        return 0

    except (StrategyConfigError, StrategyStartError, MissingCredentialsError, ExchangeConnectError) as e:
        logger.error("%s", e)
        return 1

    finally:
        log_summary(service.shutdown())


def run_gui(args: argparse.Namespace) -> int:
    try:
        # Imported here so that only this command needs tkinter and the interface package
        from interface.root_component import Root
    except ImportError as e:
        logger.error("The GUI is unavailable (%s). It needs tkinter and the interface package, "
                     "neither of which is in the Docker image.", e)
        return 1

    try:
        api_key, api_secret = binance_testnet_credentials()
    except MissingCredentialsError as e:
        logger.error("%s", e)
        return 1

    client = BinanceFuturesClient(api_key, api_secret, testnet=True, futures=True)
    try:
        Root(client).mainloop()
    except KeyboardInterrupt:
        logger.info("Interrupted, closing the GUI")
    finally:
        # The window's close button already does this; Ctrl+C in the terminal does not
        close_client(client)
    return 0


def main(argv: List[str]) -> int:
    args = parse_args(argv)
    setup_logging(args.verbose)

    if args.command == "gui":
        return run_gui(args)
    return run_headless(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
