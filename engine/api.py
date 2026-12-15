"""
Local JSON API over BotService, so other programs can manage the strategies
of a running daemon (`cli.py daemon`): the command-line client (`cli.py
strategy|position|trade`, through engine/api_client.py), and an MCP server later.

It listens on 127.0.0.1 by default. Every endpoint except /v1/health needs
the header `Authorization: Bearer <token>`. The token keeps out anything
else that can reach the port: other programs, web pages open in a browser
(which can send requests to localhost), or the network if the port is
published by mistake. Nobody has to set it up: see resolve_token().

    GET    /v1/health                     {"status": "ok"}, no token needed
    GET    /v1/strategy-types             exchanges, timeframes, parameters
    GET    /v1/strategies                 {"strategies": [...]}
    POST   /v1/strategies                 body: a strategy spec -> 201, the new strategy
    GET    /v1/strategies/{id}            one strategy
    DELETE /v1/strategies/{id}            stop it; ?close_position=true also exits its open trades
    GET    /v1/positions                  {"positions": [...]}; ?exchange=Alpaca asks that exchange
    POST   /v1/positions/close            body: {"exchange": ..., "symbol": ...}
    GET    /v1/trades                     {"trades": [...]}; ?strategy_id=1 for one strategy

Errors are {"error": {"code": ..., "message": ...}} with a matching status:
400 invalid_request, 401 unauthorized, 403 guardrail (over a limit, see
engine/guardrails.py), 404 not_found, 405 method_not_allowed,
502 exchange_error, 503 credentials_missing, 500 internal_error.
"""

import hmac
import json
import logging
import os
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from engine.credentials import MissingCredentialsError
from engine.factory import StrategyConfigError, StrategyStartError
from engine.guardrails import GuardrailError
from engine.service import (BotService, ExchangeConnectError, ExchangeRequestError, PositionNotFoundError,
                            UnknownStrategyError)

logger = logging.getLogger("api")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
MAX_BODY_BYTES = 64 * 1024
TOKEN_VARIABLE = "TRADINGBOT_API_TOKEN"

Response = Tuple[int, Any]


def token_path() -> Path:
    """Where the daemon keeps its API token: $XDG_CONFIG_HOME/tradingbot/api-token, by default under ~/.config."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config_home) / "tradingbot" / "api-token"


def resolve_token(path: Optional[Path] = None) -> Tuple[str, str]:
    """
    The token the daemon accepts, and where it came from (for the log; the token itself is never logged).

    TRADINGBOT_API_TOKEN wins when set (Docker, or an MCP config that passes it explicitly). Otherwise the token
    file is read, and created with a new random token if it doesn't exist yet. The file is readable by the
    current user only, and is kept across restarts so clients stay configured; delete it to get a new token.
    """
    token = os.environ.get(TOKEN_VARIABLE)
    if token:
        return token, TOKEN_VARIABLE

    path = path or token_path()
    token = read_token_file(path)
    if token:
        return token, str(path)

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    # Created with owner-only permissions from the start, so the token is never readable by others
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token, f"{path} (new)"


def read_token(path: Optional[Path] = None) -> Optional[str]:
    """The token a client should send: TRADINGBOT_API_TOKEN, else the daemon's token file, else None."""
    return os.environ.get(TOKEN_VARIABLE) or read_token_file(path or token_path())


def read_token_file(path: Path) -> Optional[str]:
    try:
        token = path.read_text().strip()
    except FileNotFoundError:
        return None

    if os.name == "posix" and path.stat().st_mode & 0o077:
        logger.warning("%s can be read by other users; run: chmod 600 %s", path, path)
    return token or None


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


# Service exceptions -> (HTTP status, error code). Checked in order, so subclasses come first.
ERRORS = [
    (GuardrailError, 403, "guardrail"),
    (StrategyConfigError, 400, "invalid_request"),
    (UnknownStrategyError, 404, "not_found"),
    (PositionNotFoundError, 404, "not_found"),
    (MissingCredentialsError, 503, "credentials_missing"),
    (ExchangeConnectError, 502, "exchange_error"),
    (ExchangeRequestError, 502, "exchange_error"),
    (StrategyStartError, 502, "exchange_error"),
]


def _flag(query: Dict[str, list], name: str) -> bool:
    value = query.get(name, ["false"])[-1].lower()
    if value in ("true", "1"):
        return True
    if value in ("false", "0"):
        return False
    raise ApiError(400, "invalid_request", f"{name} must be true or false")


def _int(value: str, name: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ApiError(400, "invalid_request", f"{name} must be an integer") from None


class Api:
    """The routes, as plain methods: each takes the path arguments, the query and the body, and returns
    (status, JSON-ready body). Kept apart from the HTTP handler so the mapping is easy to read."""

    def __init__(self, service: BotService):
        self.service = service
        self.routes: list[Tuple[re.Pattern, Dict[str, Callable[..., Response]]]] = [
            (re.compile(r"/v1/health"), {"GET": self.health}),
            (re.compile(r"/v1/strategy-types"), {"GET": self.strategy_types}),
            (re.compile(r"/v1/strategies"), {"GET": self.list_strategies, "POST": self.start_strategy}),
            (re.compile(r"/v1/strategies/(\d+)"), {"GET": self.get_strategy, "DELETE": self.stop_strategy}),
            (re.compile(r"/v1/positions"), {"GET": self.list_positions}),
            (re.compile(r"/v1/positions/close"), {"POST": self.close_position}),
            (re.compile(r"/v1/trades"), {"GET": self.list_trades}),
        ]

    def route(self, method: str, path: str) -> Tuple[Callable[..., Response], Tuple[str, ...]]:
        for pattern, methods in self.routes:
            match = pattern.fullmatch(path)
            if match:
                if method not in methods:
                    raise ApiError(405, "method_not_allowed", f"{method} is not allowed on {path} "
                                                              f"(allowed: {', '.join(methods)})")
                return methods[method], match.groups()
        raise ApiError(404, "not_found", f"No endpoint {path}")

    def health(self, query, body) -> Response:
        return 200, {"status": "ok"}

    def strategy_types(self, query, body) -> Response:
        return 200, self.service.strategy_types()

    def list_strategies(self, query, body) -> Response:
        return 200, {"strategies": self.service.list_strategies()}

    def start_strategy(self, query, body) -> Response:
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_request", "The body must be a JSON object with the strategy spec")
        strategy_id = self.service.start_strategy(body)
        return 201, self._strategy(strategy_id)

    def get_strategy(self, strategy_id, query, body) -> Response:
        return 200, self._strategy(int(strategy_id))

    def stop_strategy(self, strategy_id, query, body) -> Response:
        return 200, self.service.stop_strategy(int(strategy_id), close_position=_flag(query, "close_position"))

    def list_positions(self, query, body) -> Response:
        exchange = query.get("exchange", [None])[-1]
        return 200, {"positions": self.service.list_positions(exchange)}

    def close_position(self, query, body) -> Response:
        if not isinstance(body, dict) or not body.get("exchange") or not body.get("symbol"):
            raise ApiError(400, "invalid_request", 'The body must be {"exchange": ..., "symbol": ...}')
        return 200, self.service.close_position(body["exchange"], body["symbol"])

    def list_trades(self, query, body) -> Response:
        strategy_id = query.get("strategy_id", [None])[-1]
        strategy_id = _int(strategy_id, "strategy_id") if strategy_id is not None else None
        return 200, {"trades": self.service.trades(strategy_id)}

    def _strategy(self, strategy_id: int) -> Dict[str, Any]:
        for info in self.service.list_strategies():
            if info["id"] == strategy_id:
                return info
        raise UnknownStrategyError(f"No strategy with id {strategy_id}")


class _Handler(BaseHTTPRequestHandler):
    server: "ApiServer"
    server_version = "TradingBot"
    sys_version = ""

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def _handle(self, method: str):
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        try:
            if path != "/v1/health":
                self._check_token()
            handler, args = self.server.api.route(method, path)
            status, body = handler(*args, parse_qs(url.query), self._read_body())
        except ApiError as e:
            status, body = e.status, {"error": {"code": e.code, "message": str(e)}}
        except Exception as e:
            status, code = next(((s, c) for cls, s, c in ERRORS if isinstance(e, cls)), (500, "internal_error"))
            if status == 500:
                logger.exception("Unexpected error on %s %s", method, path)
            body = {"error": {"code": code, "message": str(e) if status != 500 else "Internal error, see the log"}}

        self._send(status, body)

    def _check_token(self):
        header = self.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), self.server.token.encode()):
            raise ApiError(401, "unauthorized", "Missing or wrong bearer token")

    def _read_body(self) -> Optional[Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length == 0:
            return None
        if length > MAX_BODY_BYTES:
            raise ApiError(400, "invalid_request", f"The body is larger than {MAX_BODY_BYTES} bytes")
        try:
            return json.loads(self.rfile.read(length))
        except ValueError:
            raise ApiError(400, "invalid_request", "The body is not valid JSON") from None

    def _send(self, status: int, body: Any):
        data = json.dumps(body, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        logger.debug("%s %s", self.address_string(), format % args)


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, service: BotService, token: str, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT):
        if not token:
            raise ValueError("An API token is required")
        self.api = Api(service)
        self.token = token
        super().__init__((host, port), _Handler)
