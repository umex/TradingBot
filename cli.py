"""
Command line entry point for the Binance Futures testnet bot.

    python cli.py run config.example.toml   # headless: strategies from a TOML file
    python cli.py gui                       # optional tkinter desktop app

Credentials come from BINANCE_TESTNET_KEY and BINANCE_TESTNET_SECRET (see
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
from engine.factory import StrategyConfigError, StrategyStartError, build_strategy, start_strategy, stop_strategy

EXCHANGE = "Binance"
WS_CONNECT_TIMEOUT_S = 15

logger = logging.getLogger("cli")


def parse_args(argv: List[str]) -> argparse.Namespace:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true", help="Log at DEBUG level, including HTTP requests")

    parser = argparse.ArgumentParser(description="Run trading strategies on the Binance Futures testnet.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    run = commands.add_parser("run", parents=[common], help="Run the strategies from a TOML config file headless")
    run.add_argument("config", help="Path to a TOML config file (see config.example.toml)")
    run.add_argument("--status-interval", type=float, default=60,
                     help="Seconds between status lines; 0 disables them (default: 60)")

    commands.add_parser("gui", parents=[common], help="Open the tkinter desktop app (not available in the Docker image)")

    return parser.parse_args(argv)


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s :: %(message)s")


def load_config(path: str) -> List[Dict[str, Any]]:
    """Read the config file and return one factory config dict per [[strategies]] entry."""
    with open(path, "rb") as f:
        config = tomllib.load(f)

    strategies = config.get("strategies", [])
    if not strategies:
        raise StrategyConfigError(f"{path} defines no [[strategies]]")

    return [{**s, "exchange": EXCHANGE} for s in strategies]


def wait_for_websocket(client: BinanceFuturesClient, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if client.ws_connected:
            return True
        time.sleep(0.2)
    return False


def close_client(client: BinanceFuturesClient) -> None:
    client.reconnect = False  # Stops the reconnect loop in _start_ws()
    if hasattr(client, "ws"):
        client.ws.close()


def describe(strategy) -> str:
    return f"{strategy.strat_name} {strategy.contract.symbol} {strategy.tf}"


def log_status(strategies: Dict[int, Any]) -> None:
    for strategy in strategies.values():
        open_trades = [t for t in strategy.trades if t.status == "open"]
        positions = ", ".join(f"{t.side} {t.quantity} @ {t.entry_price} pnl {t.pnl:.4f}" for t in open_trades) or "none"
        logger.info("Status %s: %s candles, last close %s, open positions: %s",
                    describe(strategy), len(strategy.candles), strategy.candles[-1].close, positions)


def log_summary(strategies: Dict[int, Any]) -> None:
    for strategy in strategies.values():
        closed = [t for t in strategy.trades if t.status == "closed"]
        still_open = [t for t in strategy.trades if t.status == "open"]
        logger.info("Summary %s: %s trades (%s closed, %s open)",
                    describe(strategy), len(strategy.trades), len(closed), len(still_open))
        for t in still_open:
            logger.warning("Position left open on the exchange: %s %s %s @ %s",
                           strategy.contract.symbol, t.side, t.quantity, t.entry_price)


def run_headless(args: argparse.Namespace) -> int:
    try:
        configs = load_config(args.config)
        api_key, api_secret = binance_testnet_credentials()
    except (OSError, tomllib.TOMLDecodeError, StrategyConfigError, MissingCredentialsError) as e:
        logger.error("%s", e)
        return 1

    stop_requested = threading.Event()

    def request_stop(signum, frame):
        logger.info("Received %s, shutting down", signal.Signals(signum).name)
        stop_requested.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    client = BinanceFuturesClient(api_key, api_secret, testnet=True, futures=True)
    running: Dict[int, Any] = {}

    try:
        # Wait before anything else: closing the websocket while it is still connecting races its thread
        if not wait_for_websocket(client, WS_CONNECT_TIMEOUT_S):
            logger.error("Websocket did not connect within %s seconds", WS_CONNECT_TIMEOUT_S)
            return 1

        # Validate every strategy before starting any, so a typo in the last entry doesn't leave the first ones running
        strategies = [build_strategy(config, {EXCHANGE: client}) for config in configs]

        for key, strategy in enumerate(strategies):
            start_strategy(strategy, key)
            running[key] = strategy
            logger.info("Started %s", describe(strategy))

        logger.info("Running %s strateg%s; press Ctrl+C to stop", len(running), "y" if len(running) == 1 else "ies")

        next_status = time.monotonic() + args.status_interval
        while not stop_requested.wait(timeout=1):
            if args.status_interval > 0 and time.monotonic() >= next_status:
                log_status(running)
                next_status = time.monotonic() + args.status_interval

        return 0

    except (StrategyConfigError, StrategyStartError) as e:
        logger.error("%s", e)
        return 1

    finally:
        for key in list(running):
            stop_strategy(client, key)
        log_summary(running)
        close_client(client)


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
