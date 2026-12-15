"""
Client for the daemon's local JSON API (engine/api.py), used by the cli.py
strategy, position and trade commands.

The daemon's address comes from TRADINGBOT_API_URL (default
http://127.0.0.1:8787) and the token from TRADINGBOT_API_TOKEN or the file
the daemon created (see engine.api.read_token).
"""

import os
from typing import Any, Dict, Optional

import requests

from engine.api import DEFAULT_HOST, DEFAULT_PORT, TOKEN_VARIABLE, read_token

URL_VARIABLE = "TRADINGBOT_API_URL"
# Starting a strategy connects to the exchange and loads its history, which can take several seconds
TIMEOUT_S = 60


def default_url() -> str:
    return os.environ.get(URL_VARIABLE) or f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"


class ApiClientError(Exception):
    """A request failed. code and message match the daemon's error body; status is None when no response came."""

    def __init__(self, code: str, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.status = status

    @property
    def is_auth_error(self) -> bool:
        return self.status == 401 or self.code == "unauthorized"

    def to_json(self) -> Dict[str, Any]:
        return {"error": {"code": self.code, "message": str(self)}}


class ApiClient:
    def __init__(self, url: Optional[str] = None, token: Optional[str] = None, timeout_s: float = TIMEOUT_S):
        self.url = (url or default_url()).rstrip("/")
        self._token = token
        self.timeout_s = timeout_s

    @property
    def token(self) -> str:
        # Looked up on first use, so --dry-run works without a daemon ever having run
        if self._token is None:
            self._token = read_token()
        if not self._token:
            raise ApiClientError("unauthorized", f"No API token: start the daemon once (it creates one) or set "
                                                 f"{TOKEN_VARIABLE}")
        return self._token

    def request(self, method: str, path: str, body: Any = None, query: Optional[Dict[str, Any]] = None) -> Any:
        """Send one request and return the decoded JSON body. Raises ApiClientError on any failure."""
        url = self.url + path
        try:
            response = requests.request(method, url, json=body, params=query, timeout=self.timeout_s,
                                        headers={"Authorization": f"Bearer {self.token}"})
        except requests.ConnectionError:
            raise ApiClientError("daemon_unreachable", f"Cannot reach the daemon at {self.url} "
                                                       f"(is `tradingbot daemon` running?)") from None
        except requests.Timeout:
            raise ApiClientError("timeout", f"No answer from the daemon at {self.url} within "
                                            f"{self.timeout_s:g} s") from None

        try:
            data = response.json()
        except ValueError:
            raise ApiClientError("bad_response", f"{method} {url} returned {response.status_code} without a JSON "
                                                 f"body; is {self.url} the trading bot daemon?",
                                 response.status_code) from None

        if response.status_code >= 400:
            error = data.get("error") if isinstance(data, dict) else None
            if not isinstance(error, dict):
                error = {"code": "bad_response", "message": f"{method} {url} returned {response.status_code}"}
            raise ApiClientError(error.get("code", "error"), error.get("message", ""), response.status_code)
        return data
