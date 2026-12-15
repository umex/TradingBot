"""
Command line entry point for the trading bot. `pip install -e .` installs it
as the `tradingbot` command; `python cli.py ...` does the same without
installing.

    tradingbot run config.example.toml   # headless: strategies from a TOML file
    tradingbot daemon [--config FILE]    # headless, plus a local JSON API to manage strategies
    tradingbot gui                       # optional tkinter desktop app (Binance only)

    tradingbot strategy start|list|stop|types   # manage a running daemon's strategies
    tradingbot position list|close              # positions on the exchange
    tradingbot trade list                       # trades the strategies made

Strategies run on the Binance Futures testnet or Alpaca paper trading, chosen
per strategy in the config. Credentials come from the environment (see
.env.example). In headless mode, Ctrl+C or SIGTERM (e.g. docker stop) shuts
down cleanly.

The strategy, position and trade commands talk to the daemon's API and
follow the conventions of Alpaca's own CLI: JSON on stdout, errors as JSON on
stderr, exit code 0 ok, 1 error, 2 authentication problem, and --dry-run on
the commands that change something.

The GUI is imported only by the gui command, so the headless runner and the
Docker image work without tkinter.
"""

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
import tomllib
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

from engine.connectors.binance_futures import BinanceFuturesClient
from engine.credentials import MissingCredentialsError, binance_testnet_credentials
from engine.api import DEFAULT_HOST, DEFAULT_PORT, ApiServer, resolve_token
from engine.api_client import ApiClient, ApiClientError, default_url
from engine.factory import STRATEGY_PARAMS, StrategyConfigError, StrategyStartError
from engine.service import EXCHANGES, BotService, ExchangeConnectError, close_client, describe
from engine.strategies import TF_EQUIV

DEFAULT_EXCHANGE = "Binance"

# The daemon's default address when --host isn't given; the Docker image sets 0.0.0.0
HOST_VARIABLE = "TRADINGBOT_API_HOST"

# Exit codes, as Alpaca's CLI uses them
EXIT_OK, EXIT_ERROR, EXIT_AUTH = 0, 1, 2

# Request = (method, path, JSON body or None, query parameters)
Request = Tuple[str, str, Optional[Dict[str, Any]], Dict[str, Any]]

logger = logging.getLogger("cli")


class _Parser(argparse.ArgumentParser):
    """Usage errors exit with 1 instead of argparse's 2, which this CLI keeps for authentication problems."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def any_case(names: Iterable[str]) -> Callable[[str], str]:
    """An argparse type that accepts a name in any case (alpaca -> Alpaca). Text that matches no name is passed
    through unchanged, so `choices` rejects it with the usual message."""
    by_lower = {name.lower(): name for name in names}
    return lambda text: by_lower.get(text.lower(), text)


def key_value(text: str) -> Tuple[str, Any]:
    """--param key=value, with numbers sent as numbers."""
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError(f"expected key=value, got {text!r}")
    for convert in (int, float):
        try:
            return key, convert(value)
        except ValueError:
            pass
    return key, value


def parse_args(argv: List[str]) -> argparse.Namespace:
    common = _Parser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true", help="Log at DEBUG level, including HTTP requests")

    # Shared by the commands that talk to a running daemon
    client = _Parser(add_help=False, parents=[common])
    client.add_argument("--url", default=default_url(),
                        help="The daemon's API (default: $TRADINGBOT_API_URL or %(default)s)")
    dry_run = _Parser(add_help=False)
    dry_run.add_argument("--dry-run", action="store_true",
                         help="Print the request that would be sent and exit, without contacting the daemon")

    parser = _Parser(description="Run trading strategies on the Binance Futures testnet or Alpaca paper trading.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    run = commands.add_parser("run", parents=[common], help="Run the strategies from a TOML config file headless")
    run.add_argument("config", help="Path to a TOML config file (see config.example.toml)")
    run.add_argument("--status-interval", type=float, default=60,
                     help="Seconds between status lines; 0 disables them (default: 60)")

    daemon = commands.add_parser("daemon", parents=[common],
                                 help="Run strategies headless and manage them through a local JSON API")
    daemon.add_argument("--config", help="TOML config file with strategies to start right away")
    daemon.add_argument("--host", default=os.environ.get(HOST_VARIABLE) or DEFAULT_HOST,
                        help=f"Address to listen on (default: ${HOST_VARIABLE} or {DEFAULT_HOST}, this machine only)")
    daemon.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port to listen on (default: {DEFAULT_PORT})")
    daemon.add_argument("--status-interval", type=float, default=60,
                        help="Seconds between status lines; 0 disables them (default: 60)")

    commands.add_parser("gui", parents=[common],
                        help="Open the tkinter desktop app, Binance only (not available in the Docker image)")

    add_client_commands(commands, client, dry_run)

    return parser.parse_args(argv)


def add_client_commands(commands, client: argparse.ArgumentParser, dry_run: argparse.ArgumentParser) -> None:
    """strategy, position and trade: each verb sets `request`, which turns the parsed flags into an API request."""

    strategy = commands.add_parser("strategy", help="Start, list and stop strategies in a running daemon")
    verbs = strategy.add_subparsers(dest="verb", required=True, metavar="VERB")

    start = verbs.add_parser("start", parents=[client, dry_run], help="Start a strategy",
                             epilog="example: tradingbot strategy start --exchange alpaca --type breakout --symbol BTC/USD "
                                    "--timeframe 1m --balance-pct 1 --take-profit 2 --stop-loss 1 "
                                    "--param min_volume=0.5")
    start.add_argument("--exchange", required=True, type=any_case(EXCHANGES), choices=list(EXCHANGES))
    start.add_argument("--type", required=True, type=any_case(STRATEGY_PARAMS), choices=list(STRATEGY_PARAMS),
                       help="Strategy type")
    start.add_argument("--symbol", required=True, help="e.g. BTC/USD on Alpaca, BTCUSDT on Binance")
    start.add_argument("--timeframe", required=True, choices=list(TF_EQUIV))
    start.add_argument("--balance-pct", required=True, type=float, help="%% of the balance to use per trade")
    start.add_argument("--take-profit", required=True, type=float, help="%% move in your favour that closes it")
    start.add_argument("--stop-loss", required=True, type=float, help="%% move against you that closes it")
    start.add_argument("--param", action="append", default=[], type=key_value, metavar="KEY=VALUE",
                       help="A strategy parameter, repeat for each (see: strategy types)")
    start.set_defaults(request=lambda a: ("POST", "/v1/strategies", strategy_spec(a), {}))

    listing = verbs.add_parser("list", parents=[client], help="List the strategies and their open trades")
    listing.set_defaults(request=lambda a: ("GET", "/v1/strategies", None, {}))

    stop = verbs.add_parser("stop", parents=[client, dry_run], help="Stop a strategy")
    stop.add_argument("id", type=int, help="Strategy id, from strategy list")
    stop.add_argument("--close-position", action="store_true",
                      help="Also exit the strategy's open trades with a market order")
    stop.set_defaults(request=lambda a: ("DELETE", f"/v1/strategies/{a.id}", None,
                                         {"close_position": "true"} if a.close_position else {}))

    types = verbs.add_parser("types", parents=[client],
                             help="Show the exchanges, timeframes and strategy types with their parameters")
    types.set_defaults(request=lambda a: ("GET", "/v1/strategy-types", None, {}))

    position = commands.add_parser("position", help="List and close positions on the exchange")
    verbs = position.add_subparsers(dest="verb", required=True, metavar="VERB")

    listing = verbs.add_parser("list", parents=[client],
                               help="List open positions and the strategies holding them")
    listing.add_argument("--exchange", type=any_case(EXCHANGES), choices=list(EXCHANGES),
                         help="Ask this exchange (default: every exchange a strategy is connected to)")
    listing.set_defaults(request=lambda a: ("GET", "/v1/positions", None,
                                            {"exchange": a.exchange} if a.exchange else {}))

    close = verbs.add_parser("close", parents=[client, dry_run],
                             help="Close a whole position with a market order")
    close.add_argument("--exchange", required=True, type=any_case(EXCHANGES), choices=list(EXCHANGES))
    close.add_argument("--symbol", required=True)
    close.set_defaults(request=lambda a: ("POST", "/v1/positions/close",
                                          {"exchange": a.exchange, "symbol": a.symbol}, {}))

    trade = commands.add_parser("trade", help="List the trades the strategies made")
    verbs = trade.add_subparsers(dest="verb", required=True, metavar="VERB")

    listing = verbs.add_parser("list", parents=[client], help="List trades, oldest first")
    listing.add_argument("--strategy-id", type=int, help="Only this strategy's trades")
    listing.set_defaults(request=lambda a: ("GET", "/v1/trades", None,
                                            {"strategy_id": a.strategy_id} if a.strategy_id is not None else {}))


def strategy_spec(args: argparse.Namespace) -> Dict[str, Any]:
    return {"exchange": args.exchange, "strategy_type": args.type, "symbol": args.symbol,
            "timeframe": args.timeframe, "balance_pct": args.balance_pct, "take_profit": args.take_profit,
            "stop_loss": args.stop_loss, "params": dict(args.param)}


def setup_logging(verbose: bool, stream=sys.stdout) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=stream,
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
        service = service or BotService()  # Reads the limits; a bad TRADINGBOT_MAX_* value fails here
    except (OSError, tomllib.TOMLDecodeError, StrategyConfigError) as e:
        logger.error("%s", e)
        return 1

    return run_service(service, configs, args.status_interval)


def run_daemon(args: argparse.Namespace, service: BotService = None,
               stop_requested: Optional[threading.Event] = None) -> int:
    try:
        configs = load_config(args.config) if args.config else []
        token, token_source = resolve_token()
        service = service or BotService()
    except (OSError, tomllib.TOMLDecodeError, StrategyConfigError) as e:
        logger.error("%s", e)
        return 1

    try:
        server = ApiServer(service, token, args.host, args.port)
        server.token_source = token_source
    except OSError as e:
        logger.error("Cannot listen on %s:%s: %s", args.host, args.port, e)
        return 1

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning("The API listens on %s, not only on loopback, so anything that can reach port %s can call it; "
                       "only the token protects it", args.host, args.port)

    return run_service(service, configs, args.status_interval, server, stop_requested)


def run_service(service: BotService, configs: List[Dict[str, Any]], status_interval: float,
                server: Optional[ApiServer] = None, stop_requested: Optional[threading.Event] = None) -> int:
    """
    Start the configured strategies (and the API server, if given), log status until Ctrl+C or SIGTERM, then
    stop everything. Tests pass their own stop_requested event, since signal handlers need the main thread.
    """
    if stop_requested is None:
        stop_requested = threading.Event()

        def request_stop(signum, frame):
            logger.info("Received %s, shutting down", signal.Signals(signum).name)
            stop_requested.set()

        signal.signal(signal.SIGINT, request_stop)
        signal.signal(signal.SIGTERM, request_stop)

    server_thread = None
    try:
        if configs:
            ids = service.start_strategies(configs)
            logger.info("Running %s strateg%s", len(ids), "y" if len(ids) == 1 else "ies")

        if server is not None:
            server_thread = threading.Thread(target=server.serve_forever, name="api", daemon=True)
            server_thread.start()
            host, port = server.server_address[:2]
            logger.info("API listening on http://%s:%s/v1 (token: %s)", host, port, server.token_source)

        logger.info("Press Ctrl+C to stop")

        next_status = time.monotonic() + status_interval
        while not stop_requested.wait(timeout=1):
            if status_interval > 0 and time.monotonic() >= next_status:
                log_status(service.list_strategies())
                next_status = time.monotonic() + status_interval

        return 0

    except (StrategyConfigError, StrategyStartError, MissingCredentialsError, ExchangeConnectError) as e:
        logger.error("%s", e)
        return 1

    finally:
        if server is not None:
            if server_thread is not None:
                server.shutdown()  # Waits for serve_forever to return; would hang if it never started
            server.server_close()
        log_summary(service.shutdown())


def run_gui(args: argparse.Namespace) -> int:
    try:
        # Imported here so that only this command needs tkinter and the interface package
        from interface.root_component import Root
    except ImportError as e:
        logger.error("The GUI is unavailable (%s). It needs tkinter, which the Docker image doesn't have.", e)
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


def run_client(args: argparse.Namespace, client: Optional[ApiClient] = None) -> int:
    """Send the command's request to the daemon and print the JSON answer, or the error as JSON on stderr."""
    method, path, body, query = args.request(args)
    client = client or ApiClient(args.url)

    if getattr(args, "dry_run", False):
        url = client.url + path + (f"?{urlencode(query)}" if query else "")
        print_json({"dry_run": True, "method": method, "url": url, "body": body})
        return EXIT_OK

    try:
        print_json(client.request(method, path, body, query))
    except ApiClientError as e:
        print_json(e.to_json(), sys.stderr)
        return EXIT_AUTH if e.is_auth_error else EXIT_ERROR
    return EXIT_OK


def print_json(data: Any, stream=None) -> None:
    print(json.dumps(data, indent=2), file=stream or sys.stdout)


def main(argv: Optional[List[str]] = None) -> int:
    """The `tradingbot` command calls this without arguments, so it reads sys.argv itself."""
    args = parse_args(sys.argv[1:] if argv is None else argv)

    if args.command in ("strategy", "position", "trade"):
        # stdout carries the JSON answer, so log messages (e.g. a token file warning) go to stderr
        setup_logging(args.verbose, stream=sys.stderr)
        return run_client(args)

    setup_logging(args.verbose)
    if args.command == "gui":
        return run_gui(args)
    if args.command == "daemon":
        return run_daemon(args)
    return run_headless(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
